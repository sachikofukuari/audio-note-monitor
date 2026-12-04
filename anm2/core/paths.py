"""Filesystem locations and cross-platform runtime helpers used by Audio Note Monitor V2."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Mapping


def resolve_platform_dirs(
    platform_name: str | None = None,
    env: Mapping[str, str] | None = None,
    home: Path | None = None,
) -> tuple[Path, Path, Path]:
    """
    Return (app_support_dir, cache_root_dir, legacy_v1_app_support_dir)
    for macOS ('darwin'), Windows ('win32'), or Linux/XDG.
    """
    plat = platform_name or sys.platform
    environ = env if env is not None else os.environ
    user_home = home if home is not None else Path.home()

    if plat == "win32":
        roaming = Path(environ.get("APPDATA") or (user_home / "AppData" / "Roaming"))
        local = Path(environ.get("LOCALAPPDATA") or (user_home / "AppData" / "Local"))
        app_support = roaming / "AudioNoteMonitor"
        cache_root = local / "AudioNoteMonitor" / "Cache"
        legacy_support = roaming / "AudioNoteMonitorV2"
        return app_support, cache_root, legacy_support

    if plat == "darwin":
        app_support = user_home / "Library" / "Application Support" / "AudioNoteMonitor"
        cache_root = user_home / "Library" / "Caches" / "AudioNoteMonitor"
        legacy_support = user_home / "Library" / "Application Support" / "AudioNoteMonitorV2"
        return app_support, cache_root, legacy_support

    xdg_data = Path(environ.get("XDG_DATA_HOME") or (user_home / ".local" / "share"))
    xdg_cache = Path(environ.get("XDG_CACHE_HOME") or (user_home / ".cache"))
    return (
        xdg_data / "AudioNoteMonitor",
        xdg_cache / "AudioNoteMonitor",
        xdg_data / "AudioNoteMonitorV2",
    )


APP_SUPPORT, CACHE_ROOT, LEGACY_APP_SUPPORT = resolve_platform_dirs()
OFFLINE_DIR = APP_SUPPORT / "offline"
CACHE_DIR = OFFLINE_DIR / "cache"
USER_PACKAGES_DIR = APP_SUPPORT / "packages"
PREFS_PATH = APP_SUPPORT / "preferences.json"
LOG_PATH = APP_SUPPORT / "app.log"

# Original Audio Note Monitor data (read-only; used by "Import V1 History")
LEGACY_OFFLINE_DIR = LEGACY_APP_SUPPORT / "offline"

# Project / bundle root (…/audio-note-monitor-v2, …/Resources/app, or PyInstaller _MEIPASS)
if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
    PROJECT_ROOT = Path(getattr(sys, "_MEIPASS")).resolve()
else:
    PROJECT_ROOT = Path(__file__).resolve().parents[2]


def subprocess_window_kwargs() -> dict[str, int]:
    """Return Popen/run kwargs that suppress flashing console windows on Windows GUI builds."""
    if sys.platform == "win32":
        flag = int(getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000))
        return {"creationflags": flag}
    return {}


def ensure_dirs() -> None:
    """Create application support and cache directories if missing."""
    for d in (APP_SUPPORT, OFFLINE_DIR, CACHE_DIR, CACHE_ROOT):
        d.mkdir(parents=True, exist_ok=True)


def resolve_ca_bundle() -> str:
    """Locate a valid PEM certificate bundle (certifi first, then OS SSL store)."""
    try:
        import certifi  # type: ignore

        ca = certifi.where()
        if ca and os.path.isfile(ca):
            return ca
    except Exception:
        pass
    for candidate in ("/etc/ssl/cert.pem", "/etc/ssl/certs/ca-certificates.crt"):
        if os.path.isfile(candidate):
            return candidate
    return ""


# Keep Windows DLL directory handles alive for the lifetime of the process.
_DLL_DIR_HANDLES: list[object] = []


def _register_windows_dll_dirs(exe_dir: Path) -> None:
    """Register bundled Windows DLL directories with os.add_dll_directory."""
    if sys.platform != "win32":
        return
    add_dll_dir = getattr(os, "add_dll_directory", None)
    if add_dll_dir is None:
        return
    dll_candidates = [
        exe_dir,
        PROJECT_ROOT / "bin",
        exe_dir / "Lib" / "site-packages" / "torch" / "lib",
        exe_dir / "Lib" / "site-packages" / "numpy.libs",
        exe_dir / "Lib" / "site-packages" / "scipy.libs",
        exe_dir / "Lib" / "site-packages" / "webview" / "lib" / "x64",
    ]
    seen = {os.path.normcase(str(getattr(h, "path", ""))) for h in _DLL_DIR_HANDLES}
    for d in dll_candidates:
        try:
            if d.is_dir():
                norm_d = os.path.normcase(str(d))
                if norm_d in seen:
                    continue
                handle = add_dll_dir(str(d))
                _DLL_DIR_HANDLES.append(handle)
                seen.add(norm_d)
        except Exception:
            pass


def ensure_runtime_path() -> None:
    """Ensure CLI helpers (ffmpeg, ffprobe, deno, node), TLS certs, and PyTorch MPS fallback are configured."""
    os.environ.setdefault("PYTORCH_ENABLE_MPS_FALLBACK", "1")
    if USER_PACKAGES_DIR.is_dir():
        user_pkg_str = str(USER_PACKAGES_DIR)
        if user_pkg_str not in sys.path:
            sys.path.insert(0, user_pkg_str)

    ca = resolve_ca_bundle()
    if ca:
        os.environ.setdefault("SSL_CERT_FILE", ca)
        os.environ.setdefault("REQUESTS_CA_BUNDLE", ca)
        os.environ.setdefault("PIP_CERT", ca)

    exe_dir = Path(sys.executable).resolve().parent
    candidates: list[str] = []

    if sys.platform == "win32":
        _register_windows_dll_dirs(exe_dir)
        local_app = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        prog_files = os.environ.get("ProgramFiles") or r"C:\Program Files"
        user_prof = os.environ.get("USERPROFILE") or str(Path.home())
        candidates.extend(
            [
                str(PROJECT_ROOT / "bin"),
                str(exe_dir),
                str(exe_dir / "Scripts"),
                os.path.join(local_app, "Microsoft", "WinGet", "Links"),
                os.path.join(user_prof, ".deno", "bin"),
                os.path.join(prog_files, "ffmpeg", "bin"),
                os.path.join(local_app, "Programs", "ffmpeg", "bin"),
                r"C:\ffmpeg\bin",
            ]
        )
    else:
        candidates.extend(
            [
                str(PROJECT_ROOT.parent / "bin"),
                str(PROJECT_ROOT / "bin"),
                str(exe_dir),
                "/opt/homebrew/bin",
                "/opt/homebrew/sbin",
                "/usr/local/bin",
                "/usr/local/sbin",
                "/usr/bin",
                "/bin",
            ]
        )

    current = os.environ.get("PATH", "")
    parts = [p for p in current.split(os.pathsep) if p]
    seen = {os.path.normcase(p) for p in parts}
    prefix: list[str] = []
    for c in candidates:
        norm_c = os.path.normcase(c) if c else ""
        if c and norm_c not in seen and os.path.isdir(c):
            prefix.append(c)
            seen.add(norm_c)
    if prefix:
        os.environ["PATH"] = os.pathsep.join(prefix + parts)
