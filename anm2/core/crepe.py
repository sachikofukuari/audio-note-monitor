"""
CREPE pitch tracker (torchcrepe) with lazy torch loading, soxr resampling,
and fast direct 1-frame live inference on Apple MPS / CUDA / CPU.
"""

from __future__ import annotations

import importlib.util
import logging
import os
import threading
import time
from typing import Callable, Optional

import numpy as np

logger = logging.getLogger(__name__)

os.environ.setdefault("PYTORCH_ENABLE_MPS_FALLBACK", "1")

_MOD_LOCK = threading.Lock()
_torch = None
_torchcrepe = None
_IMPORT_ERROR: str | None = None
_IMPORT_TRIED = False
_PRELOAD_STARTED = False
_PRELOAD_IN_FLIGHT = False


def crepe_available() -> bool:
    """Fast O(1 ms) availability check via find_spec (never eagerly imports torch)."""
    try:
        return (
            importlib.util.find_spec("torchcrepe") is not None
            and importlib.util.find_spec("torch") is not None
        )
    except Exception:
        return False


def _load_torch():
    """Lazily import torch and torchcrepe once, capping live CPU threads."""
    global _torch, _torchcrepe, _IMPORT_ERROR, _IMPORT_TRIED
    if _torch is not None and _torchcrepe is not None:
        return _torch, _torchcrepe
    with _MOD_LOCK:
        if _torch is not None and _torchcrepe is not None:
            return _torch, _torchcrepe
        if _IMPORT_TRIED and _IMPORT_ERROR is not None:
            return None, None
        _IMPORT_TRIED = True
        try:
            import torch
            import torchcrepe

            try:
                torch.set_num_threads(1)
            except Exception:
                pass
            try:
                torch.set_num_interop_threads(1)
            except Exception:
                pass
            _torch = torch
            _torchcrepe = torchcrepe
            _IMPORT_ERROR = None
            return _torch, _torchcrepe
        except Exception as e:
            _IMPORT_ERROR = str(e)
            return None, None


def _get_soxr():
    try:
        import soxr

        return soxr
    except Exception:
        return None


def pick_device() -> str:
    """
    Inference device for torchcrepe: CUDA → Apple MPS → CPU.

    Override with AUDIO_NOTE_MONITOR_CREPE_DEVICE=cpu|mps|cuda.
    """
    torch, _ = _load_torch()
    if torch is None:
        return "cpu"

    forced = (os.environ.get("AUDIO_NOTE_MONITOR_CREPE_DEVICE") or "").strip().lower()
    if forced in ("cpu", "cuda", "mps"):
        return forced
    try:
        if torch.cuda.is_available():
            return "cuda"
    except Exception:
        pass
    try:
        if hasattr(torch.backends, "mps") and torch.backends.mps.is_available():
            t = torch.zeros(1, device="mps")
            _ = (t + 1).item()
            return "mps"
    except Exception:
        pass
    return "cpu"


def preload_async(
    on_ready: Optional[Callable[[bool, str], None]] = None,
    *,
    warm_model: bool = True,
) -> None:
    """Warm torch, torchcrepe, and optional model weights on a daemon thread."""
    global _PRELOAD_STARTED, _PRELOAD_IN_FLIGHT
    if os.environ.get("ANM2_SKIP_PRELOAD") == "1" or not crepe_available():
        if on_ready is not None and not crepe_available():
            try:
                on_ready(False, "YIN/HPS")
            except Exception:
                pass
        return
    with _MOD_LOCK:
        if _PRELOAD_STARTED:
            return
        _PRELOAD_STARTED = True
        _PRELOAD_IN_FLIGHT = True

    def _worker() -> None:
        global _PRELOAD_IN_FLIGHT
        try:
            torch, _ = _load_torch()
            if torch is None:
                if on_ready:
                    on_ready(False, "YIN/HPS")
                return
            dev = pick_device()
            chosen_model = None
            if warm_model:
                tr = get_crepe_tracker()
                if tr is not None:
                    tr.warm_up()
                    chosen_model = tr.model_name
            label = f"CREPE {chosen_model or 'full'} · {dev.upper()}"
            if on_ready:
                on_ready(True, label)
        except Exception:
            if on_ready:
                try:
                    on_ready(False, "YIN/HPS")
                except Exception:
                    pass
        finally:
            _PRELOAD_IN_FLIGHT = False

    threading.Thread(target=_worker, daemon=True, name="crepe-preload").start()


