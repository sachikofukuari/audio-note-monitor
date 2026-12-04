"""
Full-mix vocal prep for CREPE.

Fast C-speed high-pass and mid/side residual prep using cached scipy/numpy
helpers from notes.py (no slow Python sample loops in audio callbacks).
"""

from __future__ import annotations

import importlib.util
import threading
import time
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


class DemucsVocalWorker:
    """Continuous live vocal ring with optional Demucs blend."""

    def __init__(
        self,
        sample_rate: int = 48000,
        chunk_seconds: float = 2.5,
        hop_seconds: float = 1.0,
        model_name: str = "htdemucs",
        device: str = "cpu",
        use_demucs_blend: bool = False,
    ) -> None:
        self.sample_rate = int(sample_rate)
        self.chunk_seconds = float(chunk_seconds)
        self.hop_seconds = float(hop_seconds)
        self.model_name = model_name
        self.device = device
        self.use_demucs_blend = bool(use_demucs_blend)
        self._lock = threading.Lock()
        cap = int(self.chunk_seconds * 3 * self.sample_rate)
        self._stereo = np.zeros((2, cap), dtype=np.float32)
        self._w = 0
        self._filled = 0
        self._cap = cap
        self.vocal_ring = MonoRing(sample_rate, max_seconds=6.0)
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._separator = None
        self._error: str | None = None
        self._status = "idle"
        self._last_job_s = 0.0
        self._has_neural = False
        self._wet = np.zeros(0, dtype=np.float32)
        self._wet_time = 0.0
        self._wet_amount = 0.0

    @property
    def error(self) -> str | None:
        return self._error

    @property
    def status(self) -> str:
        return self._status

    @property
    def ready(self) -> bool:
        return self._has_neural

    def start(self, sample_rate: int | None = None) -> bool:
        if sample_rate is not None:
            self.sample_rate = int(sample_rate)
            self.vocal_ring.reset(self.sample_rate)
            cap = int(self.chunk_seconds * 3 * self.sample_rate)
            with self._lock:
                self._cap = cap
                self._stereo = np.zeros((2, cap), dtype=np.float32)
                self._w = 0
                self._filled = 0
        self.stop()
        self._stop.clear()
        self._has_neural = False
        self._wet_amount = 0.0
        self._status = "live"
        if self.use_demucs_blend and demucs_available():
            self._thread = threading.Thread(
                target=self._loop, daemon=True, name="demucs-vocal"
            )
            self._thread.start()
        elif self.use_demucs_blend and not demucs_available():
            self._error = demucs_import_error() or "demucs not installed"
            self._status = "live (no demucs)"
        else:
            self._status = "live"
        return True

    def stop(self) -> None:
        self._stop.set()
        t = self._thread
        if t is not None and t.is_alive():
            t.join(timeout=2.0)
        self._thread = None
        self._separator = None
        self._has_neural = False
        self._wet_amount = 0.0
        self._status = "idle"
        with self._lock:
            self._w = 0
            self._filled = 0
            if self._stereo.size:
                self._stereo.fill(0)
            self._wet = np.zeros(0, dtype=np.float32)
        self.vocal_ring.reset()

    def _blend_wet(self, dry: np.ndarray) -> np.ndarray:
        if not self.use_demucs_blend:
            return dry
        with self._lock:
            wet = self._wet
            amount = float(self._wet_amount)
            age = time.monotonic() - self._wet_time if self._has_neural else 99.0
        if amount <= 0.01 or age > 2.0 or wet is None or len(wet) < 64:
            return dry
        n = min(len(dry), len(wet))
        if n < 64:
            return dry
        out = dry.copy()
        out[-n:] = ((1.0 - amount) * dry[-n:] + amount * wet[-n:]).astype(np.float32)
        return out

    def push_mono(self, mono: np.ndarray) -> None:
        m = np.asarray(mono, dtype=np.float32).reshape(-1)
        if m.size == 0:
            return
        live = prepare_full_mix_chunk(m, self.sample_rate, instrumental_keep=0.45)
        live = self._blend_wet(live)
        self.vocal_ring.write(live)
        self._push_stereo_locked(m, m)

    def push_stereo(self, left: np.ndarray, right: np.ndarray) -> None:
        l = np.asarray(left, dtype=np.float32).reshape(-1)
        r = np.asarray(right, dtype=np.float32).reshape(-1)
        n = min(len(l), len(r))
        if n == 0:
            return
        l, r = l[:n], r[:n]
        stereo = np.stack([l, r], axis=1)
        live = prepare_full_mix_chunk(
            stereo, self.sample_rate, instrumental_keep=0.45
        )
        live = self._blend_wet(live)
        self.vocal_ring.write(live)
        self._push_stereo_locked(l, r)

    def _push_stereo_locked(self, left: np.ndarray, right: np.ndarray) -> None:
        n = len(left)
        with self._lock:
            if n >= self._cap:
                self._stereo[0] = left[-self._cap :]
                self._stereo[1] = right[-self._cap :]
                self._w = 0
                self._filled = self._cap
                return
            end = self._w + n
            if end <= self._cap:
                self._stereo[0, self._w : end] = left
                self._stereo[1, self._w : end] = right
            else:
                first = self._cap - self._w
                self._stereo[0, self._w :] = left[:first]
                self._stereo[1, self._w :] = right[:first]
                self._stereo[0, : n - first] = left[first:]
                self._stereo[1, : n - first] = right[first:]
            self._w = end % self._cap
            self._filled = min(self._cap, self._filled + n)

    def latest_vocals(self, n: int) -> Optional[np.ndarray]:
        v = self.vocal_ring.latest(n)
        return v if len(v) else None

    def _snapshot_stereo(self, n: int) -> Optional[np.ndarray]:
        with self._lock:
            if self._filled < n:
                return None
            if self._filled < self._cap:
                start = max(0, self._w - n)
                return np.stack(
                    [self._stereo[0, start : self._w], self._stereo[1, start : self._w]],
                    axis=0,
                ).copy()
            start = (self._w - n) % self._cap
            if start < self._w:
                return self._stereo[:, start : self._w].copy()
            return np.concatenate(
                (self._stereo[:, start:], self._stereo[:, : self._w]), axis=1
            ).copy()

    def _ensure_model(self) -> bool:
        if self._separator is not None:
            return True
        try:
            from demucs.api import Separator

            self._status = "loading demucs"
            self._separator = Separator(
                model=self.model_name,
                device=self.device,
                shifts=0,
                split=True,
                segment=min(self.chunk_seconds, 4.0),
                progress=False,
            )
            self._status = "live+demucs"
            return True
        except Exception as e:
            self._error = str(e)
            self._status = "live (demucs error)"
            return False

    def _separate(self, stereo: np.ndarray) -> Optional[np.ndarray]:
        if self._separator is None:
            return None
        try:
            import torch

            wav = torch.from_numpy(np.ascontiguousarray(stereo.astype(np.float32)))
            _origin, stems = self._separator.separate_tensor(wav, sr=self.sample_rate)
            vocal = None
            if isinstance(stems, dict):
                for key in ("vocals", "vocal"):
                    if key in stems:
                        vocal = stems[key]
                        break
            if vocal is None:
                return None
            if hasattr(vocal, "detach"):
                vocal = vocal.detach().cpu().numpy()
            v = np.asarray(vocal, dtype=np.float32)
            if v.ndim == 2:
                v = v.mean(axis=0)
            return v.reshape(-1)
        except Exception as e:
            self._error = str(e)
            return None

    def _loop(self) -> None:
        need = int(self.chunk_seconds * self.sample_rate)
        hop = max(0.5, self.hop_seconds)
        if not self._ensure_model():
            return
        while not self._stop.is_set():
            stereo = self._snapshot_stereo(need)
            if stereo is None:
                self._status = "live (buffering demucs)"
                self._stop.wait(0.15)
                continue
            self._status = "demucs running"
            t0 = time.perf_counter()
            vocal = self._separate(stereo)
            self._last_job_s = time.perf_counter() - t0
            if vocal is not None and len(vocal) > 0:
                keep = int(min(len(vocal), 0.6 * self.sample_rate))
                tip = vocal[-keep:]
                peak = float(np.max(np.abs(tip)) + 1e-8)
                if peak > 1e-5:
                    tip = (tip * (0.2 / peak)).astype(np.float32)
                with self._lock:
                    self._wet = tip
                    self._wet_time = time.monotonic()
                    self._wet_amount = 0.25
                    self._has_neural = True
                self._status = f"live+demucs ({self._last_job_s:.1f}s)"
            else:
                with self._lock:
                    self._wet_amount = 0.0
                self._status = "live"
            self._stop.wait(max(hop * 0.6, min(hop, max(0.5, self._last_job_s * 0.25))))


OptionalDemucsWorker = DemucsVocalWorker
