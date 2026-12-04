"""
Non-blocking yt-dlp / yt-dlp-ejs auto-updater using PyPI JSON API and safe pip upgrades.

Respects a 6-hour check cooldown, handles offline gracefully without errors,
never auto-upgrades heavy binary stacks (PyTorch/Demucs/PyQt6), and automatically
handles PEP 668 externally-managed-environment with --break-system-packages.
"""

from __future__ import annotations

import importlib
import importlib.metadata
import importlib.util
import json
import logging
import os
import shutil
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass

from packaging.version import Version

from .paths import USER_PACKAGES_DIR, resolve_ca_bundle, subprocess_window_kwargs
from .prefs import load_prefs, save_prefs

logger = logging.getLogger(__name__)

CHECK_COOLDOWN_SECONDS = 6 * 3600.0
UPDATE_PACKAGES = ("yt-dlp", "yt-dlp-ejs")


@dataclass
class UpdateStatus:
    state: str  # "idle" | "checking" | "up_to_date" | "updated" | "update_available" | "offline" | "error"
    summary: str
    details: str = ""
    ytdlp_current: str = ""
    ytdlp_latest: str = ""
    ejs_current: str = ""
    ejs_latest: str = ""


def _installed_version(pkg: str) -> str:
    try:
        return importlib.metadata.version(pkg)
    except Exception:
        return ""


def _build_ssl_context() -> ssl.SSLContext:
    """Create a verified TLS context using certifi or macOS /etc/ssl/cert.pem."""
    ca = resolve_ca_bundle()
    if ca:
        try:
            return ssl.create_default_context(cafile=ca)
        except Exception:
            pass
    return ssl.create_default_context()


def _fetch_pypi_latest(pkg: str, timeout: float = 4.0) -> str | None:
    """Query PyPI JSON metadata with verified TLS certs (curl fallback); return None when offline."""
    url = f"https://pypi.org/pypi/{pkg}/json"
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "AudioNoteMonitor/1.0 (desktop updater)",
            "Accept": "application/json",
        },
    )
    try:
        ctx = _build_ssl_context()
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
            if getattr(resp, "status", 200) != 200:
                return None
            payload = json.loads(resp.read().decode("utf-8", errors="replace"))
            ver = str((payload.get("info") or {}).get("version") or "").strip()
            return ver or None
    except Exception:
        pass

    curl_bin = shutil.which("curl") or ("/usr/bin/curl" if sys.platform == "darwin" else "")
    if curl_bin:
        try:
            r = subprocess.run(
                [curl_bin, "-fsSL", "--max-time", str(int(max(2, round(timeout)))), url],
                capture_output=True,
                text=True,
                timeout=max(3.0, timeout + 1.5),
                **subprocess_window_kwargs(),
            )
            if r.returncode == 0 and r.stdout:
                payload = json.loads(r.stdout)
                ver = str((payload.get("info") or {}).get("version") or "").strip()
                return ver or None
        except Exception:
            pass
    return None


def _is_newer(latest: str | None, current: str) -> bool:
    if not latest:
        return False
    if not current:
        return True
    try:
        return Version(latest) > Version(current)
    except Exception:
        return latest != current


def _purge_ytdlp_modules() -> None:
    """Ensure next import picks up newly upgraded yt-dlp / yt-dlp-ejs code."""
    for name in list(sys.modules.keys()):
        if name == "yt_dlp" or name.startswith("yt_dlp.") or name == "yt_dlp_ejs" or name.startswith("yt_dlp_ejs."):
            sys.modules.pop(name, None)
    importlib.invalidate_caches()


def _is_bundled_runtime() -> bool:
    if os.environ.get("ANM2_BUNDLED_RUNTIME") == "1":
        return True
    exe_norm = sys.executable.replace("\\", "/")
    return ".app/Contents/Resources/runtime" in exe_norm


def upgrade_ytdlp_packages() -> tuple[bool, str]:
    """
    Upgrade yt-dlp and yt-dlp-ejs via pip, omitting --user inside virtualenvs,
    targeting Application Support/packages in bundled runtimes so signed .app bundles
    stay immutable, and retrying cleanly if PEP 668 blocks.
    Returns (success, output_summary).
    """
    if getattr(sys, "frozen", False):
        return False, "Bundled standalone executable — download a newer release to update bundled libraries."

    env = dict(os.environ)
    ca = resolve_ca_bundle()
    if ca:
        env.setdefault("SSL_CERT_FILE", ca)
        env.setdefault("PIP_CERT", ca)

    win_kw = subprocess_window_kwargs()

    if _is_bundled_runtime():
        if importlib.util.find_spec("pip") is None:
            return False, "Bundled standalone runtime — download a newer release to update bundled libraries."
        USER_PACKAGES_DIR.mkdir(parents=True, exist_ok=True)
        try:
            out = subprocess.check_output(
                [
                    sys.executable,
                    "-m",
                    "pip",
                    "install",
                    "--upgrade",
                    "--no-warn-script-location",
                    "--target",
                    str(USER_PACKAGES_DIR),
                    *UPDATE_PACKAGES,
                ],
                text=True,
                stderr=subprocess.STDOUT,
                timeout=90,
                env=env,
                **win_kw,
            )
            user_pkg_str = str(USER_PACKAGES_DIR)
            if user_pkg_str not in sys.path:
                sys.path.insert(0, user_pkg_str)
            _purge_ytdlp_modules()
            return True, out.strip()
        except Exception as e:
            out_str = getattr(e, "output", str(e))
            if isinstance(out_str, bytes):
                out_str = out_str.decode("utf-8", "ignore")
            return False, str(out_str).strip()[-600:]

    in_venv = sys.prefix != getattr(sys, "base_prefix", sys.prefix)
    user_args = [] if in_venv else ["--user"]

    cmd_base = [
        sys.executable,
        "-m",
        "pip",
        "install",
        *user_args,
        "-U",
        *UPDATE_PACKAGES,
    ]
    try:
        out = subprocess.check_output(
            cmd_base,
            text=True,
            stderr=subprocess.STDOUT,
            timeout=90,
            env=env,
            **win_kw,
        )
        _purge_ytdlp_modules()
        return True, out.strip()
    except subprocess.CalledProcessError as e:
        out_str = e.output if isinstance(e.output, str) else str(e)
        if "externally-managed-environment" in out_str:
            try:
                out2 = subprocess.check_output(
                    [
                        sys.executable,
                        "-m",
                        "pip",
                        "install",
                        *user_args,
                        "-U",
                        "--break-system-packages",
                        *UPDATE_PACKAGES,
                    ],
                    text=True,
                    stderr=subprocess.STDOUT,
                    timeout=90,
                    env=env,
                    **win_kw,
                )
                _purge_ytdlp_modules()
                return True, out2.strip()
            except Exception as e2:
                out_str = getattr(e2, "output", str(e2))
                if isinstance(out_str, bytes):
                    out_str = out_str.decode("utf-8", "ignore")
        return False, str(out_str).strip()[-600:]
    except Exception as e:
        return False, str(e).strip()[-600:]


