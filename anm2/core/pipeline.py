"""
Offline media pipeline for Separate Audio Tracking:

  URL / Local Audio → (yt-dlp + clip cut) → Demucs vocal stem → batch CREPE pitch track

Optimized for Apple Silicon:
  - soxr C resampling (~500x faster than torchcrepe.resample)
  - Cached CPU multi-thread Demucs Separator on true stereo input
  - Batched MPS/CUDA CREPE + vectorized RMS energy gating
  - Pre-network regex YouTube cache lookup + PO token / cookie / deno EJS + client fallback
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass, field
from math import gcd
from pathlib import Path
from typing import Callable, Optional
from urllib.parse import urlparse

import numpy as np

from .paths import OFFLINE_DIR as DATA_DIR, subprocess_window_kwargs
from .prefs import load_prefs

logger = logging.getLogger(__name__)

_DECODER_VERSION = 2

ProgressCb = Callable[[dict], None]
CancelFlag = Optional[threading.Event]

_DEMUCS_CACHE_LOCK = threading.Lock()
_DEMUCS_SEP_CACHE: dict[tuple[str, str, float], object] = {}

_YT_ID_PATTERNS = (
    re.compile(r"(?:v=|/v/)([\w-]{11})(?:[&?#/\s]|$)"),
    re.compile(r"youtu\.be/([\w-]{11})(?:[?&#/\s]|$)"),
    re.compile(r"youtube\.com/(?:shorts|embed|live)/([\w-]{11})(?:[?&#/\s]|$)"),
)


class JobCancelled(Exception):
    """Raised when the user cancels an offline job."""


class JobCancelEvent(threading.Event):
    """Thread-safe cancellation flag that also terminates active child processes immediately."""

    def __init__(self) -> None:
        super().__init__()
        self._proc_lock = threading.Lock()
        self._procs: set[subprocess.Popen] = set()

    def register_proc(self, proc: subprocess.Popen) -> None:
        with self._proc_lock:
            already = self.is_set()
            if not already:
                self._procs.add(proc)
        if already:
            _terminate_proc_fast(proc)

    def unregister_proc(self, proc: subprocess.Popen) -> None:
        with self._proc_lock:
            self._procs.discard(proc)

    def set(self) -> None:
        super().set()
        with self._proc_lock:
            procs = list(self._procs)
            self._procs.clear()
        for proc in procs:
            _terminate_proc_fast(proc)


def _terminate_proc_fast(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    try:
        proc.terminate()
    except Exception:
        pass
    try:
        proc.wait(timeout=0.08)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def _run_cancellable_subprocess(
    cmd: list[str],
    *,
    cancel: CancelFlag = None,
    timeout: float | None = None,
) -> tuple[int, str, str]:
    """Run a subprocess with background pipe draining and fast cancellation checks."""
    _check_cancel(cancel)
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        **subprocess_window_kwargs(),
    )
    out_buf: list[str] = []
    err_buf: list[str] = []

    def _drain(pipe, dst: list[str]) -> None:
        if pipe is None:
            return
        try:
            dst.append(pipe.read())
        except Exception:
            pass

    t_out = threading.Thread(target=_drain, args=(proc.stdout, out_buf), daemon=True)
    t_err = threading.Thread(target=_drain, args=(proc.stderr, err_buf), daemon=True)
    t_out.start()
    t_err.start()

    if isinstance(cancel, JobCancelEvent):
        cancel.register_proc(proc)
    t0 = time.monotonic()
    try:
        while proc.poll() is None:
            if cancel is not None and cancel.is_set():
                _terminate_proc_fast(proc)
                raise JobCancelled("Cancelled by user")
            if timeout is not None and (time.monotonic() - t0) >= timeout:
                _terminate_proc_fast(proc)
                raise subprocess.TimeoutExpired(cmd, timeout)
            try:
                proc.wait(timeout=0.06)
            except subprocess.TimeoutExpired:
                continue
        _check_cancel(cancel)
        t_out.join(timeout=1.0)
        t_err.join(timeout=1.0)
        return int(proc.returncode or 0), "".join(out_buf), "".join(err_buf)
    except JobCancelled:
        _terminate_proc_fast(proc)
        raise
    finally:
        if isinstance(cancel, JobCancelEvent):
            cancel.unregister_proc(proc)
        for p in (proc.stdout, proc.stderr):
            if p is not None:
                try:
                    p.close()
                except Exception:
                    pass


def _check_cancel(cancel: CancelFlag) -> None:
    if cancel is not None and cancel.is_set():
        raise JobCancelled("Cancelled by user")


def _emit(
    cb: Optional[ProgressCb],
    *,
    stage: str,
    percent: float,
    message: str,
    eta_s: float | None = None,
    cancel: CancelFlag = None,
    **extra,
) -> None:
    _check_cancel(cancel)
    if cb is None:
        return
    payload = {
        "stage": stage,
        "percent": float(np.clip(percent, 0.0, 100.0)),
        "message": message,
        "eta_s": eta_s,
        **extra,
    }
    try:
        cb(payload)
    except JobCancelled:
        raise
    except Exception as exc:
        logger.warning("Progress callback failed: %s", exc)


def ensure_data_dir() -> Path:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    return DATA_DIR


def _safe_slug(text: str, max_len: int = 48) -> str:
    s = re.sub(r"[^\w\-.]+", "_", text.strip(), flags=re.UNICODE)
    s = s.strip("._") or "media"
    return s[:max_len]


def _extract_youtube_id(url: str) -> str | None:
    """Fast regex YouTube video-ID extraction to allow zero-network cache hits."""
    if not url:
        return None
    for pat in _YT_ID_PATTERNS:
        m = pat.search(url)
        if m:
            return m.group(1)
    return None


@dataclass
class OfflineJobResult:
    title: str
    source_url: str
    full_mix_path: Path
    acapella_path: Path | None
    sample_rate: int
    full_t: np.ndarray
    full_midi: np.ndarray
    acapella_t: np.ndarray | None = None
    acapella_midi: np.ndarray | None = None
    meta: dict = field(default_factory=dict)
    audio_full: np.ndarray | None = field(default=None, repr=False)
    audio_acapella: np.ndarray | None = field(default=None, repr=False)
    full_raw: dict[str, np.ndarray] | None = field(default=None, repr=False)
    acapella_raw: dict[str, np.ndarray] | None = field(default=None, repr=False)


def parse_timestamp(text: str | None) -> float | None:
    """Parse '3:00', '1:02:03', '180', '3.5' → seconds. Empty → None."""
    if text is None:
        return None
    s = str(text).strip()
    if not s:
        return None
    if re.fullmatch(r"\d+(\.\d+)?", s):
        return float(s)
    parts = s.split(":")
    try:
        nums = [float(p) for p in parts]
    except ValueError as e:
        raise ValueError(f"Invalid time '{text}' (use m:ss or h:mm:ss)") from e
    if len(nums) == 2:
        return nums[0] * 60.0 + nums[1]
    if len(nums) == 3:
        return nums[0] * 3600.0 + nums[1] * 60.0 + nums[2]
    raise ValueError(f"Invalid time '{text}' (use m:ss or h:mm:ss)")


def format_timestamp(sec: float) -> str:
    sec = max(0.0, float(sec))
    h = int(sec // 3600)
    m = int((sec % 3600) // 60)
    s = sec % 60.0
    if h > 0:
        return f"{h}:{m:02d}:{s:04.1f}"
    return f"{m}:{s:04.1f}"


def probe_audio_info(path: Path, *, cancel: CancelFlag = None) -> tuple[float, int]:
    """
    Fast audio metadata lookup returning (duration_seconds, sample_rate)
    without decoding samples into memory.
    """
    _check_cancel(cancel)
    path = Path(path)
    if not path.is_file():
        raise FileNotFoundError(f"Audio file not found: {path}")
    try:
        import soundfile as sf

        info = sf.info(str(path))
        sr = int(info.samplerate)
        dur = float(info.duration)
        if sr > 0 and dur > 0:
            return dur, sr
    except Exception:
        pass

    ffprobe = shutil.which("ffprobe")
    if ffprobe:
        rc, out_s, _err_s = _run_cancellable_subprocess(
            [
                ffprobe,
                "-v",
                "error",
                "-select_streams",
                "a:0",
                "-show_entries",
                "stream=sample_rate:format=duration",
                "-of",
                "json",
                str(path),
            ],
            cancel=cancel,
        )
        if rc == 0 and out_s:
            try:
                data = json.loads(out_s)
                dur = float((data.get("format") or {}).get("duration") or 0.0)
                streams = data.get("streams") or []
                sr = int(streams[0].get("sample_rate") or 44100) if streams else 44100
                if sr > 0 and dur > 0:
                    return dur, sr
            except Exception:
                pass

    raise RuntimeError(f"Could not probe audio metadata for {path.name}")


def _ffmpeg_decode(
    path: Path,
    *,
    channels: int = 1,
    sample_rate: int = 44100,
    cancel: CancelFlag = None,
) -> tuple[np.ndarray, int]:
    _check_cancel(cancel)
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError(
            f"Could not read audio file {path.name} and ffmpeg is not installed."
        )
    if path.stat().st_size < 1024:
        raise RuntimeError(
            f"Audio file is empty or corrupt ({path.stat().st_size} bytes): {path.name}"
        )
    tmp = Path(tempfile.mkstemp(suffix=".wav")[1])
    try:
        cmd = [
            ffmpeg,
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-i",
            str(path),
            "-vn",
            "-ac",
            str(int(channels)),
            "-ar",
            str(int(sample_rate)),
            "-f",
            "wav",
            str(tmp),
        ]
        rc, out_s, err_s = _run_cancellable_subprocess(cmd, cancel=cancel)
        if rc != 0 or not tmp.is_file() or tmp.stat().st_size < 100:
            err = (err_s or out_s or "").strip()
            raise RuntimeError(
                f"ffmpeg could not decode {path.name} "
                f"(code {rc}, size {path.stat().st_size} bytes). "
                f"{err[-300:] if err else 'Invalid/corrupt audio file.'}"
            )
        import soundfile as sf

        data, sr = sf.read(str(tmp), always_2d=True, dtype="float32")
        return data, int(sr)
    finally:
        try:
            tmp.unlink(missing_ok=True)
        except Exception:
            pass


def load_audio_mono(path: Path, *, cancel: CancelFlag = None) -> tuple[np.ndarray, int]:
    """Load any common audio file → mono float32, native sample rate."""
    _check_cancel(cancel)
    path = Path(path)
    try:
        import soundfile as sf

        data, sr = sf.read(str(path), always_2d=True, dtype="float32")
        mono = data.mean(axis=1).astype(np.float32)
        return mono, int(sr)
    except Exception:
        pass
    try:
        data, sr = _ffmpeg_decode(path, channels=1, sample_rate=44100, cancel=cancel)
        return data.mean(axis=1).astype(np.float32), int(sr)
    except JobCancelled:
        raise
    except Exception:
        pass
    try:
        import torchaudio

        wav, sr = torchaudio.load(str(path))
        mono = wav.mean(dim=0).numpy().astype(np.float32)
        return mono, int(sr)
    except Exception as e:
        raise RuntimeError(
            f"Could not read audio file {path.name}. Check ffmpeg/soundfile: {e}"
        ) from e


def load_audio_stereo(path: Path, *, cancel: CancelFlag = None) -> tuple[np.ndarray, int]:
    """Load audio as shape (2, N) float32 for true stereo Demucs vocal separation."""
    _check_cancel(cancel)
    path = Path(path)
    try:
        import soundfile as sf

        data, sr = sf.read(str(path), always_2d=True, dtype="float32")
        if data.shape[1] >= 2:
            stereo = np.ascontiguousarray(data[:, :2].T, dtype=np.float32)
        else:
            mono = data[:, 0]
            stereo = np.stack([mono, mono], axis=0).astype(np.float32)
        return stereo, int(sr)
    except Exception:
        pass
    try:
        data, sr = _ffmpeg_decode(path, channels=2, sample_rate=44100, cancel=cancel)
        if data.shape[1] >= 2:
            stereo = np.ascontiguousarray(data[:, :2].T, dtype=np.float32)
        else:
            mono = data[:, 0]
            stereo = np.stack([mono, mono], axis=0).astype(np.float32)
        return stereo, int(sr)
    except JobCancelled:
        raise
    except Exception:
        pass
    try:
        import torchaudio

        wav, sr = torchaudio.load(str(path))
        arr = wav.numpy().astype(np.float32)
        if arr.ndim == 1:
            stereo = np.stack([arr, arr], axis=0)
        elif arr.shape[0] >= 2:
            stereo = np.ascontiguousarray(arr[:2], dtype=np.float32)
        else:
            stereo = np.stack([arr[0], arr[0]], axis=0)
        return stereo, int(sr)
    except Exception as e:
        raise RuntimeError(
            f"Could not read stereo audio file {path.name}: {e}"
        ) from e


def resample_mono(audio: np.ndarray, src_sr: int, dst_sr: int) -> np.ndarray:
    """High-speed C mono resample via soxr, with scipy / linear fallback."""
    x = np.asarray(audio, dtype=np.float32).reshape(-1)
    src_sr = int(src_sr)
    dst_sr = int(dst_sr)
    if src_sr == dst_sr or len(x) < 2:
        return x.astype(np.float32)
    try:
        import soxr

        return np.asarray(
            soxr.resample(x, src_sr, dst_sr, quality="HQ"), dtype=np.float32
        )
    except Exception:
        pass
    try:
        from scipy.signal import resample_poly

        g = gcd(dst_sr, src_sr)
        return resample_poly(x, dst_sr // g, src_sr // g).astype(np.float32)
    except Exception:
        pass
    n_out = max(1, int(round(len(x) * float(dst_sr) / float(src_sr))))
    xp = np.linspace(0.0, 1.0, len(x), endpoint=False)
    xq = np.linspace(0.0, 1.0, n_out, endpoint=False)
    return np.interp(xq, xp, x).astype(np.float32)


def resample_stereo(stereo: np.ndarray, src_sr: int, dst_sr: int) -> np.ndarray:
    """High-speed stereo (2, N) resample via soxr with fallback."""
    arr = np.asarray(stereo, dtype=np.float32)
    if arr.ndim == 1:
        m = resample_mono(arr, src_sr, dst_sr)
        return np.stack([m, m], axis=0)
    src_sr = int(src_sr)
    dst_sr = int(dst_sr)
    if src_sr == dst_sr or arr.shape[1] < 2:
        return arr[:2].astype(np.float32)
    try:
        import soxr

        out = soxr.resample(arr[:2].T, src_sr, dst_sr, quality="HQ")
        return np.ascontiguousarray(out.T, dtype=np.float32)
    except Exception:
        l = resample_mono(arr[0], src_sr, dst_sr)
        r = resample_mono(arr[1], src_sr, dst_sr)
        return np.stack([l, r], axis=0)


def save_wav(path: Path, mono: np.ndarray, sample_rate: int) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    x = np.asarray(mono, dtype=np.float32).reshape(-1)
    try:
        import soundfile as sf

        sf.write(str(path), x, int(sample_rate), subtype="PCM_16")
        return
    except Exception:
        pass
    import wave

    pcm = np.clip(x, -1.0, 1.0)
    ints = (pcm * 32767.0).astype(np.int16)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(int(sample_rate))
        w.writeframes(ints.tobytes())


def _ffmpeg_cut(
    src: Path,
    dst: Path,
    start_s: float,
    end_s: float,
    *,
    cancel: CancelFlag = None,
) -> None:
    """Cut [start_s, end_s) cleanly with ffmpeg (-ss after -i for accuracy)."""
    _check_cancel(cancel)
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("ffmpeg is required to cut audio clips.")
    if end_s <= start_s:
        raise ValueError("End time must be after start time.")
    dur = max(0.05, float(end_s) - float(start_s))
    dst.parent.mkdir(parents=True, exist_ok=True)
    codec_args = (
        ["-c:a", "pcm_s16le"]
        if dst.suffix.lower() == ".wav"
        else ["-c:a", "libmp3lame", "-b:a", "192k"]
    )
    cmd = [
        ffmpeg,
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-i",
        str(src),
        "-ss",
        f"{float(start_s):.3f}",
        "-t",
        f"{dur:.3f}",
        "-vn",
        "-ac",
        "2",
        "-ar",
        "44100",
        *codec_args,
        str(dst),
    ]
    rc, out_s, err_s = _run_cancellable_subprocess(cmd, cancel=cancel)
    if rc != 0 or not dst.is_file():
        err = (err_s or out_s or "unknown error").strip()
        raise RuntimeError(f"ffmpeg cut failed (code {rc}): {err[-500:]}")
    if dst.stat().st_size < 2048:
        try:
            dst.unlink(missing_ok=True)
        except Exception:
            pass
        raise RuntimeError(
            "ffmpeg cut produced an empty/invalid file. Check that the clip range falls inside the media."
        )


def _build_ydl_base_opts(*, fallback_clients: bool = False) -> dict:
    """
    Build future-proof yt-dlp Python API options from user prefs + system Deno/cookies.
    """
    prefs = load_prefs()
    opts: dict = {
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "socket_timeout": 10,
        "retries": 2,
    }

    deno = shutil.which("deno")
    if deno:
        opts["js_runtimes"] = {"deno": {"path": deno}}

    cookies_file = str(prefs.get("cookies_file") or "").strip()
    if cookies_file:
        cf_path = Path(cookies_file).expanduser()
        if cf_path.is_file():
            opts["cookiefile"] = str(cf_path)
    if "cookiefile" not in opts:
        browser = str(prefs.get("cookies_browser") or "").strip().lower()
        if browser:
            opts["cookiesfrombrowser"] = (browser, None, None, None)

    yt_args: dict[str, list[str]] = {}
    token = str(prefs.get("ytdlp_token") or "").strip()
    if token:
        yt_args["po_token"] = [token]
    if fallback_clients:
        yt_args["player_client"] = ["tv", "web_embedded", "web_safari"]
    if yt_args:
        opts["extractor_args"] = {"youtube": yt_args}

    return opts


def _is_ytdlp_retryable_error(exc: Exception) -> bool:
    s = str(exc).lower()
    return any(
        k in s
        for k in (
            "403",
            "forbidden",
            "sabr",
            "po_token",
            "po token",
            "sign in to confirm",
            "not a bot",
            "requested format is not available",
            "nsig",
            "n challenge",
        )
    )


def _cut_clip_to_path(
    *,
    src_path: Path,
    out_dir: Path,
    safe: str,
    mid: str,
    s0: float,
    s1: float,
    progress: Optional[ProgressCb],
    cancel: CancelFlag,
    keep_source: bool = False,
) -> Path:
    """Cut [s0, s1) without ever deleting cached full mixes or external user files."""
    from .library import cache_dir

    has_ffmpeg = shutil.which("ffmpeg") is not None
    expected_dur = float(s1 - s0)
    cut_path = out_dir / f"{safe}_{mid}_{int(s0)}-{int(s1)}_clip.wav"
    cache_root = cache_dir().resolve()
    out_root = out_dir.resolve()
    in_cache = False
    in_out_dir = False
    try:
        src_resolved = src_path.resolve()
        in_cache = src_resolved == cache_root or cache_root in src_resolved.parents
        in_out_dir = out_root in src_resolved.parents
    except Exception:
        in_cache = False
        in_out_dir = False

    def _maybe_cleanup_src(target: Path) -> None:
        if keep_source or in_cache or not in_out_dir:
            return
        try:
            if src_path.is_file() and src_path.resolve() != target.resolve():
                src_path.unlink(missing_ok=True)
        except Exception:
            pass

    _emit(
        progress,
        stage="download",
        percent=40.0,
        message=(
            f"Cutting clip {format_timestamp(s0)} → {format_timestamp(s1)} "
            f"({expected_dur:.1f}s)…"
        ),
        eta_s=None,
        cancel=cancel,
    )

    try:
        if not has_ffmpeg:
            raise RuntimeError("ffmpeg not found")
        if cut_path.is_file() and cut_path.stat().st_size < 4096:
            cut_path.unlink(missing_ok=True)
        _ffmpeg_cut(src_path, cut_path, s0, s1, cancel=cancel)
        _maybe_cleanup_src(cut_path)
        return cut_path
    except JobCancelled:
        raise
    except Exception as e:
        _check_cancel(cancel)
        _emit(
            progress,
            stage="download",
            percent=40.0,
            message=f"ffmpeg cut failed ({e}); cutting in memory…",
            eta_s=None,
            cancel=cancel,
        )
        audio, sr = load_audio_mono(src_path, cancel=cancel)
        i0 = max(0, int(s0 * sr))
        i1 = min(len(audio), int(s1 * sr))
        if i1 <= i0:
            raise ValueError(
                f"Clip range {format_timestamp(s0)}–{format_timestamp(s1)} "
                f"is outside this media ({len(audio) / sr:.1f}s long)."
            ) from e
        audio = audio[i0:i1]
        final = out_dir / f"{safe}_{mid}_{int(s0)}-{int(s1)}_clip.wav"
        save_wav(final, audio, sr)
        _maybe_cleanup_src(final)
        return final


def download_audio(
    url: str,
    *,
    progress: Optional[ProgressCb] = None,
    out_dir: Path | None = None,
    start_s: float | None = None,
    end_s: float | None = None,
    cancel: CancelFlag = None,
    prefetched_info: dict | None = None,
) -> tuple[Path, dict]:
    """
    Download best audio via yt-dlp as MP3 with optional clip window.

    Uses PO token / browser cookies / cookies.txt / Deno EJS and automatically
    falls back to alternate YouTube clients if the default client hits 403/SABR.
    """
    try:
        import yt_dlp
    except ImportError as e:
        raise RuntimeError(
            "yt-dlp is not installed. Run:\n  python3 -m pip install --user yt-dlp"
        ) from e

    if start_s is not None and end_s is not None and end_s <= start_s:
        raise ValueError("End time must be after start time.")

    out_dir = out_dir or ensure_data_dir()
    out_dir.mkdir(parents=True, exist_ok=True)
    _check_cancel(cancel)

    from .library import cache_full_mix, find_cached_full_mix, load_history

    t0 = time.perf_counter()
    last_pct = [0.0]
    s0 = float(start_s) if start_s is not None else None
    s1 = float(end_s) if end_s is not None else None
    clip_msg = ""
    if s0 is not None or s1 is not None:
        a = format_timestamp(s0 or 0.0)
        b = format_timestamp(s1) if s1 is not None else "end"
        clip_msg = f" (clip {a} → {b} only)"

    _emit(
        progress,
        stage="download",
        percent=2.0,
        message=f"Contacting source…{clip_msg}",
        eta_s=None,
        cancel=cancel,
    )

    info = prefetched_info
    mid = ""
    title = ""
    if info:
        if "entries" in info and info["entries"]:
            info = info["entries"][0]
        if info:
            mid = str(info.get("id") or "")
            title = str(info.get("title") or mid or "")

    # Fast local regex check for YouTube cache before touching the network
    regex_id = _extract_youtube_id(url)
    if not mid and regex_id:
        mid = regex_id

    cached = find_cached_full_mix(mid) if mid else None
    if cached is not None and not title:
        for e in load_history():
            if e.video_id == mid and e.title:
                title = e.title
                break

    if cached is None and not info:
        _emit(
            progress,
            stage="download",
            percent=4.0,
            message="Fetching track info…",
            eta_s=None,
            cancel=cancel,
        )
        probe_opts = _build_ydl_base_opts(fallback_clients=False)
        probe_opts["skip_download"] = True
        try:
            with yt_dlp.YoutubeDL(probe_opts) as ydl:
                info = ydl.extract_info(url, download=False)
                if info and "entries" in info and info["entries"]:
                    info = info["entries"][0]
                if info:
                    mid = str(info.get("id") or mid or "")
                    title = str(info.get("title") or mid or "media")
        except JobCancelled:
            raise
        except Exception:
            info = None
        _check_cancel(cancel)
        if mid:
            cached = find_cached_full_mix(mid)

    _check_cancel(cancel)
    if cached is not None and cached.is_file():
        path = cached
        _emit(
            progress,
            stage="download",
            percent=38.0,
            message=f"Using cached download ({cached.name})…",
            eta_s=None,
            cancel=cancel,
        )
    else:
        def hook(d: dict) -> None:
            _check_cancel(cancel)
            status = d.get("status")
            if status == "downloading":
                total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
                done = d.get("downloaded_bytes") or 0
                pct = (100.0 * done / total) if total else min(95.0, last_pct[0] + 0.5)
                last_pct[0] = pct
                speed = d.get("speed") or 0
                eta = d.get("eta")
                spd = f"{speed / 1e6:.1f} MB/s" if speed else "…"
                _emit(
                    progress,
                    stage="download",
                    percent=5.0 + 0.35 * pct,
                    message=f"Downloading audio… {pct:.0f}% ({spd})",
                    eta_s=float(eta) if eta is not None else None,
                    cancel=cancel,
                )
            elif status == "finished":
                _emit(
                    progress,
                    stage="download",
                    percent=38.0,
                    message="Download finished — preparing audio…",
                    eta_s=None,
                    cancel=cancel,
                )

        def post_hook(_d: dict) -> None:
            _check_cancel(cancel)

        outtmpl = str(out_dir / "%(id)s.%(ext)s")

        def _do_download(fallback_clients: bool) -> tuple[Path, dict]:
            ydl_opts = _build_ydl_base_opts(fallback_clients=fallback_clients)
            ydl_opts.update(
                {
                    "format": "bestaudio[ext=m4a]/bestaudio[ext=webm]/bestaudio/best",
                    "outtmpl": outtmpl,
                    "progress_hooks": [hook],
                    "postprocessor_hooks": [post_hook],
                    "noprogress": True,
                }
            )
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                inf = ydl.extract_info(url, download=True)
                if inf is None:
                    raise RuntimeError("Could not extract media info from this URL.")
                if "entries" in inf and inf["entries"]:
                    inf = inf["entries"][0]
                dl_path = Path(ydl.prepare_filename(inf))
                if not dl_path.is_file():
                    cand_matches = sorted(
                        out_dir.glob(f"{inf.get('id', 'media')}.*"),
                        key=lambda p: p.stat().st_mtime,
                    )
                    if cand_matches:
                        dl_path = cand_matches[-1]
                return dl_path, inf

        try:
            path, info = _do_download(False)
        except JobCancelled:
            raise
        except Exception as err1:
            if _is_ytdlp_retryable_error(err1):
                _emit(
                    progress,
                    stage="download",
                    percent=4.0,
                    message="Default client blocked; retrying fallback clients (tv / web_embedded)…",
                    eta_s=None,
                    cancel=cancel,
                )
                path, info = _do_download(True)
            else:
                raise

        mid = str(info.get("id") or mid or "clip")
        title = str(info.get("title") or title or path.stem)

        _check_cancel(cancel)
        if not path.is_file():
            matches = sorted(out_dir.glob(f"{mid}.*"), key=lambda p: p.stat().st_mtime)
            if matches:
                path = matches[-1]
            else:
                raise RuntimeError("Download finished but audio file was not found.")

        if path.stat().st_size < 2048:
            raise RuntimeError(
                f"Downloaded file looks empty ({path.stat().st_size} bytes): {path.name}"
            )

        if mid:
            try:
                path = cache_full_mix(mid, path)
            except Exception:
                pass

    if info is None:
        info = {"id": mid, "title": title, "webpage_url": url}
    if not mid:
        mid = str(info.get("id") or "clip")
    if not title:
        title = str(info.get("title") or path.stem)
    safe = _safe_slug(title)

    # Clip cut if requested
    if s0 is not None or s1 is not None:
        if s0 is None:
            s0 = 0.0
        if s1 is None:
            try:
                dur_full, _sr_full = probe_audio_info(path, cancel=cancel)
                s1 = dur_full
            except JobCancelled:
                raise
            except Exception:
                try:
                    audio_tmp, sr_tmp = load_audio_mono(path, cancel=cancel)
                    s1 = len(audio_tmp) / float(sr_tmp)
                except JobCancelled:
                    raise
                except Exception:
                    s1 = s0 + 30.0
        if s1 <= s0:
            raise ValueError("End time must be after start time.")

        path = _cut_clip_to_path(
            src_path=path,
            out_dir=out_dir,
            safe=safe,
            mid=mid,
            s0=s0,
            s1=s1,
            progress=progress,
            cancel=cancel,
        )

    _check_cancel(cancel)
    is_clip = s0 is not None or s1 is not None
    try:
        audio_dur, sr = probe_audio_info(path, cancel=cancel)
    except JobCancelled:
        raise
    except Exception:
        audio_tmp, sr = load_audio_mono(path, cancel=cancel)
        audio_dur = len(audio_tmp) / float(sr)

    if is_clip and s0 is not None and s1 is not None:
        expected = float(s1 - s0)
        if audio_dur > expected * 1.5 + 2.0 and audio_dur > expected + 5.0:
            raise RuntimeError(
                f"Clip cut failed: audio is {audio_dur:.1f}s but clip should be "
                f"~{expected:.1f}s. Demucs will not run on the full track."
            )

    ext_low = path.suffix.lower() or ".m4a"
    if ext_low in (".mp3", ".m4a", ".webm", ".opus", ".wav", ".flac", ".ogg"):
        if is_clip:
            final = path if ("_clip" in path.name and out_dir.resolve() in path.resolve().parents) else out_dir / f"{safe}_{mid}_{int(s0 or 0)}-{int(s1 or audio_dur)}_clip{ext_low}"
        else:
            final = path if (f"_full{ext_low}" in path.name) else out_dir / f"{safe}_{mid}_full{ext_low}"
        if path.resolve() != final.resolve():
            try:
                shutil.copy2(path, final)
            except Exception:
                final = path
    else:
        if is_clip:
            final = path if ("_clip" in path.name and out_dir.resolve() in path.resolve().parents) else out_dir / f"{safe}_{mid}_{int(s0 or 0)}-{int(s1 or audio_dur)}_clip.wav"
        else:
            final = out_dir / f"{safe}_{mid}_full.wav"
        if path.resolve() != final.resolve():
            audio_tmp, sr = load_audio_mono(path, cancel=cancel)
            save_wav(final, audio_tmp, sr)
        else:
            final = path

    elapsed = time.perf_counter() - t0
    title_out = title
    if is_clip:
        title_out = f"{title} [{format_timestamp(s0 or 0)}–{format_timestamp(s1 or audio_dur)}]"
    _emit(
        progress,
        stage="download",
        percent=42.0,
        message=(
            f"Saved {'clip' if is_clip else 'audio'}: {final.name} "
            f"({elapsed:.1f}s wall, {audio_dur:.1f}s audio)"
        ),
        eta_s=None,
        path=str(final),
        title=title_out,
        cancel=cancel,
    )
    return final, {
        "title": title_out,
        "id": info.get("id") or mid,
        "extractor": info.get("extractor"),
        "webpage_url": info.get("webpage_url") or url,
        "duration": audio_dur,
        "sample_rate": sr,
        "clip_start": s0,
        "clip_end": s1,
        "is_clip": is_clip,
    }


def _pick_demucs_device(*, allow_mps: bool = True) -> str:
    """
    Prefer CUDA → Apple MPS → CPU for htdemucs (override via AUDIO_NOTE_MONITOR_DEMUCS_DEVICE).
    """
    forced = (os.environ.get("AUDIO_NOTE_MONITOR_DEMUCS_DEVICE") or "").strip().lower()
    if forced in ("cpu", "cuda", "mps"):
        return forced
    try:
        import torch

        if torch.cuda.is_available():
            return "cuda"
        if allow_mps and hasattr(torch.backends, "mps") and torch.backends.mps.is_available():
            t = torch.zeros(1, device="mps")
            _ = (t + 1).item()
            return "mps"
    except Exception:
        pass
    return "cpu"


def release_demucs_cache() -> None:
    """Drop cached Demucs Separator weights to reclaim memory."""
    with _DEMUCS_CACHE_LOCK:
        _DEMUCS_SEP_CACHE.clear()
    try:
        import gc

        gc.collect()
    except Exception:
        pass


def _get_cached_separator(
    model: str,
    device: str,
    segment: float,
    *,
    overlap: float = 0.1,
    split: bool = True,
):
    from demucs.api import Separator

    key = (model, device, round(float(segment), 2), round(float(overlap), 2), bool(split))
    with _DEMUCS_CACHE_LOCK:
        sep = _DEMUCS_SEP_CACHE.get(key)
        if sep is not None:
            return sep, model

    last_err = None
    sep = None
    chosen = model
    for name in (model, "htdemucs"):
        try:
            sep = Separator(
                model=name,
                device=device,
                shifts=0,
                split=bool(split),
                overlap=float(overlap),
                segment=segment,
                progress=False,
            )
            chosen = name
            break
        except Exception as e:
            last_err = e
            sep = None
    if sep is None:
        raise RuntimeError(f"Could not load Demucs: {last_err}")

    with _DEMUCS_CACHE_LOCK:
        _DEMUCS_SEP_CACHE[(chosen, device, round(float(segment), 2), round(float(overlap), 2), bool(split))] = sep
    return sep, chosen


def _extract_vocals_stem(stems) -> np.ndarray:
    vocal = None
    if isinstance(stems, dict):
        for key in ("vocals", "vocal"):
            if key in stems:
                vocal = stems[key]
                break
    if vocal is None:
        raise RuntimeError("Demucs did not return a vocals stem.")
    if hasattr(vocal, "detach"):
        vocal = vocal.detach().cpu().numpy()
    v = np.asarray(vocal, dtype=np.float32)
    if v.ndim == 2:
        v = v.mean(axis=0)
    return v.astype(np.float32).reshape(-1)


def _run_demucs_on_device(
    stereo_44k: np.ndarray,
    *,
    sr: int,
    model: str,
    device: str,
    segment: float,
    overlap: float,
    progress: Optional[ProgressCb],
    truncated: bool,
    t0: float,
    cancel: CancelFlag,
) -> np.ndarray:
    import torch

    n_work = stereo_44k.shape[1]
    dur = n_work / float(sr)

    if dur <= segment * 1.15:
        _check_cancel(cancel)
        sep, model = _get_cached_separator(model, device, segment, overlap=overlap, split=True)
        wav = torch.from_numpy(np.ascontiguousarray(stereo_44k[:2], dtype=np.float32))
        _emit(
            progress,
            stage="separate",
            percent=46.0,
            message=f"Demucs single-pass on {device} ({dur:.1f}s)…",
            eta_s=max(1.0, dur * 0.25),
            cancel=cancel,
        )
        dem_done = [0]

        def _demucs_cb(info: dict) -> None:
            _check_cancel(cancel)
            if info.get("state") == "end":
                dem_done[0] += 1
            total_models = max(1, int(info.get("models") or 1))
            audio_len = max(1, int(info.get("audio_length") or n_work))
            seg_off = float(info.get("segment_offset") or 0.0)
            frac = max(float(dem_done[0]) / float(total_models), min(0.95, seg_off / float(audio_len)))
            _emit(
                progress,
                stage="separate",
                percent=46.0 + 25.0 * min(1.0, frac),
                message=f"Demucs single-pass on {device} ({dur:.1f}s)…",
                eta_s=None,
                cancel=cancel,
            )

        try:
            sep.update_parameter(callback=_demucs_cb)
            with torch.inference_mode():
                _origin, stems = sep.separate_tensor(wav, sr=sr)
        finally:
            try:
                sep.update_parameter(callback=None)
            except Exception:
                pass
        _check_cancel(cancel)
        v_out = _extract_vocals_stem(stems)[:n_work]
        if len(v_out) < n_work:
            v_out = np.pad(v_out, (0, n_work - len(v_out)))
        if not np.all(np.isfinite(v_out)):
            raise RuntimeError(f"Non-finite Demucs output on {device}")
        _emit(
            progress,
            stage="separate",
            percent=72.0,
            message=f"Demucs single-pass complete on {device}",
            eta_s=0.0,
            cancel=cancel,
        )
        return v_out

    # Multi-chunk track: use 10% Hann overlap with split=False (no double internal overlap)
    chunk_s = float(segment)
    hop_s = chunk_s * 0.90
    chunk_n = int(chunk_s * sr)
    hop_n = max(1, int(hop_s * sr))
    starts = list(range(0, n_work - chunk_n + 1, hop_n)) if n_work > chunk_n else [0]
    if starts[-1] + chunk_n < n_work:
        starts.append(n_work - chunk_n)

    try:
        sep, model = _get_cached_separator(model, device, segment, overlap=overlap, split=False)
    except Exception:
        sep, model = _get_cached_separator(model, device, segment, overlap=overlap, split=True)

    out_acc = np.zeros(n_work, dtype=np.float64)
    weight = np.zeros(n_work, dtype=np.float64)
    win = np.hanning(chunk_n).astype(np.float64)
    if len(win) != chunk_n:
        win = np.ones(chunk_n, dtype=np.float64)

    n_chunks = len(starts)
    for i, start in enumerate(starts):
        _check_cancel(cancel)
        end = min(n_work, start + chunk_n)
        piece = stereo_44k[:2, start:end]
        if piece.shape[1] < chunk_n:
            piece = np.pad(piece, ((0, 0), (0, chunk_n - piece.shape[1])))
        wav = torch.from_numpy(np.ascontiguousarray(piece, dtype=np.float32))

        elapsed = time.perf_counter() - t0
        rate = max(i / max(elapsed, 0.05), 0.05) if i > 0 else 1.25
        remain = (n_chunks - i) / rate
        note = " · capped" if truncated and i == 0 else ""
        _emit(
            progress,
            stage="separate",
            percent=44.0 + 28.0 * (i / max(1, n_chunks)),
            message=f"Demucs vocal strip: chunk {i + 1}/{n_chunks} ({100.0 * i / max(1, n_chunks):.0f}%){note}",
            eta_s=remain if i > 0 else max(2.0, n_chunks * 0.8),
            cancel=cancel,
        )

        with torch.inference_mode():
            _origin, stems = sep.separate_tensor(wav, sr=sr)
        _check_cancel(cancel)

        done_frac = (i + 1) / max(1, n_chunks)
        elapsed2 = time.perf_counter() - t0
        remain2 = (elapsed2 / max(done_frac, 1e-3)) * (1.0 - done_frac)
        _emit(
            progress,
            stage="separate",
            percent=44.0 + 28.0 * done_frac,
            message=f"Demucs vocal strip: chunk {i + 1}/{n_chunks} ({100.0 * done_frac:.0f}%){note}",
            eta_s=remain2,
            cancel=cancel,
        )

        v = _extract_vocals_stem(stems)[:chunk_n].astype(np.float64)
        if not np.all(np.isfinite(v)):
            raise RuntimeError(f"Non-finite Demucs chunk on {device}")
        n_put = min(chunk_n, n_work - start)
        w = win[:n_put]
        out_acc[start : start + n_put] += v[:n_put] * w
        weight[start : start + n_put] += w

    weight = np.maximum(weight, 1e-8)
    return (out_acc / weight).astype(np.float32)


def _demucs_separate_vocals_array(
    mix_path: Path,
    *,
    progress: Optional[ProgressCb] = None,
    out_dir: Path | None = None,
    model: str = "htdemucs",
    max_seconds: float | None = None,
    is_clip: bool = False,
    cancel: CancelFlag = None,
    stereo_audio: np.ndarray | None = None,
    stereo_sr: int | None = None,
) -> tuple[Path, np.ndarray, int]:
    """
    Fast offline vocal stem via Demucs on true stereo audio (MPS/CUDA → CPU fallback).
    Returns `(out_path, vocals_mono_float32, orig_sr)` so callers avoid re-reading WAV.
    """
    try:
        import torch
    except ImportError as e:
        raise RuntimeError(
            "demucs / torch not installed. Run:\n  python3 -m pip install --user demucs"
        ) from e

    _check_cancel(cancel)
    _ = out_dir or ensure_data_dir()
    mix_path = Path(mix_path)
    if stereo_audio is not None and stereo_sr:
        stereo = stereo_audio
        orig_sr = int(stereo_sr)
    else:
        stereo, orig_sr = load_audio_stereo(mix_path, cancel=cancel)
        orig_sr = int(orig_sr)
    n_orig = stereo.shape[1]

    truncated = False
    if max_seconds is not None and max_seconds > 0:
        max_n = int(float(max_seconds) * orig_sr)
        if n_orig > max_n:
            stereo = stereo[:, :max_n]
            truncated = True

    work_sr = 44100
    if orig_sr != work_sr:
        stereo = resample_stereo(stereo, orig_sr, work_sr)
    sr = work_sr
    n_work = stereo.shape[1]
    dur = n_work / float(sr)

    try:
        prev_threads = torch.get_num_threads()
        torch.set_num_threads(max(1, min(8, os.cpu_count() or 4)))
    except Exception:
        prev_threads = None

    device = _pick_demucs_device(allow_mps=True)
    segment = 7.8
    overlap = 0.1

    scope = "clip" if (is_clip or "_clip" in mix_path.name) else "full track"
    _emit(
        progress,
        stage="separate",
        percent=44.0,
        message=(
            f"Demucs acapella on {scope} ({dur:.1f}s) · "
            f"model «{model}» · {device}…" + (" · truncated" if truncated else "")
        ),
        eta_s=None,
        cancel=cancel,
    )

    t0 = time.perf_counter()
    try:
        try:
            v_out = _run_demucs_on_device(
                stereo,
                sr=sr,
                model=model,
                device=device,
                segment=segment,
                overlap=overlap,
                progress=progress,
                truncated=truncated,
                t0=t0,
                cancel=cancel,
            )
        except JobCancelled:
            raise
        except Exception as exc:
            if device != "cpu":
                logger.warning("Demucs %s failed (%s); falling back to CPU", device, exc)
                device = "cpu"
                v_out = _run_demucs_on_device(
                    stereo,
                    sr=sr,
                    model=model,
                    device="cpu",
                    segment=segment,
                    overlap=overlap,
                    progress=progress,
                    truncated=truncated,
                    t0=t0,
                    cancel=cancel,
                )
            else:
                raise
    finally:
        if device == "mps":
            try:
                torch.mps.empty_cache()
            except Exception:
                pass
        if prev_threads is not None:
            try:
                torch.set_num_threads(prev_threads)
            except Exception:
                pass

    if int(orig_sr) != int(work_sr):
        v_out = resample_mono(v_out, work_sr, orig_sr)
    peak = float(np.max(np.abs(v_out))) if len(v_out) else 0.0
    if peak > 1e-6 and peak < 0.15:
        v_out = np.clip(v_out * (0.35 / peak), -1.0, 1.0).astype(np.float32)

    stem = mix_path.stem
    for suffix in ("_full", "_clip"):
        if stem.endswith(suffix):
            stem = stem[: -len(suffix)]
            break
    out_path = mix_path.with_name(stem + "_acapella.wav")
    if out_path == mix_path:
        out_path = mix_path.with_name(mix_path.stem + "_acapella.wav")
    save_wav(out_path, v_out, int(orig_sr))

    elapsed = time.perf_counter() - t0
    _emit(
        progress,
        stage="separate",
        percent=72.0,
        message=f"Vocals ready in {elapsed:.1f}s on {device} → {out_path.name} ({orig_sr} Hz)",
        eta_s=None,
        path=str(out_path),
        cancel=cancel,
    )
    return out_path, v_out, int(orig_sr)


def demucs_separate_vocals(
    mix_path: Path,
    *,
    progress: Optional[ProgressCb] = None,
    out_dir: Path | None = None,
    model: str = "htdemucs",
    max_seconds: float | None = None,
    is_clip: bool = False,
    cancel: CancelFlag = None,
) -> Path:
    """Offline vocal stem via Demucs on true stereo audio; returns output WAV Path."""
    out_path, _v_out, _sr = _demucs_separate_vocals_array(
        mix_path,
        progress=progress,
        out_dir=out_dir,
        model=model,
        max_seconds=max_seconds,
        is_clip=is_clip,
        cancel=cancel,
    )
    return out_path


def _fill_short_midi_gaps(midis: np.ndarray, max_gap: int = 8) -> np.ndarray:
    """Linear-fill short NaN runs between voiced frames."""
    m = np.asarray(midis, dtype=np.float64).copy()
    n = len(m)
    if n < 3:
        return m
    i = 0
    while i < n:
        if np.isfinite(m[i]):
            i += 1
            continue
        j = i
        while j < n and not np.isfinite(m[j]):
            j += 1
        gap = j - i
        left = i - 1
        right = j if j < n else -1
        if (
            gap <= max_gap
            and left >= 0
            and right >= 0
            and np.isfinite(m[left])
            and np.isfinite(m[right])
        ):
            for k in range(i, j):
                a = (k - left) / float(right - left)
                m[k] = (1.0 - a) * m[left] + a * m[right]
        i = j
    return m


def crepe_sensitivity_params(sensitivity: float) -> dict:
    """Map UI sensitivity 0..1 → CREPE confidence & energy gate thresholds."""
    s = float(np.clip(sensitivity, 0.0, 1.0))
    return {
        "conf_thr": 0.18 - 0.125 * s,
        "energy_mul": 0.10 - 0.07 * s,
        "energy_mul_aca": 0.12 - 0.08 * s,
        "gap_fill": int(round(2 + 4 * s)),
        "smooth_a": 0.55 + 0.15 * s,
    }


def crepe_track_audio_with_raw(
    mono: np.ndarray,
    sample_rate: int,
    *,
    progress: Optional[ProgressCb] = None,
    stage: str = "track",
    percent_start: float = 72.0,
    percent_end: float = 98.0,
    hop_s: float = 0.02,
    label: str = "audio",
    cancel: CancelFlag = None,
    sensitive: bool = True,
    sensitivity: float | None = None,
) -> tuple[np.ndarray, np.ndarray, dict[str, np.ndarray]]:
    """
    Run active-frame batched CREPE + harmonic-aware Viterbi + hysteresis voicing.
    Returns `(times, midis, raw_frame_dict)` so Re-Track can run in milliseconds.
    """
    from .crepe import default_crepe_model, get_crepe_tracker, pick_device
    from .notes import frequency_to_midi
    from .pitch_post import decode_crepe_posteriors_offline, finalize_pitch_curve

    x = np.asarray(mono, dtype=np.float32).reshape(-1)
    sr = int(sample_rate)
    if len(x) < 512:
        empty = np.zeros(0, dtype=np.float64)
        return empty, empty, {"raw_hz": empty, "raw_conf": empty, "raw_rms": empty, "raw_odd": empty}

    if sensitivity is None:
        sensitivity = 0.55 if sensitive else 0.25

    _check_cancel(cancel)
    span = max(1e-6, percent_end - percent_start)
    t0 = time.perf_counter()

    try:
        import torch
        import torchcrepe

        device = pick_device()
        model = default_crepe_model(device)
        fmin, fmax = 50.0, 1800.0
        target_sr = 16000
        hop_s = float(hop_s)
        if sensitive and hop_s > 0.025:
            hop_s = 0.02
        hop_16k = max(160, int(round(hop_s * target_sr)))
        on_gpu = device in ("mps", "cuda")
        batch_size = 512 if on_gpu else 128
        is_aca = "acapella" in (label or "").lower() or "vocal" in (label or "").lower()

        _emit(
            progress,
            stage=stage,
            percent=percent_start,
            message=(
                f"CREPE ({label}, {model}) on {device} · {sr} Hz · "
                f"hop {hop_s * 1000:.0f} ms…"
            ),
            eta_s=None,
            cancel=cancel,
        )

        # Fast C resampling via soxr
        _check_cancel(cancel)
        x16_raw = resample_mono(x, sr, target_sr).astype(np.float32)
        _check_cancel(cancel)
        if len(x16_raw):
            x16_raw = x16_raw - float(np.mean(x16_raw))
        peak_raw = float(np.max(np.abs(x16_raw))) if len(x16_raw) else 0.0

        x16_norm = x16_raw.copy()
        if peak_raw > 1e-8:
            x16_norm = np.clip(x16_norm * (0.85 / peak_raw), -1.0, 1.0).astype(np.float32)

        win_len = 1024
        n_src = len(x16_raw)
        n_frames = max(1, 1 + max(0, (n_src - 1) // hop_16k))
        total_padded = (n_frames - 1) * hop_16k + win_len
        pad_left = 512
        pad_right = max(512, total_padded - pad_left - n_src)

        raw_padded = np.pad(x16_raw, (pad_left, pad_right))
        norm_padded = np.pad(x16_norm, (pad_left, pad_right))

        raw_frames = np.lib.stride_tricks.sliding_window_view(raw_padded, win_len)[::hop_16k][:n_frames]
        norm_frames = np.lib.stride_tricks.sliding_window_view(norm_padded, win_len)[::hop_16k][:n_frames]

        rms_all = np.sqrt(np.mean(np.square(raw_frames, dtype=np.float64), axis=1))
        times = (np.arange(n_frames, dtype=np.float64) * hop_16k) / float(target_sr)

        loud_p90 = float(np.percentile(rms_all, 90)) if len(rms_all) > 20 else float(np.max(rms_all))
        act_thr = max(5e-5, loud_p90 * 0.012)
        active_idx = np.nonzero(rms_all >= act_thr)[0]
        _emit(
            progress,
            stage=stage,
            percent=percent_start + span * 0.04,
            message=f"Analyzing {len(active_idx)} active frames…",
            eta_s=None,
            cancel=cancel,
        )

        prev_threads = None
        if device == "cpu":
            try:
                prev_threads = torch.get_num_threads()
                torch.set_num_threads(max(1, min(8, os.cpu_count() or 4)))
            except Exception:
                prev_threads = None

        probs_active = np.zeros((len(active_idx), 360), dtype=np.float32)
        active_raw_frames = (
            np.ascontiguousarray(raw_frames[active_idx], dtype=np.float32)
            if len(active_idx) > 0
            else np.zeros((0, win_len), dtype=np.float32)
        )

        try:
            n_act = len(active_idx)
            if n_act > 0:
                act_norm = np.ascontiguousarray(norm_frames[active_idx], dtype=np.float32)
                mean_f = np.mean(act_norm, axis=1, keepdims=True)
                act_norm = act_norm - mean_f
                std_f = np.maximum(np.std(act_norm, axis=1, keepdims=True), 1e-10)
                act_norm = act_norm / std_f

                n_batches = max(1, (n_act + batch_size - 1) // batch_size)
                for bi in range(n_batches):
                    _check_cancel(cancel)
                    b0 = bi * batch_size
                    b1 = min(n_act, b0 + batch_size)
                    batch_t = torch.from_numpy(np.ascontiguousarray(act_norm[b0:b1])).to(device)
                    with torch.inference_mode():
                        probs_t = torchcrepe.infer(batch_t, model=model, device=device)
                    probs_active[b0:b1] = probs_t.detach().float().cpu().numpy()
                    _check_cancel(cancel)

                    frac = (bi + 1) / float(n_batches)
                    elapsed = time.perf_counter() - t0
                    remain = (elapsed / max(frac, 1e-3)) * (1.0 - frac)
                    _emit(
                        progress,
                        stage=stage,
                        percent=percent_start + span * (0.04 + 0.88 * frac),
                        message=f"CREPE {label} on {device}: {100.0 * frac:.0f}% ({b1}/{n_act} active frames)",
                        eta_s=remain if bi > 0 else None,
                        cancel=cancel,
                    )
        finally:
            if prev_threads is not None:
                try:
                    torch.set_num_threads(prev_threads)
                except Exception:
                    pass
            if device == "mps":
                try:
                    torch.mps.empty_cache()
                except Exception:
                    pass

        _emit(
            progress,
            stage=stage,
            percent=percent_start + span * 0.94,
            message="Stabilizing pitch contour…",
            eta_s=None,
            cancel=cancel,
        )
        raw_dict = decode_crepe_posteriors_offline(
            probs_active,
            active_idx,
            active_raw_frames,
            n_frames,
            rms_all,
            fmin=fmin,
            fmax=fmax,
            sr=target_sr,
            hop_s=hop_s,
            cancel_check=lambda: _check_cancel(cancel),
        )
        midis = finalize_pitch_curve(
            raw_dict["raw_hz"],
            raw_dict["raw_conf"],
            raw_dict["raw_rms"],
            sensitivity=float(sensitivity),
            is_acapella=is_aca,
            fmin=fmin,
            fmax=fmax,
            hop_s=hop_s,
            raw_odd=raw_dict.get("raw_odd"),
        )
        n_voiced = int(np.isfinite(midis).sum())
        elapsed = time.perf_counter() - t0
        _emit(
            progress,
            stage=stage,
            percent=percent_end,
            message=(
                f"CREPE {label} done in {elapsed:.1f}s on {device} "
                f"({n_voiced}/{len(times)} voiced)"
            ),
            eta_s=0.0,
            cancel=cancel,
        )
        return times, midis, raw_dict
    except JobCancelled:
        raise
    except Exception as e:
        _emit(
            progress,
            stage=stage,
            percent=percent_start,
            message=f"CREPE batch unavailable ({e}); using streaming fallback…",
            eta_s=None,
            cancel=cancel,
        )

    tr = get_crepe_tracker()
    if tr is None:
        raise RuntimeError("CREPE tracker unavailable (install torchcrepe).")
    tr.reset_state()
    tr.fmin = 45.0
    tr.fmax = 2000.0
    tr.conf_threshold = float(crepe_sensitivity_params(sensitivity)["conf_thr"])
    tr.smooth = float(crepe_sensitivity_params(sensitivity)["smooth_a"])

    hop = max(1, int(round(hop_s * sr)))
    win = max(hop, int(round(0.08 * sr)))
    starts = list(range(0, max(1, len(x) - win + 1), hop)) or [0]

    peak = float(np.max(np.abs(x))) if len(x) else 0.0
    x_norm = np.clip(x * (0.9 / peak), -1.0, 1.0).astype(np.float32) if peak > 1e-8 else x

    times = np.zeros(len(starts), dtype=np.float64)
    raw_hz = np.zeros(len(starts), dtype=np.float64)
    raw_conf = np.zeros(len(starts), dtype=np.float64)
    raw_rms = np.zeros(len(starts), dtype=np.float64)
    t0 = time.perf_counter()

    for i, start in enumerate(starts):
        if i % 10 == 0:
            _check_cancel(cancel)
        chunk = x_norm[start : start + win]
        orig_chunk = x[start : start + win]
        if len(chunk) < win:
            chunk = np.pad(chunk, (0, win - len(chunk)))
        times[i] = (start + 0.5 * win) / float(sr)
        raw_rms[i] = float(np.sqrt(np.mean(np.square(orig_chunk, dtype=np.float64)))) if len(orig_chunk) else 0.0
        try:
            hz, conf = tr.estimate(chunk, sr)
        except Exception:
            hz, conf = None, 0.0
        raw_hz[i] = float(hz) if hz is not None else 0.0
        raw_conf[i] = float(conf)

        if i % 25 == 0 or i == len(starts) - 1:
            frac = (i + 1) / len(starts)
            elapsed = time.perf_counter() - t0
            rate = (i + 1) / max(elapsed, 1e-3)
            remain = (len(starts) - i - 1) / max(rate, 1e-3)
            _emit(
                progress,
                stage=stage,
                percent=percent_start + span * frac,
                message=f"CREPE tracking {label}: {100.0 * frac:.0f}% ({i + 1}/{len(starts)})",
                eta_s=remain,
                cancel=cancel,
            )

    midis = finalize_pitch_curve(
        raw_hz,
        raw_conf,
        raw_rms,
        sensitivity=float(sensitivity),
        is_acapella="acapella" in (label or "").lower(),
        hop_s=float(hop_s),
    )
    return times, midis, {"raw_hz": raw_hz, "raw_conf": raw_conf, "raw_rms": raw_rms}


def crepe_track_audio(
    mono: np.ndarray,
    sample_rate: int,
    *,
    progress: Optional[ProgressCb] = None,
    stage: str = "track",
    percent_start: float = 72.0,
    percent_end: float = 98.0,
    hop_s: float = 0.02,
    label: str = "audio",
    cancel: CancelFlag = None,
    sensitive: bool = True,
    sensitivity: float | None = None,
) -> tuple[np.ndarray, np.ndarray]:
    """Run fast batched harmonic-aware CREPE over a mono buffer, returning `(times, midis)`."""
    times, midis, _raw = crepe_track_audio_with_raw(
        mono,
        sample_rate,
        progress=progress,
        stage=stage,
        percent_start=percent_start,
        percent_end=percent_end,
        hop_s=hop_s,
        label=label,
        cancel=cancel,
        sensitive=sensitive,
        sensitivity=sensitivity,
    )
    return times, midis


def _serialize_raw_dict(raw: dict[str, np.ndarray] | None) -> dict[str, list[float]] | None:
    if not raw or "raw_hz" not in raw or len(raw["raw_hz"]) == 0:
        return None
    out: dict[str, list[float]] = {
        "hz": np.round(np.asarray(raw["raw_hz"], dtype=np.float64), 2).tolist(),
        "conf": np.round(np.asarray(raw["raw_conf"], dtype=np.float64), 4).tolist(),
        "rms": np.round(np.asarray(raw["raw_rms"], dtype=np.float64), 5).tolist(),
    }
    if raw.get("raw_odd") is not None and len(raw["raw_odd"]) == len(raw["raw_hz"]):
        out["odd"] = np.round(np.asarray(raw["raw_odd"], dtype=np.float64), 4).tolist()
    if raw.get("raw_sub") is not None and len(raw["raw_sub"]) == len(raw["raw_hz"]):
        out["sub"] = np.round(np.asarray(raw["raw_sub"], dtype=np.float64), 4).tolist()
    return out


def _write_pitch_sidecar(
    *,
    full_path: Path,
    acapella_path: Path | None,
    title: str,
    url: str,
    meta: dict,
    sr: int,
    duration: float,
    sensitivity: float,
    full_t: np.ndarray,
    full_midi: np.ndarray,
    aca_t: np.ndarray | None,
    aca_midi: np.ndarray | None,
    full_raw: dict[str, np.ndarray] | None = None,
    aca_raw: dict[str, np.ndarray] | None = None,
) -> Path | None:
    sidecar = full_path.with_suffix(".pitch.json")
    try:
        payload = {
            "title": title,
            "url": url,
            "id": meta.get("id"),
            "sample_rate": sr,
            "full_mix": str(full_path),
            "acapella": str(acapella_path) if acapella_path else None,
            "crepe_sensitivity": float(sensitivity),
            "decoder_version": int(meta.get("decoder_version") or _DECODER_VERSION),
            "clip_start": meta.get("clip_start"),
            "clip_end": meta.get("clip_end"),
            "duration": float(meta.get("duration") or duration),
            "full_t": np.round(np.asarray(full_t, dtype=np.float64), 3).tolist(),
            "full_midi": [None if not np.isfinite(m) else round(float(m), 3) for m in full_midi],
            "acapella_t": None if aca_t is None else np.round(np.asarray(aca_t, dtype=np.float64), 3).tolist(),
            "acapella_midi": None
            if aca_midi is None
            else [None if not np.isfinite(m) else round(float(m), 3) for m in aca_midi],
            "full_raw": _serialize_raw_dict(full_raw),
            "acapella_raw": _serialize_raw_dict(aca_raw),
        }
        sidecar.parent.mkdir(parents=True, exist_ok=True)
        tmp = sidecar.with_name(f"{sidecar.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(payload), encoding="utf-8")
        os.replace(tmp, sidecar)
        return sidecar if sidecar.is_file() else None
    except Exception:
        return None


def _load_raw_from_sidecar(
    full_path: Path,
) -> tuple[dict[str, np.ndarray] | None, dict[str, np.ndarray] | None, int]:
    sidecar = full_path.with_suffix(".pitch.json")
    if not sidecar.is_file():
        return None, None, 0
    try:
        data = json.loads(sidecar.read_text(encoding="utf-8"))
    except Exception:
        return None, None, 0

    def _decode(d: dict | None) -> dict[str, np.ndarray] | None:
        if not isinstance(d, dict) or not d.get("hz"):
            return None
        out = {
            "raw_hz": np.asarray(d["hz"], dtype=np.float64),
            "raw_conf": np.asarray(d["conf"], dtype=np.float64),
            "raw_rms": np.asarray(d["rms"], dtype=np.float64),
        }
        if d.get("odd") is not None:
            out["raw_odd"] = np.asarray(d["odd"], dtype=np.float64)
        if d.get("sub") is not None:
            out["raw_sub"] = np.asarray(d["sub"], dtype=np.float64)
        return out

    return _decode(data.get("full_raw")), _decode(data.get("acapella_raw")), int(data.get("decoder_version") or 0)


def retrack_existing_job(
    result: OfflineJobResult,
    *,
    progress: Optional[ProgressCb] = None,
    cancel: CancelFlag = None,
    sensitivity: float = 0.55,
) -> OfflineJobResult:
    """Instant sensitivity Re-Track using cached raw CREPE outputs (upgrades legacy caches automatically)."""
    from .pitch_post import finalize_pitch_curve

    _check_cancel(cancel)
    full_path = Path(result.full_mix_path)
    if not full_path.is_file():
        raise FileNotFoundError(f"Full mix missing: {full_path}")

    acapella_path = result.acapella_path
    full_raw = result.full_raw
    aca_raw = result.acapella_raw
    decoder_ver = int((result.meta or {}).get("decoder_version") or 0)
    if (full_raw is None and aca_raw is None) or decoder_ver < _DECODER_VERSION:
        s_full, s_aca, s_ver = _load_raw_from_sidecar(full_path)
        full_raw = full_raw or s_full
        aca_raw = aca_raw or s_aca
        decoder_ver = max(decoder_ver, s_ver)

    aca_t = result.acapella_t
    aca_midi = result.acapella_midi
    full_t = result.full_t
    full_midi = result.full_midi
    sr = int(result.sample_rate or 44100)
    full_audio = result.audio_full
    aca_audio = result.audio_acapella

    can_fast_aca = aca_raw is not None and aca_t is not None and len(aca_t) == len(aca_raw["raw_hz"])
    can_fast_full = (
        len(full_t) == 0
        or (full_raw is not None and len(full_t) == len(full_raw["raw_hz"]))
    )
    decoder_up_to_date = decoder_ver >= _DECODER_VERSION

    if decoder_up_to_date and (can_fast_aca or can_fast_full) and (aca_raw is not None or full_raw is not None):
        _emit(
            progress,
            stage="track",
            percent=20.0,
            message=f"Updating curve at {100 * sensitivity:.0f}% sensitivity…",
            eta_s=0.0,
            cancel=cancel,
        )
        if can_fast_aca and aca_raw is not None:
            aca_midi = finalize_pitch_curve(
                aca_raw["raw_hz"],
                aca_raw["raw_conf"],
                aca_raw["raw_rms"],
                sensitivity=sensitivity,
                is_acapella=True,
                raw_odd=aca_raw.get("raw_odd"),
            )
        _emit(
            progress,
            stage="track",
            percent=70.0,
            message="Finalizing pitch contour…",
            eta_s=0.0,
            cancel=cancel,
        )
        if full_raw is not None and len(full_t) == len(full_raw["raw_hz"]):
            full_midi = finalize_pitch_curve(
                full_raw["raw_hz"],
                full_raw["raw_conf"],
                full_raw["raw_rms"],
                sensitivity=sensitivity,
                is_acapella=False,
                raw_odd=full_raw.get("raw_odd"),
            )
    else:
        _emit(
            progress,
            stage="track",
            percent=5.0,
            message=f"Re-tracking sensitivity {100 * sensitivity:.0f}%…",
            eta_s=None,
            cancel=cancel,
        )
        if full_audio is None:
            full_audio, sr = load_audio_mono(full_path, cancel=cancel)
        if acapella_path is not None and Path(acapella_path).is_file():
            if aca_audio is None:
                aca_audio, sr_a = load_audio_mono(acapella_path, cancel=cancel)
                if int(sr_a) != int(sr):
                    aca_audio = resample_mono(aca_audio, int(sr_a), int(sr))
            _check_cancel(cancel)
            aca_t, aca_midi, aca_raw = crepe_track_audio_with_raw(
                aca_audio,
                sr,
                progress=progress,
                stage="track_acapella",
                percent_start=10.0,
                percent_end=92.0,
                hop_s=0.02,
                label="acapella",
                cancel=cancel,
                sensitive=True,
                sensitivity=sensitivity,
            )
            full_t = np.zeros(0, dtype=np.float64)
            full_midi = np.zeros(0, dtype=np.float64)
            full_raw = None
        else:
            _check_cancel(cancel)
            full_t, full_midi, full_raw = crepe_track_audio_with_raw(
                full_audio,
                sr,
                progress=progress,
                stage="track_full",
                percent_start=10.0,
                percent_end=95.0,
                hop_s=0.02,
                label="full mix",
                cancel=cancel,
                sensitive=True,
                sensitivity=sensitivity,
            )

    meta = dict(result.meta or {})
    meta["crepe_sensitivity"] = float(sensitivity)
    meta["decoder_version"] = _DECODER_VERSION
    meta["retracked"] = True
    dur = float(meta.get("duration") or ((len(full_audio) / float(sr)) if full_audio is not None else 0.0))
    sidecar = _write_pitch_sidecar(
        full_path=full_path,
        acapella_path=Path(acapella_path) if acapella_path else None,
        title=result.title,
        url=result.source_url,
        meta=meta,
        sr=sr,
        duration=dur,
        sensitivity=sensitivity,
        full_t=full_t,
        full_midi=full_midi,
        aca_t=aca_t,
        aca_midi=aca_midi,
        full_raw=full_raw,
        aca_raw=aca_raw,
    )

    out = OfflineJobResult(
        title=result.title,
        source_url=result.source_url,
        full_mix_path=full_path,
        acapella_path=Path(acapella_path) if acapella_path else None,
        sample_rate=sr,
        full_t=np.asarray(full_t, dtype=np.float64).copy(),
        full_midi=np.asarray(full_midi, dtype=np.float64).copy(),
        acapella_t=None if aca_t is None else np.asarray(aca_t, dtype=np.float64).copy(),
        acapella_midi=None if aca_midi is None else np.asarray(aca_midi, dtype=np.float64).copy(),
        meta=meta,
        audio_full=full_audio,
        audio_acapella=aca_audio,
        full_raw=full_raw,
        acapella_raw=aca_raw,
    )
    try:
        from .library import register_job_result

        register_job_result(
            out,
            video_id=str(meta.get("id") or ""),
            pitch_path=sidecar,
        )
    except Exception:
        pass

    _emit(
        progress,
        stage="done",
        percent=100.0,
        message=f"Re-track done (sensitivity {100 * sensitivity:.0f}%).",
        eta_s=0.0,
        cancel=cancel,
    )
    return out


def _finish_separate_and_track(
    *,
    full_path: Path,
    meta: dict,
    source_url: str,
    progress: Optional[ProgressCb],
    skip_separate: bool,
    force_reprocess: bool,
    cancel: CancelFlag,
    sensitivity: float,
    is_clip: bool,
) -> OfflineJobResult:
    from .library import register_job_result

    # Decode source audio ONCE in stereo; derive mono full mix directly in memory
    stereo_full, sr = load_audio_stereo(full_path, cancel=cancel)
    full_audio = np.mean(stereo_full, axis=0, dtype=np.float32)
    acapella_path = None
    aca_audio = None

    if not skip_separate:
        _check_cancel(cancel)
        stem = full_path.stem
        for suffix in ("_full", "_clip"):
            if stem.endswith(suffix):
                stem = stem[: -len(suffix)]
                break
        existing_aca = full_path.with_name(stem + "_acapella.wav")
        if not existing_aca.is_file():
            alt = full_path.with_name(
                full_path.stem.replace("_full", "") + "_acapella.wav"
            )
            if alt.is_file():
                existing_aca = alt

        reuse_aca = (
            not force_reprocess
            and existing_aca.is_file()
            and existing_aca.stat().st_size > 4096
        )
        if reuse_aca:
            try:
                _ = probe_audio_info(existing_aca, cancel=cancel)
            except JobCancelled:
                raise
            except Exception:
                reuse_aca = False

        if reuse_aca:
            _emit(
                progress,
                stage="separate",
                percent=70.0,
                message=f"Using cached acapella ({existing_aca.name})…",
                eta_s=None,
                cancel=cancel,
            )
            acapella_path = existing_aca
            aca_audio, sr_a = load_audio_mono(acapella_path, cancel=cancel)
            if int(sr_a) != int(sr):
                aca_audio = resample_mono(aca_audio, int(sr_a), int(sr))
                try:
                    save_wav(acapella_path, aca_audio, int(sr))
                except Exception:
                    pass
        else:
            acapella_path, aca_audio, sr_a = _demucs_separate_vocals_array(
                full_path,
                progress=progress,
                is_clip=is_clip,
                max_seconds=None,
                cancel=cancel,
                stereo_audio=stereo_full,
                stereo_sr=sr,
            )

        if aca_audio is None or len(aca_audio) < 512:
            raise RuntimeError("Demucs produced empty acapella audio.")
    else:
        _emit(
            progress,
            stage="separate",
            percent=72.0,
            message="Skipping vocal separation.",
            eta_s=None,
            cancel=cancel,
        )

    hop = 0.02
    aca_t = aca_midi = aca_raw = None
    full_t = np.zeros(0, dtype=np.float64)
    full_midi = np.zeros(0, dtype=np.float64)
    full_raw = None

    if aca_audio is not None:
        _check_cancel(cancel)
        aca_t, aca_midi, aca_raw = crepe_track_audio_with_raw(
            aca_audio,
            sr,
            progress=progress,
            stage="track_acapella",
            percent_start=72.0,
            percent_end=98.0,
            hop_s=hop,
            label="acapella",
            cancel=cancel,
            sensitive=True,
            sensitivity=sensitivity,
        )
    else:
        full_t, full_midi, full_raw = crepe_track_audio_with_raw(
            full_audio,
            sr,
            progress=progress,
            stage="track_full",
            percent_start=72.0,
            percent_end=98.0,
            hop_s=hop,
            label="full mix",
            cancel=cancel,
            sensitive=True,
            sensitivity=sensitivity,
        )

    _check_cancel(cancel)
    meta["crepe_sensitivity"] = float(sensitivity)
    meta["decoder_version"] = _DECODER_VERSION
    dur = float(meta.get("duration") or (len(full_audio) / float(sr)))
    sidecar = _write_pitch_sidecar(
        full_path=full_path,
        acapella_path=acapella_path,
        title=str(meta.get("title") or full_path.stem),
        url=str(meta.get("webpage_url") or source_url),
        meta=meta,
        sr=sr,
        duration=dur,
        sensitivity=sensitivity,
        full_t=full_t,
        full_midi=full_midi,
        aca_t=aca_t,
        aca_midi=aca_midi,
        full_raw=full_raw,
        aca_raw=aca_raw,
    )

    result = OfflineJobResult(
        title=str(meta.get("title") or full_path.stem),
        source_url=str(meta.get("webpage_url") or source_url),
        full_mix_path=full_path,
        acapella_path=acapella_path,
        sample_rate=sr,
        full_t=full_t,
        full_midi=full_midi,
        acapella_t=aca_t,
        acapella_midi=aca_midi,
        meta=meta,
        audio_full=full_audio,
        audio_acapella=aca_audio,
        full_raw=full_raw,
        acapella_raw=aca_raw,
    )
    try:
        register_job_result(
            result,
            video_id=str(meta.get("id") or ""),
            pitch_path=sidecar,
        )
    except Exception:
        pass

    _emit(
        progress,
        stage="done",
        percent=100.0,
        message="Done — vocals and pitch ready.",
        eta_s=0.0,
        cancel=cancel,
    )
    return result


def validate_remote_url(url: str) -> str:
    """Validate that a Song Studio remote media URL is http(s) and not a CLI flag or file:// URI."""
    cleaned = str(url or "").strip()
    if not cleaned:
        raise ValueError("Please enter a YouTube or HTTP/HTTPS audio URL.")
    if cleaned.startswith("-"):
        raise ValueError("Invalid media URL: leading hyphen is not allowed.")
    parsed = urlparse(cleaned)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        raise ValueError("Only http:// and https:// URLs are supported for remote downloads.")
    return cleaned


