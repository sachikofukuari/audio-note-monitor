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
    except Exception:
        pass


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


def probe_audio_info(path: Path) -> tuple[float, int]:
    """
    Fast audio metadata lookup returning (duration_seconds, sample_rate)
    without decoding samples into memory.
    """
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
        r = subprocess.run(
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
            capture_output=True,
            text=True,
            **subprocess_window_kwargs(),
        )
        if r.returncode == 0 and r.stdout:
            try:
                data = json.loads(r.stdout)
                dur = float((data.get("format") or {}).get("duration") or 0.0)
                streams = data.get("streams") or []
                sr = int(streams[0].get("sample_rate") or 44100) if streams else 44100
                if sr > 0 and dur > 0:
                    return dur, sr
            except Exception:
                pass

    raise RuntimeError(f"Could not probe audio metadata for {path.name}")


def _ffmpeg_decode(path: Path, *, channels: int = 1, sample_rate: int = 44100) -> tuple[np.ndarray, int]:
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
        r = subprocess.run(cmd, capture_output=True, text=True, **subprocess_window_kwargs())
        if r.returncode != 0 or not tmp.is_file() or tmp.stat().st_size < 100:
            err = (r.stderr or r.stdout or "").strip()
            raise RuntimeError(
                f"ffmpeg could not decode {path.name} "
                f"(code {r.returncode}, size {path.stat().st_size} bytes). "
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


def load_audio_mono(path: Path) -> tuple[np.ndarray, int]:
    """Load any common audio file → mono float32, native sample rate."""
    path = Path(path)
    try:
        import soundfile as sf

        data, sr = sf.read(str(path), always_2d=True, dtype="float32")
        mono = data.mean(axis=1).astype(np.float32)
        return mono, int(sr)
    except Exception:
        pass
    try:
        data, sr = _ffmpeg_decode(path, channels=1, sample_rate=44100)
        return data.mean(axis=1).astype(np.float32), int(sr)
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


def load_audio_stereo(path: Path) -> tuple[np.ndarray, int]:
    """Load audio as shape (2, N) float32 for true stereo Demucs vocal separation."""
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
        data, sr = _ffmpeg_decode(path, channels=2, sample_rate=44100)
        if data.shape[1] >= 2:
            stereo = np.ascontiguousarray(data[:, :2].T, dtype=np.float32)
        else:
            mono = data[:, 0]
            stereo = np.stack([mono, mono], axis=0).astype(np.float32)
        return stereo, int(sr)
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
) -> None:
    """Cut [start_s, end_s) cleanly with ffmpeg (-ss after -i for accuracy)."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("ffmpeg is required to cut audio clips.")
    if end_s <= start_s:
        raise ValueError("End time must be after start time.")
    dur = max(0.05, float(end_s) - float(start_s))
    dst.parent.mkdir(parents=True, exist_ok=True)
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
        "-c:a",
        "libmp3lame",
        "-b:a",
        "192k",
        str(dst),
    ]
    r = subprocess.run(cmd, capture_output=True, text=True, **subprocess_window_kwargs())
    if r.returncode != 0 or not dst.is_file():
        err = (r.stderr or r.stdout or "unknown error").strip()
        raise RuntimeError(f"ffmpeg cut failed (code {r.returncode}): {err[-500:]}")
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
    cut_path = out_dir / f"{safe}_{mid}_{int(s0)}-{int(s1)}_clip.mp3"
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
        _ffmpeg_cut(src_path, cut_path, s0, s1)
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
        audio, sr = load_audio_mono(src_path)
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
        except Exception:
            info = None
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

        has_ffmpeg = shutil.which("ffmpeg") is not None
        outtmpl = str(out_dir / "%(id)s.%(ext)s")

        def _do_download(fallback_clients: bool) -> tuple[Path, dict]:
            ydl_opts = _build_ydl_base_opts(fallback_clients=fallback_clients)
            ydl_opts.update(
                {
                    "format": "bestaudio/best",
                    "outtmpl": outtmpl,
                    "progress_hooks": [hook],
                    "noprogress": True,
                }
            )
            if has_ffmpeg:
                ydl_opts["postprocessors"] = [
                    {
                        "key": "FFmpegExtractAudio",
                        "preferredcodec": "mp3",
                        "preferredquality": "192",
                    }
                ]
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                inf = ydl.extract_info(url, download=True)
                if inf is None:
                    raise RuntimeError("Could not extract media info from this URL.")
                if "entries" in inf and inf["entries"]:
                    inf = inf["entries"][0]
                dl_path = Path(ydl.prepare_filename(inf))
                if has_ffmpeg:
                    mp3 = dl_path.with_suffix(".mp3")
                    if mp3.is_file():
                        dl_path = mp3
                    elif not dl_path.is_file():
                        cand = out_dir / f"{inf.get('id', 'media')}.mp3"
                        if cand.is_file():
                            dl_path = cand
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
                dur_full, _sr_full = probe_audio_info(path)
                s1 = dur_full
            except Exception:
                try:
                    audio_tmp, sr_tmp = load_audio_mono(path)
                    s1 = len(audio_tmp) / float(sr_tmp)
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
        audio_dur, sr = probe_audio_info(path)
    except Exception:
        audio_tmp, sr = load_audio_mono(path)
        audio_dur = len(audio_tmp) / float(sr)

    if is_clip and s0 is not None and s1 is not None:
        expected = float(s1 - s0)
        if audio_dur > expected * 1.5 + 2.0 and audio_dur > expected + 5.0:
            raise RuntimeError(
                f"Clip cut failed: audio is {audio_dur:.1f}s but clip should be "
                f"~{expected:.1f}s. Demucs will not run on the full track."
            )

    if path.suffix.lower() == ".mp3":
        if is_clip:
            final = path if "_clip" in path.name else out_dir / f"{safe}_{mid}_{int(s0 or 0)}-{int(s1 or audio_dur)}_clip.mp3"
        else:
            final = path if ("_full.mp3" in path.name or path.name.endswith("_full.mp3")) else out_dir / f"{safe}_{mid}_full.mp3"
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
            audio_tmp, sr = load_audio_mono(path)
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


def _pick_demucs_device(*, allow_mps: bool = False) -> str:
    """
    Prefer CUDA → CPU for Demucs (CPU multi-thread avoids known MPS complex STFT bugs
    and benchmarks ~1.5x faster on Apple Silicon for htdemucs).
    """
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


def _get_cached_separator(model: str, device: str, segment: float):
    from demucs.api import Separator

    key = (model, device, round(float(segment), 2))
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
                split=True,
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
        _DEMUCS_SEP_CACHE[(chosen, device, round(float(segment), 2))] = sep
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
    """
    Fast offline vocal stem via Demucs on true stereo audio.
    Uses cached CPU multi-threaded Separator (1.5x faster & immune to MPS STFT bugs).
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
    stereo, orig_sr = load_audio_stereo(mix_path)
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

    device = _pick_demucs_device(allow_mps=False)
    segment = 7.8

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

    t_load = time.perf_counter()
    try:
        sep, model = _get_cached_separator(model, device, segment)
        _emit(
            progress,
            stage="separate",
            percent=48.0,
            message=f"Model ready ({time.perf_counter() - t_load:.1f}s) on {device}. Separating vocals…",
            eta_s=max(2.0, dur * 0.45),
            cancel=cancel,
        )

        t0 = time.perf_counter()
        if dur <= segment * 1.15:
            _check_cancel(cancel)
            wav = torch.from_numpy(np.ascontiguousarray(stereo[:2], dtype=np.float32))
            _emit(
                progress,
                stage="separate",
                percent=55.0,
                message=f"Demucs single-pass on {device} ({dur:.1f}s)…",
                eta_s=max(1.5, dur * 0.4),
                cancel=cancel,
            )
            with torch.inference_mode():
                _origin, stems = sep.separate_tensor(wav, sr=sr)
            v_out = _extract_vocals_stem(stems)[:n_work]
            if len(v_out) < n_work:
                v_out = np.pad(v_out, (0, n_work - len(v_out)))
        else:
            chunk_s = float(segment)
            hop_s = chunk_s * 0.92
            chunk_n = int(chunk_s * sr)
            hop_n = max(1, int(hop_s * sr))
            if n_work <= chunk_n:
                starts = [0]
            else:
                starts = list(range(0, n_work - chunk_n + 1, hop_n))
                if starts[-1] + chunk_n < n_work:
                    starts.append(n_work - chunk_n)

            out_acc = np.zeros(n_work, dtype=np.float64)
            weight = np.zeros(n_work, dtype=np.float64)
            win = np.hanning(chunk_n).astype(np.float64)
            if len(win) != chunk_n:
                win = np.ones(chunk_n, dtype=np.float64)

            n_chunks = len(starts)
            for i, start in enumerate(starts):
                _check_cancel(cancel)
                end = min(n_work, start + chunk_n)
                piece = stereo[:2, start:end]
                if piece.shape[1] < chunk_n:
                    piece = np.pad(piece, ((0, 0), (0, chunk_n - piece.shape[1])))
                wav = torch.from_numpy(np.ascontiguousarray(piece, dtype=np.float32))

                elapsed = time.perf_counter() - t0
                rate = max((i + 1) / max(elapsed, 0.05), 0.05)
                remain = (n_chunks - i - 1) / rate
                note = " · capped" if truncated and i == 0 else ""
                _emit(
                    progress,
                    stage="separate",
                    percent=48.0 + 22.0 * (i / max(1, n_chunks)),
                    message=f"Demucs vocal strip: chunk {i + 1}/{n_chunks} ({100.0 * i / max(1, n_chunks):.0f}%){note}",
                    eta_s=remain if i > 0 else max(4.0, n_chunks * 1.2),
                    cancel=cancel,
                )

                with torch.inference_mode():
                    _origin, stems = sep.separate_tensor(wav, sr=sr)

                v = _extract_vocals_stem(stems)[:chunk_n].astype(np.float64)
                n_put = min(chunk_n, n_work - start)
                w = win[:n_put]
                out_acc[start : start + n_put] += v[:n_put] * w
                weight[start : start + n_put] += w

            weight = np.maximum(weight, 1e-8)
            v_out = (out_acc / weight).astype(np.float32)
    finally:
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
    """Run fast batched CREPE (Viterbi) over an entire mono buffer."""
    from .crepe import pick_device, get_crepe_tracker
    from .notes import frequency_to_midi

    x = np.asarray(mono, dtype=np.float32).reshape(-1)
    sr = int(sample_rate)
    if len(x) < 512:
        return np.zeros(0, dtype=np.float64), np.zeros(0, dtype=np.float64)

    if sensitivity is None:
        sensitivity = 0.55 if sensitive else 0.25
    params = crepe_sensitivity_params(sensitivity)

    _check_cancel(cancel)
    span = max(1e-6, percent_end - percent_start)
    t0 = time.perf_counter()

    try:
        import torch
        import torchcrepe

        device = pick_device()
        model = "full"
        fmin, fmax = 50.0, 1800.0
        conf_thr = float(params["conf_thr"])
        target_sr = 16000
        hop_s = float(hop_s)
        if sensitive and hop_s > 0.025:
            hop_s = 0.02
        hop_16k = max(160, int(round(hop_s * target_sr)))
        on_gpu = device in ("mps", "cuda")
        batch_size = 2048 if on_gpu else 256
        seg_s = 30.0 if on_gpu else 15.0
        decoder = torchcrepe.decode.viterbi

        _emit(
            progress,
            stage=stage,
            percent=percent_start,
            message=(
                f"CREPE ({label}) batch on {device} · {sr} Hz · "
                f"hop {hop_s * 1000:.0f} ms · sens {100 * sensitivity:.0f}%…"
            ),
            eta_s=None,
            cancel=cancel,
        )

        # Fast C resampling via soxr
        x16_raw = resample_mono(x, sr, target_sr)
        if len(x16_raw):
            x16_raw = x16_raw - float(np.mean(x16_raw))
        peak_raw = float(np.max(np.abs(x16_raw))) if len(x16_raw) else 0.0

        x16 = x16_raw.astype(np.float32, copy=True)
        if peak_raw > 1e-8:
            x16 = np.clip(x16 * (0.85 / peak_raw), -1.0, 1.0).astype(np.float32)

        # Prefix squared sum for O(1) RMS lookup per frame
        cs2 = np.empty(len(x16_raw) + 1, dtype=np.float64)
        cs2[0] = 0.0
        np.cumsum(np.square(x16_raw, dtype=np.float64), out=cs2[1:])

        seg_n = int(seg_s * target_sr)
        n_total = len(x16)
        segments: list[tuple[int, int, int]] = []
        if n_total <= seg_n:
            segments = [(0, n_total, 0)]
        else:
            ov = hop_16k * 8
            for s0 in range(0, n_total, seg_n):
                s1 = min(n_total, s0 + seg_n)
                a = max(0, s0 - (ov if s0 > 0 else 0))
                segments.append((a, s1, s0))

        t_chunks: list[np.ndarray] = []
        hz_chunks: list[np.ndarray] = []
        c_chunks: list[np.ndarray] = []
        rms_chunks: list[np.ndarray] = []

        try:
            for si, (a, b, logical_start) in enumerate(segments):
                _check_cancel(cancel)
                piece = x16[a:b]
                if len(piece) < 256:
                    continue
                pseg = float(np.max(np.abs(piece))) if len(piece) else 0.0
                if sensitive and 1e-4 < pseg < 0.25:
                    piece = np.clip(piece * (0.5 / pseg), -1.0, 1.0).astype(np.float32)

                audio_t = torch.from_numpy(np.ascontiguousarray(piece)).to(device)[None]
                with torch.inference_mode():
                    pitch, periodicity = torchcrepe.predict(
                        audio_t,
                        target_sr,
                        hop_length=hop_16k,
                        fmin=fmin,
                        fmax=fmax,
                        model=model,
                        batch_size=batch_size,
                        device=device,
                        return_periodicity=True,
                        decoder=decoder,
                        pad=True,
                    )
                p = pitch[0].detach().float().cpu().numpy().astype(np.float64)
                c = periodicity[0].detach().float().cpu().numpy().astype(np.float64)

                frame_pos = a + np.arange(len(p), dtype=np.int64) * hop_16k
                keep = frame_pos >= logical_start
                if np.any(keep):
                    kept_pos = frame_pos[keep]
                    i0 = np.clip(kept_pos, 0, len(x16_raw))
                    i1 = np.clip(kept_pos + hop_16k, 0, len(x16_raw))
                    valid_len = i1 > i0
                    rms_seg = np.zeros(len(kept_pos), dtype=np.float64)
                    if np.any(valid_len):
                        counts = (i1[valid_len] - i0[valid_len]).astype(np.float64)
                        sums = cs2[i1[valid_len]] - cs2[i0[valid_len]]
                        rms_seg[valid_len] = np.sqrt(np.maximum(0.0, sums / counts))

                    t_chunks.append((kept_pos.astype(np.float64) + 0.5 * hop_16k) / float(target_sr))
                    hz_chunks.append(p[keep])
                    c_chunks.append(c[keep])
                    rms_chunks.append(rms_seg)

                frac = (si + 1) / max(1, len(segments))
                elapsed = time.perf_counter() - t0
                remain = (elapsed / max(frac, 1e-3)) * (1.0 - frac)
                _emit(
                    progress,
                    stage=stage,
                    percent=percent_start + span * frac,
                    message=f"CREPE {label} on {device}: {100.0 * frac:.0f}% (seg {si + 1}/{len(segments)})",
                    eta_s=remain if si > 0 else None,
                    cancel=cancel,
                )
        finally:
            if device == "mps":
                try:
                    torch.mps.empty_cache()
                except Exception:
                    pass

        if not t_chunks:
            raise RuntimeError("CREPE batch produced no frames")

        times = np.concatenate(t_chunks)
        hz_arr = np.concatenate(hz_chunks)
        confs = np.concatenate(c_chunks)
        rms_arr = np.concatenate(rms_chunks)

        thr = conf_thr
        if len(rms_arr) > 20 and float(np.max(rms_arr)) > 1e-8:
            loud = float(np.percentile(rms_arr, 90))
            mul = float(params["energy_mul"])
            if "acapella" in (label or "").lower() or "vocal" in (label or "").lower():
                mul = float(params["energy_mul_aca"])
            energy_thr = max(1e-4, loud * mul)
        else:
            energy_thr = 1e-4

        midis = np.full(len(times), np.nan, dtype=np.float64)
        smooth_log: float | None = None
        smooth_a = float(params["smooth_a"])
        voiced_mask = (
            (confs >= thr)
            & (rms_arr >= energy_thr)
            & (hz_arr > fmin * 0.9)
            & (hz_arr < fmax * 1.05)
            & np.isfinite(hz_arr)
            & (hz_arr > 1.0)
        )
        for i in range(len(times)):
            if voiced_mask[i]:
                log_raw = float(np.log2(max(float(hz_arr[i]), 1e-6)))
                if smooth_log is None:
                    smooth_log = log_raw
                else:
                    smooth_log = smooth_a * log_raw + (1.0 - smooth_a) * smooth_log
                midis[i] = float(frequency_to_midi(float(2.0 ** smooth_log)))
            else:
                smooth_log = None

        midis = _fill_short_midi_gaps(midis, max_gap=int(params["gap_fill"]))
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
        return times, midis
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
    tr.conf_threshold = float(params["conf_thr"])
    tr.smooth = float(params["smooth_a"])

    hop = max(1, int(round(hop_s * sr)))
    win = max(hop, int(round(0.08 * sr)))
    starts = list(range(0, max(1, len(x) - win + 1), hop)) or [0]

    peak = float(np.max(np.abs(x))) if len(x) else 0.0
    if peak > 1e-8:
        x = np.clip(x * (0.9 / peak), -1.0, 1.0).astype(np.float32)

    times = np.zeros(len(starts), dtype=np.float64)
    midis = np.full(len(starts), np.nan, dtype=np.float64)
    t0 = time.perf_counter()
    conf_min = float(params["conf_thr"])

    for i, start in enumerate(starts):
        if i % 10 == 0:
            _check_cancel(cancel)
        chunk = x[start : start + win]
        if len(chunk) < win:
            chunk = np.pad(chunk, (0, win - len(chunk)))
        times[i] = (start + 0.5 * win) / float(sr)
        try:
            hz, conf = tr.estimate(chunk, sr)
        except Exception:
            hz, conf = None, 0.0
        if hz is not None and conf >= conf_min:
            midis[i] = frequency_to_midi(float(hz))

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

    midis = _fill_short_midi_gaps(midis, max_gap=int(params["gap_fill"]))
    return times, midis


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
            "clip_start": meta.get("clip_start"),
            "clip_end": meta.get("clip_end"),
            "duration": float(meta.get("duration") or duration),
            "full_t": full_t.tolist(),
            "full_midi": [None if not np.isfinite(m) else float(m) for m in full_midi],
            "acapella_t": None if aca_t is None else aca_t.tolist(),
            "acapella_midi": None
            if aca_midi is None
            else [None if not np.isfinite(m) else float(m) for m in aca_midi],
        }
        sidecar.parent.mkdir(parents=True, exist_ok=True)
        tmp = sidecar.with_name(f"{sidecar.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(payload), encoding="utf-8")
        os.replace(tmp, sidecar)
        return sidecar if sidecar.is_file() else None
    except Exception:
        return None


def retrack_existing_job(
    result: OfflineJobResult,
    *,
    progress: Optional[ProgressCb] = None,
    cancel: CancelFlag = None,
    sensitivity: float = 0.55,
) -> OfflineJobResult:
    """Re-run CREPE only on an existing full-mix (+ acapella if present)."""
    _check_cancel(cancel)
    full_path = Path(result.full_mix_path)
    if not full_path.is_file():
        raise FileNotFoundError(f"Full mix missing: {full_path}")

    _emit(
        progress,
        stage="track",
        percent=5.0,
        message=f"Re-tracking with CREPE sensitivity {100 * sensitivity:.0f}%…",
        eta_s=None,
        cancel=cancel,
    )
    full_audio, sr = load_audio_mono(full_path)
    acapella_path = result.acapella_path
    aca_audio = None
    if acapella_path is not None and Path(acapella_path).is_file():
        aca_audio, sr_a = load_audio_mono(acapella_path)
        if int(sr_a) != int(sr):
            aca_audio = resample_mono(aca_audio, int(sr_a), int(sr))

    hop = 0.02
    aca_t = aca_midi = None
    if aca_audio is not None and len(aca_audio) >= 512:
        _check_cancel(cancel)
        aca_t, aca_midi = crepe_track_audio(
            aca_audio,
            sr,
            progress=progress,
            stage="track_acapella",
            percent_start=10.0,
            percent_end=55.0,
            hop_s=hop,
            label="acapella",
            cancel=cancel,
            sensitive=True,
            sensitivity=sensitivity,
        )

    _check_cancel(cancel)
    full_t, full_midi = crepe_track_audio(
        full_audio,
        sr,
        progress=progress,
        stage="track_full",
        percent_start=55.0 if aca_audio is not None else 10.0,
        percent_end=95.0,
        hop_s=hop,
        label="full mix",
        cancel=cancel,
        sensitive=True,
        sensitivity=sensitivity,
    )

    meta = dict(result.meta or {})
    meta["crepe_sensitivity"] = float(sensitivity)
    meta["retracked"] = True
    dur = float(meta.get("duration") or (len(full_audio) / float(sr)))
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

    full_audio, sr = load_audio_mono(full_path)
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
                _ = probe_audio_info(existing_aca)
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
        else:
            acapella_path = demucs_separate_vocals(
                full_path,
                progress=progress,
                is_clip=is_clip,
                max_seconds=None,
                cancel=cancel,
            )

        aca_audio, sr_a = load_audio_mono(acapella_path)
        if int(sr_a) != int(sr):
            aca_audio = resample_mono(aca_audio, int(sr_a), int(sr))
            try:
                save_wav(acapella_path, aca_audio, int(sr))
            except Exception:
                pass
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
    aca_t = aca_midi = None
    if aca_audio is not None:
        _check_cancel(cancel)
        aca_t, aca_midi = crepe_track_audio(
            aca_audio,
            sr,
            progress=progress,
            stage="track_acapella",
            percent_start=72.0,
            percent_end=90.0,
            hop_s=hop,
            label="acapella",
            cancel=cancel,
            sensitive=True,
            sensitivity=sensitivity,
        )

    full_t, full_midi = crepe_track_audio(
        full_audio,
        sr,
        progress=progress,
        stage="track_full",
        percent_start=90.0 if aca_audio is not None else 72.0,
        percent_end=98.0,
        hop_s=hop,
        label="full mix",
        cancel=cancel,
        sensitive=True,
        sensitivity=sensitivity,
    )

    _check_cancel(cancel)
    meta["crepe_sensitivity"] = float(sensitivity)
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
        message="Done — acapella + full mix ready.",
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
            except Exception:
                prev_s = -1.0
            if abs(prev_s - sensitivity) < 0.02:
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

            # 2. Remote metadata probe (reused by download_audio if not cached!)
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
                s1, _ = probe_audio_info(src)
            except Exception:
                audio_tmp, sr_tmp = load_audio_mono(src)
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
            audio_tmp, sr_tmp = load_audio_mono(src)
            dest = out_dir / f"{safe}_{fid}_full.wav"
            save_wav(dest, audio_tmp, sr_tmp)
            full_path = dest

    try:
        dur, sr = probe_audio_info(full_path)
    except Exception:
        audio_tmp, sr = load_audio_mono(full_path)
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
