"""
System health inspection, error classifier, and built-in Known Issues Playbook
for macOS + Apple Silicon audio / ML / downloader packages.
"""

from __future__ import annotations

import importlib.metadata
import importlib.util
import platform
import shutil
import subprocess
import sys
from dataclasses import dataclass

from .crepe import crepe_available
from .paths import APP_SUPPORT, LOG_PATH, subprocess_window_kwargs
from .system_audio import find_helper, system_audio_available
from .vocal import demucs_available


@dataclass
class HealthCheckItem:
    name: str
    category: str
    status: str  # "ok" | "warn" | "error" | "info"
    version: str
    detail: str


@dataclass
class ErrorAdvice:
    title: str
    summary: str
    steps: list[str]
    issue_key: str | None = None


KNOWN_ISSUES_PLAYBOOK: list[dict] = [
    {
        "key": "youtube_403_sabr",
        "title": "YouTube HTTP 403 / Bot Check / SABR / Cookie Errors",
        "category": "Downloads (yt-dlp)",
        "symptoms": "Downloads fail with HTTP Error 403, 'Sign in to confirm you're not a bot', SABR streaming warnings, n-challenge failure, or stall around 50 KB/s.",
        "why": (
            "YouTube rotates player JavaScript signatures (n/sig challenges), enforces Proof-of-Origin (PO) "
            "tokens on web clients, and restricts browser cookie databases on modern macOS via Keychain App-Bound Encryption."
        ),
        "steps": [
            "1. Click 'Check & Update yt-dlp Now' (yt-dlp + yt-dlp-ejs release frequent fixes).",
            "2. Ensure 'deno' is installed so yt-dlp can solve YouTube JavaScript challenges automatically (brew install deno).",
            "3. If a browser is open, Chrome/Safari locks its cookies DB and macOS Keychain blocks CLI access. Export cookies using a browser extension ('Get cookies.txt LOCALLY') and select that file in Library → cookies.txt instead.",
            "4. Paste a valid YouTube PO Token in Library → Download Settings if age-restricted or member streams still return 403.",
            "5. The app automatically retries blocked downloads using fallback player clients (tv, web_embedded, web_safari).",
        ],
    },
    {
        "key": "bluetooth_hfp_9986",
        "title": "Bluetooth Headphones Sound Tinny (Hands-Free) or Error -9986",
        "category": "Audio I/O & Bluetooth",
        "symptoms": "Audio quality suddenly drops to muffled 8–16 kHz mono when Live Tracking starts, or playback fails with PortAudio error -9986.",
        "why": (
            "macOS Bluetooth switches headsets (AirPods, Sony WH/WF, Beats, Bose) from high-quality A2DP stereo output "
            "into low-bandwidth HFP/Hands-Free mode whenever ANY app opens the headset's built-in microphone simultaneously."
        ),
        "steps": [
            "1. Keep Input set to 'System Audio (what your Mac is playing)' or 'MacBook Pro Microphone' — never select your Bluetooth headphones as Input.",
            "2. Leave your Bluetooth headphones selected only as Output so macOS stays in full stereo A2DP.",
            "3. If System Settings recently switched Input to AirPods automatically, select 'MacBook Pro Microphone' in macOS System Settings → Sound → Input.",
            "4. If Error -9986 persists on playback, click Refresh Devices (resets PortAudio after reconnect) or create an Aggregate Device in Audio MIDI Setup.",
        ],
    },
    {
        "key": "system_audio_perm",
        "title": "System Audio Capture Permission or Silent Chart",
        "category": "macOS Permissions",
        "symptoms": "Selecting 'System Audio' times out, throws AudioHardwareCreateProcessTap OSStatus errors, or records flat silence.",
        "why": (
            "Core Audio process taps on macOS 14.2+ require explicit 'System Audio Recording Only' / 'Screen & System Audio Recording' authorization, and microphone inputs require Microphone permission."
        ),
        "steps": [
            "1. Open macOS System Settings → Privacy & Security → Screen & System Audio Recording (look under 'System Audio Recording Only').",
            "2. Enable 'Audio Note Monitor' (and Terminal/Python if launching from shell).",
            "3. Also verify System Settings → Privacy & Security → Microphone has Audio Note Monitor toggled ON.",
            "4. Quit and reopen Audio Note Monitor so macOS applies the updated TCC permission.",
        ],
    },
    {
        "key": "demucs_mps_torchcodec",
        "title": "Demucs / PyTorch / Torchaudio Compatibility on Apple Silicon",
        "category": "AI Models (Demucs & PyTorch)",
        "symptoms": "Demucs fails with complex-tensor / STFT errors on MPS, or torchaudio / torchcodec ImportErrors appear after manual pip upgrades.",
        "why": (
            "Upstream Meta Demucs is unmaintained against newer torchaudio 2.x torchcodec removals, and PyTorch MPS complex STFT kernels in htdemucs are slower or unstable on some macOS releases."
        ),
        "steps": [
            "1. Audio Note Monitor runs Demucs on multi-threaded Apple Silicon CPU + soxr C resampling + soundfile/ffmpeg I/O (1.5x faster than MPS and avoids torchaudio/torchcodec deprecations).",
            "2. Live and offline CREPE continue using Apple MPS GPU hardware acceleration with PYTORCH_ENABLE_MPS_FALLBACK=1 enabled automatically.",
            "3. Avoid running 'pip install -U torch torchaudio demucs' blindly without testing; only yt-dlp and yt-dlp-ejs auto-update on launch.",
        ],
    },
    {
        "key": "crepe_pitch_tuning",
        "title": "CREPE Octave Jumps, Missing Notes, or Room Noise",
        "category": "Pitch Tracking",
        "symptoms": "Detected notes jump an octave too high/low, flicker on breath/background noise, or miss quiet singing notes.",
        "why": (
            "Live room rumble (< 90 Hz) and strong instrumentals confuse fundamental pitch estimation when Full Mix / Sensitivity gates aren't tuned to the source."
        ),
        "steps": [
            "1. Live Tracking: lower Sensitivity to pick up quieter vocals, raise it to reject room noise; increase Bass Reject (90–140 Hz) to cut AC/desk hum.",
            "2. Live Tracking: keep 'Full Mix' OFF for clean mics or solo vocals, and toggle it ON when tracking mixed songs.",
            "3. Separate Audio (Offline): adjust CREPE Sensitivity and click 'Re-Track (Process)' — it re-runs CREPE in seconds using cached audio without re-downloading or re-running Demucs.",
        ],
    },
    {
        "key": "app_launch_logs",
        "title": "App Launch, Apple Silicon Architecture & Crash Diagnostics",
        "category": "Runtime & Logs",
        "symptoms": "App fails to open from Finder/Spotlight or raises Qt/library ABI errors after an OS or Python update.",
        "why": (
            "On Apple Silicon Macs, LaunchServices can occasionally launch universal binaries under Rosetta (x86_64) unless pinned with arch -arm64, which fails to load arm64 Qt/PyTorch wheels."
        ),
        "steps": [
            "1. The bundle uses a compiled native arm64 Mach-O launcher (POSIX_SPAWN_SETEXEC + CPU_TYPE_ARM64), so no Rosetta 2 translation is used (macOS 28+ ready) and your verified Python 3.14 path is cached in ~/Library/Caches/AudioNoteMonitor/.",
            f"2. If Python was upgraded or relocated, delete the cache file and relaunch, or check {LOG_PATH} and ~/Library/Logs/AudioNoteMonitor_crash.log.",
            "3. Rebuild the .app bundle anytime from the repository root with: bash install_app.sh",
        ],
    },
]