class CrepePitchTracker:
    """
    Streaming CREPE F0.

    Uses direct normalized 1-frame model inference + weighted_argmax (~11 ms/frame on MPS)
    with fast soxr C resampling (~500x faster than torchcrepe.resample).
    """

    TARGET_SR = 16000
    WINDOW_SAMPLES = 1024  # 64 ms @ 16 kHz

    def __init__(
        self,
        model: str = "full",
        fmin: float = 50.0,
        fmax: float = 2000.0,
        conf_threshold: float = 0.15,
        smooth: float = 0.55,
        device: str | None = None,
        decoder: str = "weighted_argmax",
    ) -> None:
        torch, torchcrepe = _load_torch()
        if torch is None or torchcrepe is None:
            raise RuntimeError(
                f"torchcrepe not available: {_IMPORT_ERROR}. "
                "Install with: pip install torchcrepe"
            )
        self._torch = torch
        self._torchcrepe = torchcrepe
        self.model_name = model if model in ("full", "tiny") else "full"
        self.fmin = float(fmin)
        self.fmax = float(fmax)
        self.conf_threshold = float(conf_threshold)
        self.smooth = float(np.clip(smooth, 0.0, 1.0))
        self.device = device or pick_device()
        self.decoder_name = decoder
        self._decoder = self._resolve_decoder(decoder)
        self._lock = threading.Lock()
        self._warm = False
        self._smooth_log: float | None = None
        self._last_err_log_ts = 0.0

    def _resolve_decoder(self, name: str):
        name = (name or "weighted_argmax").lower()
        if name == "argmax":
            return self._torchcrepe.decode.argmax
        if name == "viterbi":
            return self._torchcrepe.decode.viterbi
        return self._torchcrepe.decode.weighted_argmax

    @property
    def on_gpu(self) -> bool:
        return self.device in ("cuda", "mps")

    def warm_up(self) -> None:
        torch = self._torch
        torchcrepe = self._torchcrepe
        with self._lock:
            if self._warm:
                return
            dummy = torch.zeros(1, self.WINDOW_SAMPLES, dtype=torch.float32, device=self.device)
            with torch.inference_mode():
                _ = torchcrepe.infer(dummy, model=self.model_name, device=self.device)
            if self.device == "mps":
                try:
                    torch.mps.synchronize()
                except Exception:
                    pass
            self._warm = True

    def reset_state(self) -> None:
        self._smooth_log = None

    def _resample_to_16k(self, samples: np.ndarray, sample_rate: int) -> np.ndarray:
        x = np.asarray(samples, dtype=np.float32).reshape(-1)
        if len(x) < 2:
            return x
        max_src = int(0.08 * sample_rate)
        if len(x) > max_src:
            x = x[-max_src:]
        if int(sample_rate) != self.TARGET_SR:
            soxr = _get_soxr()
            if soxr is not None:
                try:
                    x = np.asarray(
                        soxr.resample(x, int(sample_rate), self.TARGET_SR, quality="HQ"),
                        dtype=np.float32,
                    )
                except Exception:
                    soxr = None
            if soxr is None:
                try:
                    from scipy.signal import resample_poly
                    from math import gcd

                    g = gcd(self.TARGET_SR, int(sample_rate))
                    x = resample_poly(
                        x, self.TARGET_SR // g, int(sample_rate) // g
                    ).astype(np.float32)
                except Exception:
                    n_out = max(
                        1, int(round(len(x) * self.TARGET_SR / float(sample_rate)))
                    )
                    xp = np.linspace(0.0, 1.0, len(x), endpoint=False)
                    xq = np.linspace(0.0, 1.0, n_out, endpoint=False)
                    x = np.interp(xq, xp, x).astype(np.float32)
        if len(x) > self.WINDOW_SAMPLES:
            x = x[-self.WINDOW_SAMPLES :]
        elif len(x) < self.WINDOW_SAMPLES:
            x = np.pad(x, (0, self.WINDOW_SAMPLES - len(x)))
        return x

    def _log_estimate_error(self, msg: str, exc: Exception) -> None:
        now = time.monotonic()
        if now - self._last_err_log_ts >= 5.0:
            self._last_err_log_ts = now
            logger.warning("%s: %s", msg, exc)

    def estimate(
        self,
        samples: np.ndarray,
        sample_rate: int,
    ) -> tuple[Optional[float], float]:
        """Returns (hz or None, confidence)."""
        blocking = self.on_gpu
        if not self._lock.acquire(blocking=blocking):
            return None, 0.0
        try:
            return self._estimate_locked(samples, sample_rate)
        except RuntimeError as exc:
            if self.device == "mps":
                # Transparent fallback if MPS hits an unsupported op or transient fault
                self._log_estimate_error("CREPE MPS inference failed, falling back to CPU", exc)
                try:
                    self.device = "cpu"
                    return self._estimate_locked(samples, sample_rate)
                except Exception as cpu_exc:
                    self._log_estimate_error("CREPE CPU fallback inference failed", cpu_exc)
                    return None, 0.0
            self._log_estimate_error("CREPE inference runtime error", exc)
            return None, 0.0
        except Exception as exc:
            self._log_estimate_error("CREPE inference error", exc)
            return None, 0.0
        finally:
            self._lock.release()

    def _estimate_locked(
        self,
        samples: np.ndarray,
        sample_rate: int,
    ) -> tuple[Optional[float], float]:
        from .pitch_post import disambiguate_single_frame_octave

        torch = self._torch
        torchcrepe = self._torchcrepe

        x = np.asarray(samples, dtype=np.float32).reshape(-1)
        if len(x) < 256:
            return None, 0.0

        rms = float(np.sqrt(np.mean(np.square(x))))
        if rms < 1e-4:
            return None, 0.0

        x16 = self._resample_to_16k(x, sample_rate)
        audio = torch.from_numpy(np.ascontiguousarray(x16)).to(
            self.device, non_blocking=self.on_gpu
        )[None]

        with torch.inference_mode():
            frame = audio - audio.mean(dim=1, keepdim=True)
            std = torch.clamp(frame.std(dim=1, keepdim=True), min=1e-10)
            frame = frame / std
            probs_t = torchcrepe.infer(frame, model=self.model_name, device=self.device)
            probs = probs_t[0].detach().float().cpu().numpy()
        self._warm = True

        raw_hz, conf, _odd = disambiguate_single_frame_octave(
            probs,
            x16,
            fmin=self.fmin,
            fmax=self.fmax,
            sr=self.TARGET_SR,
        )

        if (
            not np.isfinite(raw_hz)
            or raw_hz <= self.fmin * 0.9
            or raw_hz >= self.fmax * 1.05
            or conf < max(0.08, self.conf_threshold)
        ):
            return None, conf

        log_raw = float(np.log2(max(raw_hz, 1e-6)))
        if self._smooth_log is None or self.smooth >= 0.999:
            self._smooth_log = log_raw
        else:
            semi_jump = abs(12.0 * (log_raw - self._smooth_log))
            if semi_jump <= 2.5:
                a = self.smooth
                self._smooth_log = a * log_raw + (1.0 - a) * self._smooth_log
            else:
                self._smooth_log = log_raw

        return float(2.0 ** self._smooth_log), conf