def run_offline_job(
    url: str,
    *,
    progress: Optional[ProgressCb] = None,
    skip_separate: bool = False,
    start_s: float | None = None,
    end_s: float | None = None,
    cancel: CancelFlag = None,
    force_redownload: bool = False,
    sensitivity: float = 0.55,
) -> OfflineJobResult:
    """
    Full online pipeline: download (with instant pre-network cache hit) → Demucs → CREPE.
    """
    from .library import find_history_entry, load_entry_as_result

    url = validate_remote_url(url)
    ensure_data_dir()
    _check_cancel(cancel)
    sensitivity = float(np.clip(sensitivity, 0.0, 1.0))

    prefetched_info: dict | None = None

    def _try_history_hit(vid: str) -> OfflineJobResult | None:
        if not vid:
            return None
        hist = find_history_entry(vid, start_s, end_s)
        if (
            hist is not None
            and hist.acapella
            and Path(hist.acapella).is_file()
            and hist.pitch_json
            and Path(hist.pitch_json).is_file()
        ):
            try:
                prev = json.loads(Path(hist.pitch_json).read_text(encoding="utf-8"))
                prev_s = float(prev.get("crepe_sensitivity", -1))
                prev_ver = int(prev.get("decoder_version") or 0)
            except Exception:
                prev_s = -1.0
                prev_ver = 0
            if prev_ver >= _DECODER_VERSION and abs(prev_s - sensitivity) < 0.02:
                _emit(
                    progress,
                    stage="done",
                    percent=100.0,
                    message=f"Loaded from history — {hist.title}",
                    eta_s=0.0,
                    cancel=cancel,
                )
                return load_entry_as_result(hist)
            loaded = load_entry_as_result(hist)
            return retrack_existing_job(
                loaded,
                progress=progress,
                cancel=cancel,
                sensitivity=sensitivity,
            )
        return None

    if not force_redownload:
        try:
            # 1. Instant local YouTube ID regex hit (zero network)
            fast_vid = _extract_youtube_id(url)
            if fast_vid:
                hit = _try_history_hit(fast_vid)
                if hit is not None:
                    return hit
            else:
                # 2. Remote metadata probe only for non-YouTube URLs so YouTube skips a redundant JS roundtrip
                import yt_dlp

                probe_opts = _build_ydl_base_opts(fallback_clients=False)
                probe_opts["skip_download"] = True
                with yt_dlp.YoutubeDL(probe_opts) as ydl:
                    info0 = ydl.extract_info(url, download=False)
                    if info0 and "entries" in info0 and info0["entries"]:
                        info0 = info0["entries"][0]
                    prefetched_info = info0
                    vid0 = str((info0 or {}).get("id") or "")
                if vid0:
                    hit = _try_history_hit(vid0)
                    if hit is not None:
                        return hit
        except JobCancelled:
            raise
        except Exception:
            pass

    full_path, meta = download_audio(
        url,
        progress=progress,
        start_s=start_s,
        end_s=end_s,
        cancel=cancel,
        prefetched_info=prefetched_info,
    )

    _check_cancel(cancel)
    is_clip = bool(meta.get("is_clip")) or (start_s is not None or end_s is not None)
    return _finish_separate_and_track(
        full_path=full_path,
        meta=meta,
        source_url=url,
        progress=progress,
        skip_separate=skip_separate,
        force_reprocess=force_redownload,
        cancel=cancel,
        sensitivity=sensitivity,
        is_clip=is_clip,
    )