def _pkg_version(dist_name: str) -> str:
    try:
        return importlib.metadata.version(dist_name)
    except Exception:
        return ""


def _cli_version(cmd: list[str]) -> str:
    try:
        r = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=1.5,
            **subprocess_window_kwargs(),
        )
        if r.returncode == 0:
            out = (r.stdout or r.stderr or "").strip().splitlines()
            return out[0].strip() if out else "available"
    except Exception:
        pass
    return ""


def collect_system_health(*, probe_heavy: bool = False) -> list[HealthCheckItem]:
    """Inspect runtime tools, packages, audio loopback, GPU acceleration & Liquid Glass."""
    items: list[HealthCheckItem] = []

    arch = platform.machine() or "unknown"
    py_ver = platform.python_version()
    if sys.platform == "darwin":
        arch_ok = arch == "arm64"
        arch_detail = (
            "Native Apple Silicon arm64 slice active"
            if arch_ok
            else "Running under non-arm64 architecture; arm64 recommended"
        )
    elif sys.platform == "win32":
        arch_ok = arch.lower() in ("amd64", "x86_64", "arm64")
        arch_detail = f"Native Windows 64-bit runtime active ({arch})"
    else:
        arch_ok = True
        arch_detail = f"Python runtime active ({arch})"

    items.append(
        HealthCheckItem(
            name="Python & Architecture",
            category="Runtime",
            status="ok" if arch_ok else "warn",
            version=f"Python {py_ver} ({arch})",
            detail=arch_detail,
        )
    )

    yt_v = _pkg_version("yt-dlp")
    items.append(
        HealthCheckItem(
            name="yt-dlp",
            category="Downloader",
            status="ok" if yt_v else "error",
            version=yt_v or "missing",
            detail="YouTube & media downloader engine"
            if yt_v
            else "Install via pip install -U 'yt-dlp[default]'",
        )
    )

    ejs_v = _pkg_version("yt-dlp-ejs")
    items.append(
        HealthCheckItem(
            name="yt-dlp-ejs",
            category="Downloader",
            status="ok" if ejs_v else "warn",
            version=ejs_v or "missing",
            detail="YouTube JavaScript challenge solver scripts"
            if ejs_v
            else "Recommended: pip install -U yt-dlp-ejs",
        )
    )

    deno_path = shutil.which("deno")
    deno_v = _cli_version([deno_path, "--version"]) if deno_path else ""
    items.append(
        HealthCheckItem(
            name="Deno JS Runtime",
            category="Downloader",
            status="ok" if deno_path else "warn",
            version=deno_v.replace("deno ", "") if deno_v else "not found",
            detail=f"Found at {deno_path}"
            if deno_path
            else "Missing deno — YouTube downloads may throttle or fail n-challenges",
        )
    )

    ff_path = shutil.which("ffmpeg")
    fp_path = shutil.which("ffprobe")
    ff_v = _cli_version([ff_path, "-version"]) if ff_path else ""
    if ff_v:
        ff_v = ff_v.split(" Copyright")[0].replace("ffmpeg version ", "")
    items.append(
        HealthCheckItem(
            name="ffmpeg & ffprobe",
            category="Media Tools",
            status="ok" if (ff_path and fp_path) else "error",
            version=ff_v or "missing",
            detail="Clip cutting & MP3 conversion ready"
            if (ff_path and fp_path)
            else "Required for MP3 decode and clip trimming (brew install ffmpeg)",
        )
    )

    if sys.platform == "win32":
        sys_audio_ok = system_audio_available()
        pa_wpatch = _pkg_version("PyAudioWPatch") or _pkg_version("pyaudiowpatch")
        items.append(
            HealthCheckItem(
                name="System Audio Loopback",
                category="Audio I/O",
                status="ok" if sys_audio_ok else "warn",
                version=f"WASAPI ({pa_wpatch})" if pa_wpatch else ("WASAPI" if sys_audio_ok else "unavailable"),
                detail="Native Windows WASAPI desktop audio loopback ready"
                if sys_audio_ok
                else "Install PyAudioWPatch (pip install pyaudiowpatch) for zero-cable System Audio",
            )
        )
    else:
        helper = find_helper()
        items.append(
            HealthCheckItem(
                name="System Audio Helper",
                category="Audio I/O",
                status="ok" if helper else "warn",
                version="arm64 binary" if helper else "not built",
                detail=str(helper)
                if helper
                else "Core Audio tap unavailable; build native/system-audio-capture",
            )
        )

    qt_v = _pkg_version("PyQt6")
    pg_v = _pkg_version("pyqtgraph")
    items.append(
        HealthCheckItem(
            name="PyQt6 & PyQtGraph",
            category="UI Engine",
            status="ok" if (qt_v and pg_v) else "error",
            version=f"Qt {qt_v} / PG {pg_v}" if (qt_v and pg_v) else "missing",
            detail="GPU-friendly chart & desktop interface"
            if (qt_v and pg_v)
            else "Install PyQt6 and pyqtgraph",
        )
    )

    sd_v = _pkg_version("sounddevice")
    sf_v = _pkg_version("soundfile")
    items.append(
        HealthCheckItem(
            name="sounddevice & soundfile",
            category="Audio I/O",
            status="ok" if (sd_v and sf_v) else "error",
            version=f"sd {sd_v} / sf {sf_v}" if (sd_v and sf_v) else "missing",
            detail="CoreAudio PortAudio capture & fast audio I/O",
        )
    )

    soxr_v = _pkg_version("soxr")
    items.append(
        HealthCheckItem(
            name="soxr Resampler",
            category="Performance",
            status="ok" if soxr_v else "warn",
            version=soxr_v or "missing",
            detail="High-speed C audio resampling (~500x faster)"
            if soxr_v
            else "Using slower fallback resampler; install soxr",
        )
    )

    torch_v = _pkg_version("torch")
    ta_v = _pkg_version("torchaudio")
    accel_detail = (
        "CUDA / CPU status pending warm-up"
        if sys.platform == "win32"
        else "Apple MPS status pending warm-up"
    )
    torch_loaded = "torch" in sys.modules
    if torch_loaded or probe_heavy:
        try:
            import torch

            if torch.cuda.is_available():
                gpu_name = torch.cuda.get_device_name(0)
                accel_detail = f"NVIDIA CUDA GPU acceleration active ({gpu_name})"
            elif hasattr(torch.backends, "mps") and torch.backends.mps.is_available():
                accel_detail = "Apple MPS GPU acceleration active"
            else:
                accel_detail = "Running on multi-core CPU"
        except Exception as e:
            accel_detail = f"PyTorch probe error: {e}"
    items.append(
        HealthCheckItem(
            name="PyTorch & torchaudio",
            category="AI Engine",
            status="ok" if torch_v else "warn",
            version=f"torch {torch_v} / ta {ta_v}" if torch_v else "missing",
            detail=accel_detail,
        )
    )

    crepe_v = _pkg_version("torchcrepe")
    items.append(
        HealthCheckItem(
            name="CREPE (torchcrepe)",
            category="AI Engine",
            status="ok" if crepe_available() else "warn",
            version=crepe_v or "missing",
            detail="Neural vocal pitch tracker ready"
            if crepe_available()
            else "Using YIN/HPS DSP fallback",
        )
    )

    demucs_v = _pkg_version("demucs")
    items.append(
        HealthCheckItem(
            name="Demucs Stem Separator",
            category="AI Engine",
            status="ok" if demucs_available() else "warn",
            version=demucs_v or "missing",
            detail="Vocal isolation (htdemucs on multi-thread CPU)"
            if demucs_available()
            else "Acapella isolation unavailable without demucs",
        )
    )

    glass_mode = "Software Liquid Glass"
    glass_status = "info"
    os_ver_label = sys.platform
    if sys.platform == "darwin":
        os_ver_label = platform.mac_ver()[0] or "macOS"
        try:
            import ctypes

            libobjc = ctypes.CDLL("/usr/lib/libobjc.A.dylib")
            ctypes.CDLL("/System/Library/Frameworks/AppKit.framework/AppKit")
            libobjc.objc_getClass.restype = ctypes.c_void_p
            libobjc.objc_getClass.argtypes = [ctypes.c_char_p]
            has_glass = bool(libobjc.objc_getClass(b"NSGlassEffectView"))
            has_vev = bool(libobjc.objc_getClass(b"NSVisualEffectView"))
            if has_glass:
                glass_mode = "NSGlassEffectView (Native Liquid Glass)"
                glass_status = "ok"
            elif has_vev:
                glass_mode = "NSVisualEffectView (Translucent Vibrancy)"
                glass_status = "ok"
            else:
                glass_mode = "Software Pastel Glass"
                glass_status = "info"
        except Exception:
            glass_mode = "Software Pastel Glass"
    elif sys.platform == "win32":
        win_rel, win_ver, *_ = platform.win32_ver()
        os_ver_label = f"Windows {win_rel} ({win_ver})" if win_rel else "Windows"
        try:
            build_num = int((win_ver.split(".")[2] if len(win_ver.split(".")) >= 3 else "0") or 0)
            if build_num >= 22621:
                glass_mode = "DWM Desktop Acrylic + Rounded Corners (Win11 22H2+)"
                glass_status = "ok"
            elif build_num >= 17763:
                glass_mode = "DWM Composition Acrylic Blur (Win10/11)"
                glass_status = "ok"
        except Exception:
            glass_mode = "DWM Translucent Glass"
    items.append(
        HealthCheckItem(
            name="Liquid Glass Backdrop",
            category="UI Engine",
            status=glass_status,
            version=os_ver_label,
            detail=glass_mode,
        )
    )

    return items