_tracker: CrepePitchTracker | None = None
_tracker_lock = threading.Lock()


def default_crepe_model(device: str) -> str:
    """Use CREPE `full` on MPS/CUDA GPUs and `tiny` on CPU-only hosts."""
    forced = (os.environ.get("AUDIO_NOTE_MONITOR_CREPE_MODEL") or "").strip().lower()
    if forced in ("full", "tiny"):
        return forced
    return "full" if device in ("mps", "cuda") else "tiny"


def get_crepe_tracker(model: str | None = None) -> CrepePitchTracker | None:
    """Shared tracker using best model/device (`full` on GPU, `tiny` on CPU)."""
    global _tracker
    if not crepe_available():
        return None
    with _tracker_lock:
        want_device = pick_device()
        want_model = model if model in ("full", "tiny") else default_crepe_model(want_device)
        if (
            _tracker is None
            or getattr(_tracker, "model_name", None) != want_model
            or getattr(_tracker, "device", None) != want_device
        ):
            try:
                _tracker = CrepePitchTracker(
                    model=want_model,
                    fmin=50,
                    fmax=2000,
                    smooth=0.55,
                    device=want_device,
                    decoder="weighted_argmax",
                )
            except Exception:
                if want_model != "tiny":
                    try:
                        _tracker = CrepePitchTracker(
                            model="tiny",
                            fmin=50,
                            fmax=2000,
                            smooth=0.55,
                            device=want_device,
                            decoder="weighted_argmax",
                        )
                    except Exception:
                        return None
                else:
                    return None
        return _tracker


def release_crepe_resources() -> None:
    """Drop the shared tracker and free GPU/CPU memory when idle."""
    global _tracker
    if _PRELOAD_IN_FLIGHT:
        return
    with _tracker_lock:
        _tracker = None
    if _torch is None or _torchcrepe is None:
        return
    try:
        import gc

        torch = _torch
        torchcrepe = _torchcrepe
        gc.collect()
        if torch.cuda.is_available():
            torch.cuda.empty_cache()
        if hasattr(torch, "mps") and hasattr(torch.backends, "mps"):
            try:
                if torch.backends.mps.is_available():
                    torch.mps.empty_cache()
            except Exception:
                pass
        try:
            if hasattr(torchcrepe, "infer") and hasattr(torchcrepe.infer, "model"):
                torchcrepe.infer.model = None
                if hasattr(torchcrepe.infer, "capacity"):
                    torchcrepe.infer.capacity = None
        except Exception:
            pass
        gc.collect()
    except Exception:
        pass
