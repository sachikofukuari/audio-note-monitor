"""Pitch detection, high-pass filtering, spectrum computation, and musical note mapping."""

from __future__ import annotations

from collections import deque

import numpy as np

from .audio_io import BUILTIN_MIC_KEYWORDS

NOTE_NAMES = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]
A4_HZ = 440.0
A4_MIDI = 69

# Practical range for the live chart (C0 ... B8)
MIDI_MIN = 12   # C0
MIDI_MAX = 119  # B8

# Cached DSP resources (lazy scipy load keeps app startup fast)
_SCIPY_SIGNAL = None
_SCIPY_SIGNAL_TRIED = False
_HP_CACHE: dict[tuple[int, int], tuple[np.ndarray, np.ndarray]] = {}
_HANN_CACHE: dict[int, np.ndarray] = {}
_FREQ_CACHE: dict[tuple[int, int], np.ndarray] = {}


def _get_scipy_signal():
    global _SCIPY_SIGNAL, _SCIPY_SIGNAL_TRIED
    if not _SCIPY_SIGNAL_TRIED:
        _SCIPY_SIGNAL_TRIED = True
        try:
            from scipy import signal as _sig

            _SCIPY_SIGNAL = _sig
        except Exception:
            _SCIPY_SIGNAL = None
    return _SCIPY_SIGNAL


def _hann_window(n: int) -> np.ndarray:
    win = _HANN_CACHE.get(n)
    if win is None:
        win = np.hanning(n).astype(np.float64)
        _HANN_CACHE[n] = win
    return win


def _rfft_freqs(n: int, sample_rate: int) -> np.ndarray:
    key = (n, int(sample_rate))
    freqs = _FREQ_CACHE.get(key)
    if freqs is None:
        freqs = np.fft.rfftfreq(n, d=1.0 / float(sample_rate))
        _FREQ_CACHE[key] = freqs
    return freqs


def midi_to_note_name(midi: int | float) -> str:
    m = int(round(midi))
    return f"{NOTE_NAMES[m % 12]}{(m // 12) - 1}"


def is_natural(midi: int) -> bool:
    return (midi % 12) in (0, 2, 4, 5, 7, 9, 11)


def is_c_note(midi: int) -> bool:
    return (midi % 12) == 0


def all_midi_notes(lo: int = MIDI_MIN, hi: int = MIDI_MAX) -> list[int]:
    return list(range(lo, hi + 1))


def frequency_to_midi(freq_hz: float) -> float:
    if freq_hz is None or not np.isfinite(freq_hz) or freq_hz <= 0:
        return float("nan")
    return float(A4_MIDI + 12.0 * np.log2(freq_hz / A4_HZ))


def midi_to_frequency(midi: float) -> float:
    return float(A4_HZ * (2.0 ** ((midi - A4_MIDI) / 12.0)))


