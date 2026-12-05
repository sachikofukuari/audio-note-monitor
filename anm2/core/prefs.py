"""Persistent user preferences with atomic JSON writes."""

from __future__ import annotations

import json
import os
import threading
from typing import Any

from .paths import APP_SUPPORT, PREFS_PATH

_PREFS_LOCK = threading.Lock()

DEFAULTS: dict[str, Any] = {
    "device_id": None,  # input: int | "system_audio" | None
    "device_name": "",
    "output_device_id": None,  # output: int | None (system default)
    "output_device_name": "",
    "output_volume": 80,  # 0-100 master playback volume
    "crepe_sensitivity": 55,  # 0-100 offline CREPE sensitivity
    "sensitivity": 20,  # live noise gate slider 1-100
    "bass_reject": 90,  # Hz
    "lock_zoom": False,
    "spectrum_visible": True,
    "acapella_mode": True,  # True = vocal-only input; False = full mix
    "analyzer_follow": True,  # follow playhead while playing (offline)
    "ytdlp_token": "",  # YouTube PO token (po_token)
    "cookies_browser": "",  # yt-dlp cookies-from-browser ("", chrome, safari, ...)
    "cookies_file": "",  # exported Netscape cookies.txt path
    "auto_update_enabled": True,  # auto-check yt-dlp / yt-dlp-ejs on launch
    "last_update_check": 0.0,  # epoch seconds of last PyPI check
    "auto_check_app_updates": True,  # prompt on launch when a newer GitHub release is published
    "skipped_app_update_version": "",  # version string skipped by user via "Skip This Version"
    "dark_mode": True,  # Dark Mode Only — Obsidian & Pink Liquid Glass
    "last_page": 0,  # 0 = Live Tracking, 1 = Separate Audio & Library
    "window_w": 1240,
    "window_h": 820,
}


def load_prefs() -> dict[str, Any]:
    """Load preferences merged with defaults."""
    data = dict(DEFAULTS)
    with _PREFS_LOCK:
        try:
            if PREFS_PATH.is_file():
                saved = json.loads(PREFS_PATH.read_text(encoding="utf-8"))
                if isinstance(saved, dict):
                    for k, v in saved.items():
                        if k in DEFAULTS or isinstance(v, (str, int, float, bool, type(None))):
                            data[k] = v
        except Exception:
            pass
    data["dark_mode"] = True
    return data


def save_prefs(data: dict[str, Any]) -> None:
    """Atomically persist preferences to JSON without losing unrelated keys."""
    with _PREFS_LOCK:
        try:
            APP_SUPPORT.mkdir(parents=True, exist_ok=True)
            base: dict[str, Any] = {}
            if PREFS_PATH.is_file():
                try:
                    existing = json.loads(PREFS_PATH.read_text(encoding="utf-8"))
                    if isinstance(existing, dict):
                        base.update(existing)
                except Exception:
                    pass
            for k in DEFAULTS:
                base[k] = data.get(k, base.get(k, DEFAULTS[k]))
            for k, v in data.items():
                if k not in base and isinstance(v, (str, int, float, bool, type(None))):
                    base[k] = v

            tmp_path = PREFS_PATH.with_name(f"{PREFS_PATH.name}.{os.getpid()}.tmp")
            tmp_path.write_text(json.dumps(base, indent=2), encoding="utf-8")
            if os.name == "posix":
                try:
                    os.chmod(tmp_path, 0o600)
                except Exception:
                    pass
            os.replace(tmp_path, PREFS_PATH)
        except Exception:
            try:
                tmp_path = PREFS_PATH.with_name(f"{PREFS_PATH.name}.{os.getpid()}.tmp")
                if tmp_path.exists():
                    tmp_path.unlink(missing_ok=True)
            except Exception:
                pass