def classify_error(exc: Exception | str) -> ErrorAdvice:
    """Turn raw PortAudio / yt-dlp / CoreAudio / PyTorch errors into clear fixes."""
    msg = str(exc or "").strip()
    low = msg.lower()

    if "cancelled" in low:
        return ErrorAdvice(
            title="Job Cancelled",
            summary="The active download or analysis job was cancelled.",
            steps=["You can adjust your link, clip range, or sensitivity and run again anytime."],
            issue_key=None,
        )

    if "-9986" in low or "-9997" in low or "portaudio" in low or "hands-free" in low or "bluetooth" in low or "audio output device" in low or "audio input device" in low:
        return ErrorAdvice(
            title="Audio Device Connection Error (PortAudio)",
            summary=msg,
            steps=[
                "Avoid opening Bluetooth headphones as an Input mic (keeps macOS out of low-quality Hands-Free mode).",
                "Click 'Refresh' / 'Refresh devices' after connecting or switching headphones.",
                "Select 'System Audio' or 'MacBook Pro Microphone' as Input, and your headphones as Output.",
            ],
            issue_key="bluetooth_hfp_9986",
        )

    if "externally-managed-environment" in low:
        return ErrorAdvice(
            title="Python Package Environment Locked (PEP 668)",
            summary=msg,
            steps=[
                "Run in Terminal with --user --break-system-packages:",
                "  /Library/Frameworks/Python.framework/Versions/3.14/bin/python3 -m pip install --user --break-system-packages -U yt-dlp yt-dlp-ejs",
            ],
            issue_key="youtube_403_sabr",
        )

    if "cookie" in low or "keychain" in low or "could not copy chrome" in low:
        return ErrorAdvice(
            title="Browser Cookies Locked by macOS",
            summary=msg,
            steps=[
                "Quit your browser completely before using 'Browser Cookies', OR:",
                "Export cookies cleanly via a browser extension ('Get cookies.txt LOCALLY') and choose the cookies.txt file in Library → Download Settings.",
            ],
            issue_key="youtube_403_sabr",
        )

    if any(k in low for k in ("403", "forbidden", "sabr", "po_token", "po token", "n challenge", "nsig", "sign in to confirm", "not a bot", "requested format is not available")):
        return ErrorAdvice(
            title="YouTube Download Blocked / Challenge Error",
            summary=msg,
            steps=[
                "Click the Status Pill → 'Check & Update yt-dlp Now' to get the newest YouTube extractor fixes.",
                "Verify 'deno' is installed (check System & Updates diagnostics).",
                "Provide a YouTube cookies.txt file or PO Token inside Library → Download Settings.",
            ],
            issue_key="youtube_403_sabr",
        )

    if any(k in low for k in ("processtap", "system audio", "permission", "screen & system audio", "audiohardwarecreate")):
        return ErrorAdvice(
            title="macOS System Audio / Microphone Permission Required",
            summary=msg,
            steps=[
                "Open System Settings → Privacy & Security → Screen & System Audio Recording.",
                "Enable 'Audio Note Monitor' (especially under System Audio Recording Only).",
                "Quit and reopen Audio Note Monitor for permissions to take effect.",
            ],
            issue_key="system_audio_perm",
        )

    if "ffmpeg" in low or "ffprobe" in low:
        return ErrorAdvice(
            title="FFmpeg Media Decode / Trim Error",
            summary=msg,
            steps=[
                "Verify 'ffmpeg' is installed (brew install ffmpeg) in System & Updates diagnostics.",
                "If a cached clip was truncated, click 'New session' or paste the URL again without stale corrupt files.",
            ],
            issue_key="youtube_403_sabr",
        )

    if any(k in low for k in ("demucs", "torchcodec", "mps", "metal")):
        return ErrorAdvice(
            title="AI Processing Error (Demucs / CREPE)",
            summary=msg,
            steps=[
                "Set AUDIO_NOTE_MONITOR_CREPE_DEVICE=cpu if MPS GPU hits an OS driver error.",
                "Check System & Updates diagnostics to verify demucs, torch, and torchcrepe versions.",
            ],
            issue_key="demucs_mps_torchcodec",
        )

    return ErrorAdvice(
        title="Operation Failed",
        summary=msg or "An unexpected error occurred.",
        steps=[
            f"Check {LOG_PATH} or open Known Bugs & Fixes for common troubleshooting steps.",
            f"App data folder: {APP_SUPPORT}",
        ],
        issue_key="app_launch_logs",
    )
