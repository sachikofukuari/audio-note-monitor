"""
Full-mix vocal prep for CREPE.

Fast C-speed high-pass and mid/side residual prep using cached scipy/numpy
helpers from notes.py (no slow Python sample loops in audio callbacks).
"""

from __future__ import annotations

import importlib.util
import threading
from typing import Optional

import numpy as np

from .notes import highpass_filter

_DEMUCS_IMPORT_ERR: str | None = None


def demucs_available() -> bool:
    """Fast check whether demucs is importable without triggering eager torch import."""
    global _DEMUCS_IMPORT_ERR
    try:
        ok = importlib.util.find_spec("demucs") is not None
        if not ok:
            _DEMUCS_IMPORT_ERR = "demucs package not installed"
        return ok
    except Exception as e:
        _DEMUCS_IMPORT_ERR = str(e)
        return False


def demucs_import_error() -> str | None:
    demucs_available()
    return _DEMUCS_IMPORT_ERR


def center_extract_stereo(
    left: np.ndarray,
    right: np.ndarray,
    *,
    side_suppress: float = 0.80,
) -> np.ndarray:
    """Keep center (vocals), attenuate wide instrumentals."""
    l = np.asarray(left, dtype=np.float32).reshape(-1)
    r = np.asarray(right, dtype=np.float32).reshape(-1)
    n = min(len(l), len(r))
    if n == 0:
        return np.zeros(0, dtype=np.float32)
    l, r = l[:n], r[:n]
    mid = 0.5 * (l + r)
    side = 0.5 * (l - r)
    return (mid - float(side_suppress) * side).astype(np.float32)


def _one_pole_highpass(x: np.ndarray, sample_rate: int, cutoff: float) -> np.ndarray:
    return highpass_filter(x, sample_rate, cutoff).astype(np.float32)


def isolate_vocals_for_pitch(
    samples: np.ndarray,
    sample_rate: int,
    *,
    strength: float = 1.0,  # noqa: ARG001
    instrumental_keep: float = 0.45,  # noqa: ARG001
) -> np.ndarray:
    """Simple, stable full-mix prep."""
    x = np.asarray(samples, dtype=np.float32).reshape(-1)
    if x.size < 32:
        return x
    y = _one_pole_highpass(x, sample_rate, 100.0)
    peak = float(np.max(np.abs(y)) + 1e-8)
    if peak > 0.95:
        y = (y * (0.9 / peak)).astype(np.float32)
    return y


def prepare_full_mix_chunk(
    data: np.ndarray,
    sample_rate: int,
    *,
    instrumental_keep: float = 0.45,
) -> np.ndarray:
    """One-shot prep for a mono or stereo chunk."""
    arr = np.asarray(data, dtype=np.float32)
    keep = float(np.clip(instrumental_keep, 0.2, 0.7))

    if arr.ndim == 2 and arr.shape[1] >= 2:
        left, right = arr[:, 0], arr[:, 1]
        n = min(len(left), len(right))
        left, right = left[:n], right[:n]
        mid = 0.5 * (left + right)
        center = center_extract_stereo(left, right, side_suppress=0.82)
        residual = mid - center
        y = center + keep * residual
        return isolate_vocals_for_pitch(y, sample_rate)
    return isolate_vocals_for_pitch(arr.reshape(-1), sample_rate)


isolate_vocals_spectral = isolate_vocals_for_pitch
isolate_vocals_realtime = isolate_vocals_for_pitch


def prefer_singing_octave(hz: float, prev_hz: float | None = None) -> float:
    """Nudge away from sub-bass false fundamentals."""
    if hz is None or not np.isfinite(hz) or hz <= 0:
        return hz
    cands = [hz]
    if hz * 2 <= 2000:
        cands.append(hz * 2)
    if hz / 2 >= 50:
        cands.append(hz / 2)

    def score(f: float) -> float:
        if 110 <= f <= 700:
            band = 0.0
        elif 80 <= f < 110 or 700 < f <= 1000:
            band = 0.35
        elif f < 80:
            band = 1.6
        else:
            band = 0.6
        cont = 0.0
        if prev_hz is not None and prev_hz > 0:
            cont = abs(np.log2(f / prev_hz))
        return band + 0.45 * cont

    return float(min(cands, key=score))


class MonoRing:
    def __init__(self, sample_rate: int = 48000, max_seconds: float = 6.0) -> None:
        self.sample_rate = int(sample_rate)
        self.capacity = max(1, int(max_seconds * self.sample_rate))
        self._lock = threading.Lock()
        self._buf = np.zeros(self.capacity, dtype=np.float32)
        self._write = 0
        self._filled = 0

    def reset(self, sample_rate: int | None = None) -> None:
        with self._lock:
            if sample_rate is not None and int(sample_rate) != self.sample_rate:
                self.sample_rate = int(sample_rate)
                self.capacity = max(1, int(6.0 * self.sample_rate))
                self._buf = np.zeros(self.capacity, dtype=np.float32)
            else:
                self._buf.fill(0)
            self._write = 0
            self._filled = 0

    def write(self, mono: np.ndarray) -> None:
        if mono is None or len(mono) == 0:
            return
        chunk = np.asarray(mono, dtype=np.float32).reshape(-1)
        n = len(chunk)
        with self._lock:
            if n >= self.capacity:
                self._buf[:] = chunk[-self.capacity :]
                self._write = 0
                self._filled = self.capacity
                return
            end = self._write + n
            if end <= self.capacity:
                self._buf[self._write : end] = chunk
            else:
                first = self.capacity - self._write
                self._buf[self._write :] = chunk[:first]
                self._buf[: n - first] = chunk[first:]
            self._write = end % self.capacity
            self._filled = min(self.capacity, self._filled + n)

    def latest(self, n: int) -> np.ndarray:
        with self._lock:
            if self._filled == 0 or n <= 0:
                return np.zeros(0, dtype=np.float32)
            n = min(int(n), self._filled)
            if self._filled < self.capacity:
                start = max(0, self._write - n)
                return self._buf[start : self._write].copy()
            start = (self._write - n) % self.capacity
            if start < self._write:
                return self._buf[start : self._write].copy()
            return np.concatenate(
                (self._buf[start:], self._buf[: self._write])
            ).copy()