def check_and_maybe_update(
    *,
    auto_install: bool = True,
    force: bool = False,
) -> UpdateStatus:
    """
    Check PyPI for newer yt-dlp & yt-dlp-ejs and optionally install automatically.
    Safe to call from a background thread at launch; fails gracefully offline.
    """
    prefs = load_prefs()
    cur_yt = _installed_version("yt-dlp")
    cur_ejs = _installed_version("yt-dlp-ejs")

    if not force and not bool(prefs.get("auto_update_enabled", True)):
        return UpdateStatus(
            state="idle",
            summary=f"yt-dlp {cur_yt or '?'}",
            details="Automatic updates are turned off in Diagnostics.",
            ytdlp_current=cur_yt,
            ejs_current=cur_ejs,
        )

    last_chk = float(prefs.get("last_update_check") or 0.0)
    now = time.time()
    if not force and last_chk > 0 and (now - last_chk) < CHECK_COOLDOWN_SECONDS:
        return UpdateStatus(
            state="up_to_date",
            summary="Up to date",
            details=f"yt-dlp {cur_yt or '?'} checked within the last 6 hours.",
            ytdlp_current=cur_yt,
            ytdlp_latest=cur_yt,
            ejs_current=cur_ejs,
            ejs_latest=cur_ejs,
        )

    lat_yt = _fetch_pypi_latest("yt-dlp")
    lat_ejs = _fetch_pypi_latest("yt-dlp-ejs")

    if lat_yt is None and lat_ejs is None:
        return UpdateStatus(
            state="offline",
            summary="Offline · Ready",
            details="No internet connection to check PyPI updates right now.",
            ytdlp_current=cur_yt,
            ejs_current=cur_ejs,
        )

    prefs["last_update_check"] = now
    save_prefs(prefs)

    need_yt = _is_newer(lat_yt, cur_yt)
    need_ejs = _is_newer(lat_ejs, cur_ejs)

    if not (need_yt or need_ejs):
        return UpdateStatus(
            state="up_to_date",
            summary="Up to date",
            details=f"yt-dlp {cur_yt} and yt-dlp-ejs {cur_ejs or 'n/a'} are current.",
            ytdlp_current=cur_yt,
            ytdlp_latest=lat_yt or cur_yt,
            ejs_current=cur_ejs,
            ejs_latest=lat_ejs or cur_ejs,
        )

    if not auto_install:
        return UpdateStatus(
            state="update_available",
            summary=f"Update: yt-dlp {lat_yt or cur_yt}",
            details=f"Installed: yt-dlp {cur_yt}, ejs {cur_ejs}. Latest: {lat_yt}, {lat_ejs}.",
            ytdlp_current=cur_yt,
            ytdlp_latest=lat_yt or "",
            ejs_current=cur_ejs,
            ejs_latest=lat_ejs or "",
        )

    ok, out_msg = upgrade_ytdlp_packages()
    if ok:
        new_yt = _installed_version("yt-dlp") or (lat_yt or cur_yt)
        new_ejs = _installed_version("yt-dlp-ejs") or (lat_ejs or cur_ejs)
        logger.info("Upgraded yt-dlp (%s -> %s), yt-dlp-ejs (%s -> %s)", cur_yt, new_yt, cur_ejs, new_ejs)
        return UpdateStatus(
            state="updated",
            summary=f"Updated → {new_yt}",
            details=out_msg[-500:] if out_msg else f"Updated to yt-dlp {new_yt} and yt-dlp-ejs {new_ejs}.",
            ytdlp_current=new_yt,
            ytdlp_latest=lat_yt or new_yt,
            ejs_current=new_ejs,
            ejs_latest=lat_ejs or new_ejs,
        )

    logger.warning("yt-dlp auto-update failed: %s", out_msg)
    return UpdateStatus(
        state="error",
        summary="Update issue",
        details=out_msg or "Failed to run pip upgrade.",
        ytdlp_current=cur_yt,
        ytdlp_latest=lat_yt or "",
        ejs_current=cur_ejs,
        ejs_latest=lat_ejs or "",
    )