def run_local_file_job(
    file_path: str | Path,
    *,
    progress: Optional[ProgressCb] = None,
    skip_separate: bool = False,
    start_s: float | None = None,
    end_s: float | None = None,
    cancel: CancelFlag = None,
    sensitivity: float = 0.55,
) -> OfflineJobResult:
    """
    Process a local audio file (.mp3, .wav, .m4a, .flac, .ogg) through
    optional clip cut → Demucs acapella → CREPE pitch tracking and save to Library.
    """
    src = Path(file_path).expanduser().resolve()
    if not src.is_file():
        raise FileNotFoundError(f"Audio file not found: {src}")
    if start_s is not None and end_s is not None and end_s <= start_s:
        raise ValueError("End time must be after start time.")

    out_dir = ensure_data_dir()
    _check_cancel(cancel)
    sensitivity = float(np.clip(sensitivity, 0.0, 1.0))

    stat = src.stat()
    fid = "local_" + hashlib.sha1(
        f"{src}:{stat.st_size}:{stat.st_mtime_ns}".encode("utf-8")
    ).hexdigest()[:10]
    title = src.stem
    safe = _safe_slug(title)

    _emit(
        progress,
        stage="download",
        percent=15.0,
        message=f"Importing local file {src.name}…",
        eta_s=None,
        cancel=cancel,
    )

    s0 = float(start_s) if start_s is not None else None
    s1 = float(end_s) if end_s is not None else None
    is_clip = s0 is not None or s1 is not None

    if is_clip:
        if s0 is None:
            s0 = 0.0
        if s1 is None:
            try:
                s1, _ = probe_audio_info(src, cancel=cancel)
            except JobCancelled:
                raise
            except Exception:
                audio_tmp, sr_tmp = load_audio_mono(src, cancel=cancel)
                s1 = len(audio_tmp) / float(sr_tmp)
        if s1 <= s0:
            raise ValueError("End time must be after start time.")
        full_path = _cut_clip_to_path(
            src_path=src,
            out_dir=out_dir,
            safe=safe,
            mid=fid,
            s0=s0,
            s1=s1,
            progress=progress,
            cancel=cancel,
            keep_source=True,
        )
    else:
        ext = src.suffix.lower() or ".wav"
        dest = out_dir / f"{safe}_{fid}_full{ext}"
        if ext in (".mp3", ".wav", ".m4a", ".flac", ".ogg"):
            if src != dest.resolve():
                shutil.copy2(src, dest)
            full_path = dest
        else:
            audio_tmp, sr_tmp = load_audio_mono(src, cancel=cancel)
            dest = out_dir / f"{safe}_{fid}_full.wav"
            save_wav(dest, audio_tmp, sr_tmp)
            full_path = dest

    try:
        dur, sr = probe_audio_info(full_path, cancel=cancel)
    except JobCancelled:
        raise
    except Exception:
        audio_tmp, sr = load_audio_mono(full_path, cancel=cancel)
        dur = len(audio_tmp) / float(sr)

    title_out = (
        f"{title} [{format_timestamp(s0 or 0)}–{format_timestamp(s1 or dur)}]"
        if is_clip
        else title
    )
    meta = {
        "title": title_out,
        "id": fid,
        "extractor": "local_file",
        "webpage_url": src.as_uri(),
        "duration": dur,
        "sample_rate": sr,
        "clip_start": s0,
        "clip_end": s1,
        "is_clip": is_clip,
    }
    _emit(
        progress,
        stage="download",
        percent=42.0,
        message=f"Prepared {full_path.name} ({dur:.1f}s)…",
        eta_s=None,
        cancel=cancel,
    )

    return _finish_separate_and_track(
        full_path=full_path,
        meta=meta,
        source_url=str(src),
        progress=progress,
        skip_separate=skip_separate,
        force_reprocess=False,
        cancel=cancel,
        sensitivity=sensitivity,
        is_clip=is_clip,
    )