def frequency_to_note(freq_hz: float | None) -> dict:
    if freq_hz is None or not np.isfinite(freq_hz) or freq_hz <= 0:
        return {
            "note": "—",
            "octave": None,
            "name": "—",
            "cents": 0.0,
            "midi": None,
            "midi_f": None,
            "ideal_hz": None,
            "freq_hz": None,
        }

    midi_f = frequency_to_midi(freq_hz)
    midi_i = int(round(midi_f))
    cents = (midi_f - midi_i) * 100.0
    note_index = midi_i % 12
    octave = (midi_i // 12) - 1
    name = NOTE_NAMES[note_index]
    ideal = midi_to_frequency(midi_i)

    return {
        "note": f"{name}{octave}",
        "octave": octave,
        "name": name,
        "cents": float(cents),
        "midi": midi_i,
        "midi_f": float(midi_f),
        "ideal_hz": float(ideal),
        "freq_hz": float(freq_hz),
    }


def highpass_filter(samples: np.ndarray, sample_rate: int, cutoff_hz: float) -> np.ndarray:
    """
    Fast 1-pole high-pass via cached lazy scipy.signal (or vectorized RC fallback).
    """
    x = np.asarray(samples, dtype=np.float64)
    if len(x) < 2 or cutoff_hz <= 0:
        return x
    sr = int(sample_rate)
    cut = int(max(1, round(float(cutoff_hz))))
    nyq = 0.5 * sr
    if cut >= nyq * 0.9:
        return x

    sig = _get_scipy_signal()
    key = (sr, cut)
    ba = _HP_CACHE.get(key)
    if ba is None:
        if sig is not None:
            try:
                b, a = sig.butter(1, cut / nyq, btype="highpass")
                ba = (np.asarray(b, dtype=np.float64), np.asarray(a, dtype=np.float64))
            except Exception:
                ba = None
        if ba is None:
            dt = 1.0 / float(sr)
            rc = 1.0 / (2.0 * np.pi * float(cut))
            alpha = rc / (rc + dt)
            ba = (
                np.array([alpha, -alpha], dtype=np.float64),
                np.array([1.0, -alpha], dtype=np.float64),
            )
        _HP_CACHE[key] = ba

    b, a = ba
    if sig is not None:
        try:
            return sig.lfilter(b, a, x)
        except Exception:
            pass

    y = np.empty_like(x)
    prev_y = 0.0
    prev_x = x[0]
    alpha = float(b[0])
    for i in range(len(x)):
        prev_y = alpha * (prev_y + x[i] - prev_x)
        prev_x = x[i]
        y[i] = prev_y
    return y


def parabolic_peak(mag: np.ndarray, index: int) -> float:
    if index <= 0 or index >= len(mag) - 1:
        return float(index)
    alpha = mag[index - 1]
    beta = mag[index]
    gamma = mag[index + 1]
    denom = alpha - 2.0 * beta + gamma
    if abs(denom) < 1e-12:
        return float(index)
    return index + 0.5 * (alpha - gamma) / denom


def estimate_f0_hps(
    samples: np.ndarray,
    sample_rate: int,
    fmin: float = 60.0,
    fmax: float = 2500.0,
    harmonics: int = 5,
) -> float | None:
    """Harmonic Product Spectrum — rough fundamental estimate for harmonic tones."""
    x = np.asarray(samples, dtype=np.float64)
    if len(x) < 256:
        return None
    x = x - np.mean(x)
    n = len(x)
    window = _hann_window(n)
    mag = np.abs(np.fft.rfft(x * window))
    freqs = _rfft_freqs(n, sample_rate)
    if len(mag) < 8:
        return None

    peak_max = float(np.max(mag))
    if peak_max <= 1e-12:
        return None
    # Smooth 3-bin neighborhood magnitude to detect non-bin-centered harmonics
    mag_local = np.maximum(mag, np.maximum(np.roll(mag, 1), np.roll(mag, -1)))
    mag_local[0] = mag[0]
    mag_local[-1] = mag[-1]
    rel = mag_local / peak_max

    log_mag = np.log(mag + 1e-12)
    # Give h=1 modest tie-breaker weight so true fundamental beats absent f0/2 subharmonics
    hps = 1.35 * log_mag
    active_harmonics = (rel >= 0.02).astype(np.int32)
    for h in range(2, harmonics + 1):
        down = log_mag[::h]
        down_rel = rel[::h]
        hps[: len(down)] += down
        active_harmonics[: len(down_rel)] += (down_rel >= 0.02).astype(np.int32)

    mask = (freqs >= fmin) & (freqs <= fmax) & ((rel >= 0.05) | (active_harmonics >= 2))
    if not np.any(mask):
        return None
    scored = np.where(mask, hps, -np.inf)
    peak_i = int(np.argmax(scored))
    if not np.isfinite(scored[peak_i]):
        return None
    refined = parabolic_peak(np.exp(hps), peak_i)
    if refined <= 0 or refined >= len(freqs) - 1:
        f0 = float(freqs[peak_i])
    else:
        i0 = int(np.floor(refined))
        frac = refined - i0
        f0 = float(freqs[i0] * (1 - frac) + freqs[min(i0 + 1, len(freqs) - 1)] * frac)
    if f0 < fmin or f0 > fmax:
        return None
    return f0


def detect_pitch_yin(
    samples: np.ndarray,
    sample_rate: int,
    fmin: float = 60.0,
    fmax: float = 2500.0,
    threshold: float = 0.15,
) -> float | None:
    """
    FFT-accelerated YIN pitch detector with multi-minima fundamental selection.
    """
    if samples is None or len(samples) < 64:
        return None

    x = np.asarray(samples, dtype=np.float64)
    x = x - np.mean(x)
    rms = float(np.sqrt(np.mean(x * x)))
    if rms < 1e-4:
        return None

    n = len(x)
    tau_min = max(2, int(sample_rate / fmax))
    tau_max = min(n // 2 - 1, int(sample_rate / fmin))
    if tau_max <= tau_min + 2:
        return None

    # Exact O(N log N) YIN squared difference via FFT autocorrelation
    nfft = 1 << (2 * n - 1).bit_length()
    X = np.fft.rfft(x, n=nfft)
    acf = np.fft.irfft(X * np.conj(X), n=nfft)[: tau_max + 1]
    x2 = x * x
    cs = np.empty(n + 1, dtype=np.float64)
    cs[0] = 0.0
    np.cumsum(x2, out=cs[1:])

    taus = np.arange(1, tau_max + 1)
    diff = np.zeros(tau_max + 1, dtype=np.float64)
    diff[1:] = np.maximum(0.0, cs[n - taus] + (cs[n] - cs[taus]) - 2.0 * acf[1:])

    cmnd = np.ones(tau_max + 1, dtype=np.float64)
    running = np.cumsum(diff[1:])
    nz = running > 0.0
    cmnd_vals = np.ones(tau_max, dtype=np.float64)
    cmnd_vals[nz] = diff[1:][nz] * taus[nz] / running[nz]
    cmnd[1:] = cmnd_vals

    # Vectorized local minima in [tau_min + 1, tau_max - 1]
    lo_m = tau_min + 1
    hi_m = tau_max
    if hi_m > lo_m:
        mid = cmnd[lo_m:hi_m]
        min_mask = (mid <= cmnd[lo_m - 1 : hi_m - 1]) & (mid < cmnd[lo_m + 1 : hi_m + 1])
        min_taus = np.nonzero(min_mask)[0] + lo_m
        minima = [(int(t), float(cmnd[t])) for t in min_taus]
    else:
        minima = []

    if not minima:
        tau = int(np.argmin(cmnd[tau_min:tau_max]) + tau_min)
        if cmnd[tau] > 0.5:
            return None
        minima = [(tau, float(cmnd[tau]))]

    # Classic YIN absolute-threshold: first dip below threshold
    below = np.nonzero(cmnd[tau_min:tau_max] < threshold)[0]
    chosen_tau = None
    if below.size > 0:
        tau = int(below[0] + tau_min)
        while tau + 1 < tau_max and cmnd[tau + 1] < cmnd[tau]:
            tau += 1
        chosen_tau = tau

    if chosen_tau is None:
        minima.sort(key=lambda t: t[1])
        if minima[0][1] > 0.5:
            return None
        chosen_tau = minima[0][0]
    else:
        t2 = chosen_tau * 2
        if t2 + 1 < len(cmnd) and cmnd[chosen_tau] > 0.08:
            search = range(max(tau_min, t2 - 3), min(tau_max, t2 + 4))
            t2_best = min(search, key=lambda t: cmnd[t])
            if (
                cmnd[t2_best] < threshold + 0.05
                and cmnd[t2_best] + 0.03 < cmnd[chosen_tau]
            ):
                chosen_tau = t2_best

    if 1 <= chosen_tau < tau_max:
        better = parabolic_peak(cmnd, chosen_tau)
        tau_f = better if better > 0 else float(chosen_tau)
    else:
        tau_f = float(chosen_tau)

    freq = sample_rate / tau_f
    if not (fmin <= freq <= fmax):
        return None
    return float(freq)


def _nearest_octave(freq: float, target: float, fmin: float, fmax: float) -> float:
    """Octave of `freq` nearest to `target` (in log-frequency)."""
    cands = []
    f = float(freq)
    while f >= fmin:
        cands.append(f)
        f /= 2.0
    f = float(freq) * 2.0
    while f <= fmax:
        cands.append(f)
        f *= 2.0
    if not cands:
        return float(freq)
    return float(min(cands, key=lambda c: abs(np.log2(c / target))))


def detect_pitch(
    samples: np.ndarray,
    sample_rate: int,
    fmin: float = 60.0,
    fmax: float = 2500.0,
) -> float | None:
    """Combined pitch detector: HPS for octave + YIN for fine period."""
    yin = detect_pitch_yin(samples, sample_rate, fmin=fmin, fmax=fmax)
    hps = estimate_f0_hps(samples, sample_rate, fmin=fmin, fmax=fmax)

    if yin is None and hps is None:
        return None
    if yin is None:
        return float(hps) if fmin <= hps <= fmax else None
    if hps is None:
        return float(yin) if fmin <= yin <= fmax else None

    yin_f, hps_f = float(yin), float(hps)
    lo, hi = (yin_f, hps_f) if yin_f <= hps_f else (hps_f, yin_f)

    aligned = _nearest_octave(yin_f, hps_f, fmin, fmax)
    if abs(np.log2(aligned / hps_f)) * 12.0 <= 4.0 and yin_f / max(aligned, 1e-9) < 1.8:
        return float(aligned)

    if hi / max(lo, 1e-9) >= 1.8:
        if hi >= 660.0:
            return float(hi)
        return float(lo)

    if yin_f / max(aligned, 1e-9) >= 1.8:
        return float(yin_f)

    return float(hps_f)


def _semis(a: float, b: float) -> float:
    if a <= 0 or b <= 0:
        return 0.0
    return float(12.0 * np.log2(a / b))


class OctaveStabilizer:
    """Consensus-based pitch tracking across octaves 1-6+."""

    def __init__(
        self,
        window: int = 7,
        silence_reset: int = 60,
        follow_semitones: float = 3.5,
        agree_semitones: float = 4.0,
        agree_count: int = 3,
    ) -> None:
        self._raw: deque[float] = deque(maxlen=window)
        self._last: float | None = None
        self._silence = 0
        self.silence_reset = silence_reset
        self.follow_semitones = follow_semitones
        self.agree_semitones = agree_semitones
        self.agree_count = agree_count

    def reset(self) -> None:
        self._raw.clear()
        self._last = None
        self._silence = 0

    def _count_agree(self, target: float) -> int:
        return sum(
            1 for f in self._raw if abs(_semis(f, target)) <= self.agree_semitones
        )

    def _median_raw(self) -> float | None:
        if not self._raw:
            return None
        return float(np.median(np.array(self._raw, dtype=np.float64)))

    def process(
        self,
        freq_hz: float | None,
        fmin: float = 50.0,
        fmax: float = 2500.0,
    ) -> float | None:
        if freq_hz is None or not np.isfinite(freq_hz) or freq_hz <= 0:
            self._silence += 1
            if self._silence >= self.silence_reset:
                self.reset()
                return None
            return self._last

        self._silence = 0
        raw = float(np.clip(float(freq_hz), fmin, fmax))
        self._raw.append(raw)

        if self._last is None:
            self._last = raw
            return raw

        last = self._last
        jump = abs(_semis(raw, last))
        if jump <= self.follow_semitones:
            self._last = raw
            return raw

        agree = self._count_agree(raw)
        need = min(self.agree_count, max(2, len(self._raw) // 2 + 1))
        if agree >= need:
            self._last = raw
            return raw

        near = _nearest_octave(raw, last, fmin, fmax)
        near_jump = abs(_semis(near, last))
        med = self._median_raw()
        if near_jump <= self.follow_semitones and med is not None:
            if abs(_semis(med, near)) <= self.agree_semitones and abs(
                _semis(med, raw)
            ) > self.agree_semitones:
                self._last = near
                return near

        if med is not None and len(self._raw) >= 3:
            if abs(_semis(med, raw)) <= self.agree_semitones:
                self._last = med
                return med
            blended = last * 0.55 + raw * 0.45
            if len(self._raw) >= 4 and agree >= 2:
                self._last = raw
                return raw
            self._last = float(blended)
            return self._last

        self._last = float(0.5 * last + 0.5 * raw)
        return self._last


def compute_spectrum(
    samples: np.ndarray,
    sample_rate: int,
    n_fft: int | None = None,
) -> tuple[np.ndarray, np.ndarray]:
    x = np.asarray(samples, dtype=np.float64)
    if n_fft is None:
        n_fft = len(x)
    if len(x) < n_fft:
        x = np.pad(x, (0, n_fft - len(x)))
    else:
        x = x[:n_fft]

    window = _hann_window(len(x))
    spectrum = np.fft.rfft(x * window)
    mags = np.abs(spectrum)
    mags_db = 20.0 * np.log10(mags + 1e-12)
    freqs = _rfft_freqs(len(x), sample_rate)
    return freqs, mags_db


def device_suggests_builtin_mic(name: str | None) -> bool:
    if not name:
        return False
    lower = name.lower()
    return any(k in lower for k in BUILTIN_MIC_KEYWORDS)
