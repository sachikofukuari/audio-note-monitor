"""
GitHub Releases auto-updater for Audio Note Monitor (macOS & Windows).

Features:
- Checks GitHub Releases (`releases/latest`) at launch and on demand, using ETag
  caching (`If-None-Match`) so 304 responses consume zero GitHub API rate limit,
  plus a redirect fallback if the API is rate-limited.
- Enforces strict HTTPS + GitHub host/redirect allowlists (with an explicit
  loopback-only `ANM2_UPDATE_TEST_BASE_URL` override for automated E2E tests).
- Requires and verifies `SHA256SUMS.txt` before staging or applying any update.
- Stages and swaps atomically via a detached helper after the host app exits:
  * macOS `.app`: mounts `.dmg` read-only, verifies `codesign --verify --deep --strict`
    and `CFBundleIdentifier`, copies via `ditto`, atomically swaps & relaunches.
  * Windows installed (`Uninstall.exe` present): runs `Setup.exe /S /D=<target>`
    silently after exit and relaunches via PSF-signed `runtime\\pythonw.exe`.
  * Windows portable: validates ZIP against Zip-Slip, extracts, mirrors via
    `robocopy /MIR`, and relaunches via `runtime\\pythonw.exe`.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import plistlib
import re
import shutil
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
import zipfile
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Callable
from urllib.parse import urljoin, urlsplit

from packaging.version import Version

from anm2 import APP_NAME, GITHUB_REPO, __version__

from .paths import APP_SUPPORT, resolve_ca_bundle, subprocess_window_kwargs
from .prefs import load_prefs, save_prefs

logger = logging.getLogger(__name__)

MACOS_ASSET = "Audio-Note-Monitor-macOS.dmg"
WIN_SETUP_ASSET = "Audio-Note-Monitor-Windows-Setup.exe"
WIN_PORTABLE_ASSET = "Audio-Note-Monitor-Windows-Portable.zip"
CHECKSUM_ASSET = "SHA256SUMS.txt"

EXPECTED_BUNDLE_ID = "com.audionotemonitor.app"
UPDATES_DIR = APP_SUPPORT / "updates"

ALLOWED_UPDATE_HOSTS = {
    "api.github.com",
    "github.com",
    "objects.githubusercontent.com",
    "release-assets.githubusercontent.com",
}

_INSTALL_LOCK = threading.Lock()
_SHA256_LINE_RE = re.compile(r"^\s*([0-9a-fA-F]{64})\s+[* ]?(.+?)\s*$")


@dataclass
class AppUpdateStatus:
    state: str = "idle"
    current_version: str = __version__
    latest_version: str = ""
    release_tag: str = ""
    release_name: str = ""
    release_notes: str = ""
    release_url: str = f"https://github.com/{GITHUB_REPO}/releases"
    asset_name: str = ""
    asset_url: str = ""
    asset_size: int = 0
    checksum_url: str = ""
    install_mode: str = "source"
    can_auto_install: bool = False
    should_prompt: bool = False
    progress: float = 0.0
    downloaded_bytes: int = 0
    total_bytes: int = 0
    summary: str = f"v{__version__}"
    details: str = ""
    error: str = ""

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


def _test_base_url() -> str:
    raw = (os.environ.get("ANM2_UPDATE_TEST_BASE_URL") or "").strip().rstrip("/")
    if not raw:
        return ""
    parsed = urlsplit(raw)
    if parsed.scheme != "http" or parsed.hostname not in ("127.0.0.1", "localhost"):
        return ""
    return raw


def validate_update_url(url: str) -> str:
    """Validate an update metadata/download URL against HTTPS + GitHub host allowlist."""
    candidate = (url or "").strip()
    if not candidate:
        raise ValueError("Empty update URL")

    test_base = _test_base_url()
    if test_base and candidate.startswith(test_base):
        tail = candidate[len(test_base):]
        if not tail or tail[0] in ("/", "?"):
            return candidate

    parsed = urlsplit(candidate)
    if parsed.scheme.lower() != "https":
        raise ValueError(f"Blocked non-HTTPS update URL: {candidate}")
    host = (parsed.hostname or "").lower().rstrip(".")
    if host in ALLOWED_UPDATE_HOSTS or host.endswith(".githubusercontent.com"):
        return candidate
    raise ValueError(f"Blocked untrusted update host '{host}': {candidate}")


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Ensure every HTTP redirect stays within the trusted GitHub / test loopback allowlist."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[override]
        resolved = urljoin(req.full_url, newurl)
        validate_update_url(resolved)
        next_req = super().redirect_request(req, fp, code, msg, headers, resolved)
        if next_req is not None:
            src_host = (urlsplit(req.full_url).hostname or "").lower()
            dst_host = (urlsplit(resolved).hostname or "").lower()
            if src_host != dst_host:
                next_req.remove_header("Authorization")
        return next_req


def _build_ssl_context() -> ssl.SSLContext:
    ca = resolve_ca_bundle()
    if ca:
        try:
            return ssl.create_default_context(cafile=ca)
        except Exception:
            pass
    return ssl.create_default_context()


def _build_opener() -> urllib.request.OpenerDirector:
    ctx = _build_ssl_context()
    return urllib.request.build_opener(
        urllib.request.HTTPSHandler(context=ctx),
        _SafeRedirectHandler(),
    )


def _normalize_version(tag_or_ver: str) -> str:
    v = (tag_or_ver or "").strip()
    if v.lower().startswith("v"):
        v = v[1:].strip()
    return v


def _is_version_newer(latest: str, current: str) -> bool:
    lat = _normalize_version(latest)
    cur = _normalize_version(current)
    if not lat:
        return False
    if not cur:
        return True
    try:
        return Version(lat) > Version(cur)
    except Exception:
        return lat != cur


def clean_release_notes(markdown_body: str) -> str:
    """Strip checksum blocks and download-table noise so the update prompt stays concise."""
    text = (markdown_body or "").replace("\r\n", "\n").strip()
    if not text:
        return ""
    lines = text.splitlines()
    kept: list[str] = []
    skip_section = False
    for line in lines:
        stripped = line.strip()
        lower = stripped.lower()
        if lower.startswith("## sha-256") or lower.startswith("## sha256"):
            break
        if lower.startswith("## downloads"):
            skip_section = True
            continue
        if skip_section:
            if stripped.startswith("## "):
                skip_section = False
            else:
                continue
        if stripped.startswith("|") and stripped.endswith("|"):
            continue
        kept.append(line)
    out = "\n".join(kept).strip()
    while "\n\n\n" in out:
        out = out.replace("\n\n\n", "\n\n")
    return out


def parse_sha256sums(text: str, filename: str) -> str | None:
    """Extract lowercase 64-char SHA-256 hex digest for `filename` from SHA256SUMS.txt."""
    target_name = Path(filename).name
    for line in (text or "").splitlines():
        m = _SHA256_LINE_RE.match(line)
        if not m:
            continue
        digest, fname = m.group(1).lower(), Path(m.group(2).strip()).name
        if fname == target_name:
            return digest
    return None


def detect_install_context(
    *,
    platform_name: str | None = None,
    target_override: Path | str | None = None,
) -> tuple[str, Path | None, str, bool]:
    """
    Detect how Audio Note Monitor is installed and which release asset matches.
    Returns `(install_mode, target_path, asset_name, can_auto_install)`.
    """
    plat = platform_name or sys.platform

    if plat == "darwin":
        bundle_path: Path | None = None
        if target_override is not None:
            bundle_path = Path(target_override).expanduser()
        else:
            env_bundle = (os.environ.get("ANM2_APP_BUNDLE_PATH") or "").strip()
            if env_bundle:
                bundle_path = Path(env_bundle).expanduser()
            else:
                for seed in (Path(sys.executable).resolve(), Path(__file__).resolve()):
                    for parent in [seed, *seed.parents]:
                        if parent.name.endswith(".app") and (parent / "Contents" / "Info.plist").is_file():
                            bundle_path = parent
                            break
                    if bundle_path is not None:
                        break

        if bundle_path is not None and (bundle_path / "Contents" / "Info.plist").is_file():
            resolved = bundle_path.resolve()
            if str(resolved).startswith("/Volumes/"):
                return ("macos_readonly_dmg", resolved, MACOS_ASSET, False)
            return ("macos_app", resolved, MACOS_ASSET, True)
        return ("source", None, MACOS_ASSET, False)

    if plat == "win32":
        root_path: Path | None = None
        if target_override is not None:
            root_path = Path(target_override).expanduser()
        else:
            env_root = (os.environ.get("ANM2_APP_ROOT") or "").strip()
            if env_root:
                root_path = Path(env_root).expanduser()
            else:
                cand = Path(__file__).resolve().parents[2]
                if (cand / "runtime" / "pythonw.exe").is_file():
                    root_path = cand

        if root_path is not None and (root_path / "runtime" / "pythonw.exe").is_file():
            if (root_path / "Uninstall.exe").is_file():
                return ("windows_installed", root_path, WIN_SETUP_ASSET, True)
            if (root_path / "windows" / "AudioNoteMonitor.pyw").is_file():
                return ("windows_portable", root_path, WIN_PORTABLE_ASSET, True)
        return ("source", None, WIN_SETUP_ASSET, False)

    return ("source", None, MACOS_ASSET, False)


def _current_app_version(explicit_version: str | None = None) -> str:
    if explicit_version:
        return _normalize_version(explicit_version)
    if _test_base_url():
        override = (os.environ.get("ANM2_APP_VERSION_OVERRIDE") or "").strip()
        if override:
            return _normalize_version(override)
    return _normalize_version(__version__)


def _release_cache_path() -> Path:
    return UPDATES_DIR / "release_cache.json"


def _load_release_cache() -> dict[str, object]:
    p = _release_cache_path()
    try:
        if p.is_file():
            data = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
    except Exception:
        pass
    return {}


def _save_release_cache(cache: dict[str, object]) -> None:
    try:
        UPDATES_DIR.mkdir(parents=True, exist_ok=True)
        p = _release_cache_path()
        tmp = p.with_name(f"{p.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(cache, indent=2), encoding="utf-8")
        os.replace(tmp, p)
    except Exception:
        pass


def _win_long_fs_path(path: Path | str) -> str:
    """Return extended-length Win32 path (`\\\\?\\...`) on Windows to bypass MAX_PATH (260)."""
    raw = os.path.abspath(str(path))
    if sys.platform == "win32" and not raw.startswith("\\\\?\\") and not raw.startswith("\\\\"):
        return "\\\\?\\" + raw
    return raw


def _safe_rmtree_path(path: Path) -> None:
    shutil.rmtree(_win_long_fs_path(path) if sys.platform == "win32" else path, ignore_errors=True)


def _cleanup_stale_stages(preserve_dir: Path | None = None) -> None:
    if not UPDATES_DIR.is_dir():
        return
    for child in UPDATES_DIR.iterdir():
        if preserve_dir is not None and child == preserve_dir:
            continue
        if child.name.startswith("stage_"):
            _safe_rmtree_path(child)


def _fetch_latest_release_payload(timeout: float = 8.0) -> dict[str, object]:
    test_base = _test_base_url()
    if test_base:
        api_url = f"{test_base}/releases/latest"
    else:
        api_url = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"

    validate_update_url(api_url)
    opener = _build_opener()
    cache = _load_release_cache() if not test_base else {}
    headers = {
        "User-Agent": f"{APP_NAME.replace(' ', '')}/{__version__}",
        "Accept": "application/vnd.github+json",
    }
    cached_etag = str(cache.get("etag") or "").strip()
    if cached_etag and cache.get("payload"):
        headers["If-None-Match"] = cached_etag

    req = urllib.request.Request(api_url, headers=headers)
    try:
        with opener.open(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            payload = json.loads(raw)
            if not isinstance(payload, dict):
                raise ValueError("Invalid GitHub release payload")
            etag = str(resp.headers.get("ETag") or "").strip()
            if not test_base and etag:
                _save_release_cache({"etag": etag, "payload": payload, "saved_at": time.time()})
            return payload
    except urllib.error.HTTPError as e:
        if e.code == 304 and isinstance(cache.get("payload"), dict):
            return dict(cache["payload"])  # type: ignore[arg-type]
        if not test_base and e.code in (403, 429):
            return _fetch_release_via_redirect(opener, timeout=timeout)
        raise


def _fetch_release_via_redirect(
    opener: urllib.request.OpenerDirector,
    *,
    timeout: float = 8.0,
) -> dict[str, object]:
    """Fallback if GitHub API is rate-limited: resolve `github.com/<repo>/releases/latest`."""
    latest_web = f"https://github.com/{GITHUB_REPO}/releases/latest"
    validate_update_url(latest_web)
    req = urllib.request.Request(
        latest_web,
        headers={"User-Agent": f"{APP_NAME.replace(' ', '')}/{__version__}"},
    )
    with opener.open(req, timeout=timeout) as resp:
        final_url = validate_update_url(resp.geturl())
    m = re.search(r"/releases/tag/([^/?#]+)$", final_url)
    if not m:
        raise ValueError(f"Could not parse release tag from {final_url}")
    tag = urllib.parse.unquote(m.group(1))
    base_dl = f"https://github.com/{GITHUB_REPO}/releases/download/{tag}"
    assets = [
        {"name": name, "browser_download_url": f"{base_dl}/{name}", "size": 0}
        for name in (MACOS_ASSET, WIN_SETUP_ASSET, WIN_PORTABLE_ASSET, CHECKSUM_ASSET)
    ]
    return {
        "tag_name": tag,
        "name": f"{APP_NAME} {tag}",
        "body": "",
        "html_url": final_url,
        "draft": False,
        "prerelease": False,
        "assets": assets,
    }


def _is_network_offline_error(exc: Exception) -> bool:
    if isinstance(exc, urllib.error.URLError) and not isinstance(exc, urllib.error.HTTPError):
        return True
    if isinstance(exc, (TimeoutError, ConnectionError, OSError)):
        return True
    return False


def check_for_app_update(
    *,
    force: bool = False,
    allow_prompt: bool = True,
    current_version: str | None = None,
    target_override: Path | str | None = None,
) -> AppUpdateStatus:
    """
    Query GitHub Releases for a newer Audio Note Monitor version.
    Sets `should_prompt=True` when a newer version is available and not skipped.
    """
    cur_ver = _current_app_version(current_version)
    install_mode, _target, asset_name, can_auto = detect_install_context(target_override=target_override)
    prefs = load_prefs()

    if not force and not bool(prefs.get("auto_check_app_updates", True)):
        return AppUpdateStatus(
            state="idle",
            current_version=cur_ver,
            install_mode=install_mode,
            can_auto_install=can_auto,
            should_prompt=False,
            summary=f"v{cur_ver}",
            details="Launch app-update checks are disabled in Settings.",
        )

    try:
        payload = _fetch_latest_release_payload()
    except Exception as exc:
        if _is_network_offline_error(exc):
            return AppUpdateStatus(
                state="offline",
                current_version=cur_ver,
                install_mode=install_mode,
                can_auto_install=can_auto,
                should_prompt=False,
                summary=f"v{cur_ver} · Offline",
                details="Could not reach GitHub right now.",
            )
        logger.warning("GitHub release check failed: %s", exc)
        return AppUpdateStatus(
            state="error",
            current_version=cur_ver,
            install_mode=install_mode,
            can_auto_install=can_auto,
            should_prompt=False,
            summary="Update check failed",
            details=str(exc),
            error=str(exc),
        )

    if bool(payload.get("draft")) or bool(payload.get("prerelease")):
        return AppUpdateStatus(
            state="up_to_date",
            current_version=cur_ver,
            install_mode=install_mode,
            can_auto_install=can_auto,
            should_prompt=False,
            summary=f"Up to date (v{cur_ver})",
            details="No stable release update available.",
        )

    tag = str(payload.get("tag_name") or "").strip()
    latest_ver = _normalize_version(tag)
    release_name = str(payload.get("name") or f"{APP_NAME} v{latest_ver}").strip()
    release_url = str(payload.get("html_url") or f"https://github.com/{GITHUB_REPO}/releases/tag/{tag}").strip()
    validate_update_url(release_url)
    notes = clean_release_notes(str(payload.get("body") or ""))

    assets = payload.get("assets") if isinstance(payload.get("assets"), list) else []
    asset_url = ""
    asset_size = 0
    checksum_url = ""
    for item in assets:
        if not isinstance(item, dict):
            continue
        nm = str(item.get("name") or "")
        dl = str(item.get("browser_download_url") or "")
        if nm == asset_name and dl:
            asset_url = validate_update_url(dl)
            asset_size = int(item.get("size") or 0)
        elif nm == CHECKSUM_ASSET and dl:
            checksum_url = validate_update_url(dl)

    if not _is_version_newer(latest_ver, cur_ver):
        return AppUpdateStatus(
            state="up_to_date",
            current_version=cur_ver,
            latest_version=latest_ver or cur_ver,
            release_tag=tag,
            release_name=release_name,
            release_notes=notes,
            release_url=release_url,
            asset_name=asset_name,
            asset_url=asset_url,
            asset_size=asset_size,
            checksum_url=checksum_url,
            install_mode=install_mode,
            can_auto_install=can_auto,
            should_prompt=False,
            summary=f"Up to date (v{cur_ver})",
            details=f"Latest GitHub release is v{latest_ver or cur_ver}.",
        )

    skipped_ver = _normalize_version(str(prefs.get("skipped_app_update_version") or ""))
    should_prompt = bool(allow_prompt and (force or skipped_ver != latest_ver))

    if not checksum_url or not asset_url:
        can_auto = False

    if install_mode == "macos_readonly_dmg":
        detail_msg = "Move Audio Note Monitor.app to Applications to enable automatic in-app updates."
    elif not can_auto:
        detail_msg = f"Download v{latest_ver} from GitHub Releases to update."
    else:
        detail_msg = f"v{latest_ver} is ready to download and install."

    return AppUpdateStatus(
        state="update_available",
        current_version=cur_ver,
        latest_version=latest_ver,
        release_tag=tag,
        release_name=release_name,
        release_notes=notes,
        release_url=release_url,
        asset_name=asset_name,
        asset_url=asset_url,
        asset_size=asset_size,
        checksum_url=checksum_url,
        install_mode=install_mode,
        can_auto_install=can_auto,
        should_prompt=should_prompt,
        total_bytes=asset_size,
        summary=f"Update available: v{latest_ver}",
        details=detail_msg,
    )


def skip_app_update_version(version: str) -> None:
    norm = _normalize_version(version)
    prefs = load_prefs()
    prefs["skipped_app_update_version"] = norm
    save_prefs(prefs)


def open_release_page(url: str | None = None) -> bool:
    target = (url or f"https://github.com/{GITHUB_REPO}/releases/latest").strip()
    validate_update_url(target)
    return bool(webbrowser.open(target))


def _download_text(url: str, timeout: float = 15.0) -> str:
    validate_update_url(url)
    opener = _build_opener()
    req = urllib.request.Request(url, headers={"User-Agent": f"{APP_NAME.replace(' ', '')}/{__version__}"})
    with opener.open(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", errors="replace")


def _download_verified_file(
    url: str,
    dest: Path,
    expected_sha256: str,
    *,
    expected_size: int = 0,
    progress_cb: Callable[[int, int], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> None:
    validate_update_url(url)
    opener = _build_opener()
    req = urllib.request.Request(url, headers={"User-Agent": f"{APP_NAME.replace(' ', '')}/{__version__}"})
    part = dest.with_name(dest.name + ".part")
    part.unlink(missing_ok=True)
    dest.parent.mkdir(parents=True, exist_ok=True)

    hasher = hashlib.sha256()
    downloaded = 0
    try:
        with opener.open(req, timeout=30.0) as resp, open(part, "wb") as out:
            hdr_len = int(resp.headers.get("Content-Length") or 0)
            total = hdr_len or expected_size
            last_cb = 0.0
            while True:
                if cancel_event is not None and cancel_event.is_set():
                    raise RuntimeError("Update download cancelled.")
                chunk = resp.read(256 * 1024)
                if not chunk:
                    break
                out.write(chunk)
                hasher.update(chunk)
                downloaded += len(chunk)
                now = time.monotonic()
                if progress_cb is not None and (now - last_cb >= 0.15 or (total > 0 and downloaded >= total)):
                    progress_cb(downloaded, total)
                    last_cb = now
        actual_sha = hasher.hexdigest().lower()
        if not hmac.compare_digest(actual_sha, expected_sha256.lower()):
            raise ValueError(
                f"SHA-256 verification failed for {dest.name} "
                f"(expected {expected_sha256[:12]}..., got {actual_sha[:12]}...)."
            )
        os.replace(part, dest)
    except Exception:
        part.unlink(missing_ok=True)
        dest.unlink(missing_ok=True)
        raise


def _stage_macos_app_from_dmg(dmg_path: Path, staged_root: Path) -> Path:
    mount_dir: str | None = None
    mount_dev: str | None = None
    try:
        attach = subprocess.run(
            ["/usr/bin/hdiutil", "attach", str(dmg_path), "-nobrowse", "-readonly", "-plist"],
            capture_output=True,
            check=True,
            timeout=60.0,
        )
        plist_data = plistlib.loads(attach.stdout)
        for ent in plist_data.get("system-entities", []):
            mp = ent.get("mount-point")
            if mp:
                mount_dir = str(mp)
                mount_dev = str(ent.get("dev-entry") or "")
                break
        if not mount_dir or not os.path.isdir(mount_dir):
            raise RuntimeError("Mounted DMG did not expose a readable volume.")

        app_src = Path(mount_dir) / f"{APP_NAME}.app"
        info_plist = app_src / "Contents" / "Info.plist"
        if not info_plist.is_file():
            raise RuntimeError(f"DMG does not contain {APP_NAME}.app")

        info = plistlib.loads(info_plist.read_bytes())
        bundle_id = str(info.get("CFBundleIdentifier") or "")
        if bundle_id != EXPECTED_BUNDLE_ID:
            raise ValueError(f"Unexpected bundle identifier in update: {bundle_id!r}")

        cs = subprocess.run(
            ["/usr/bin/codesign", "--verify", "--deep", "--strict", str(app_src)],
            capture_output=True,
            text=True,
            timeout=60.0,
        )
        if cs.returncode != 0:
            raise RuntimeError(f"Updated macOS app failed codesign verification: {cs.stderr.strip()}")

        staged_app = staged_root / f"{APP_NAME}.app"
        shutil.rmtree(staged_app, ignore_errors=True)
        staged_root.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            ["/usr/bin/ditto", str(app_src), str(staged_app)],
            check=True,
            capture_output=True,
            timeout=120.0,
        )
        return staged_app
    finally:
        if mount_dev:
            subprocess.run(["/usr/bin/hdiutil", "detach", mount_dev, "-quiet"], capture_output=True)
        elif mount_dir:
            subprocess.run(["/usr/bin/hdiutil", "detach", mount_dir, "-quiet"], capture_output=True)


def _extract_portable_zip_safely(zip_path: Path, staged_dir: Path) -> Path:
    os.makedirs(_win_long_fs_path(staged_dir), exist_ok=True)
    base_norm = os.path.normpath(os.path.abspath(str(staged_dir)))
    with zipfile.ZipFile(zip_path, "r") as zf:
        bad = zf.testzip()
        if bad is not None:
            raise ValueError(f"Corrupted ZIP member in update package: {bad}")
        for member in zf.infolist():
            name = member.filename
            if not name:
                continue
            if name.startswith(("/", "\\")) or ":" in name.split("/")[0]:
                raise ValueError(f"Unsafe ZIP path rejected: {name}")
            parts = Path(name).parts
            if ".." in parts:
                raise ValueError(f"Zip-Slip traversal rejected: {name}")
            dest_norm = os.path.normpath(os.path.abspath(os.path.join(base_norm, name)))
            try:
                common = os.path.commonpath([base_norm, dest_norm])
            except ValueError as exc:
                raise ValueError(f"Escaping ZIP path rejected: {name}") from exc
            if common != base_norm:
                raise ValueError(f"Escaping ZIP path rejected: {name}")
            if member.is_dir():
                os.makedirs(_win_long_fs_path(dest_norm), exist_ok=True)
            else:
                os.makedirs(_win_long_fs_path(os.path.dirname(dest_norm)), exist_ok=True)
                with zf.open(member, "r") as src, open(_win_long_fs_path(dest_norm), "wb") as dst:
                    shutil.copyfileobj(src, dst, length=1024 * 1024)

    for cand in [staged_dir, *staged_dir.iterdir()]:
        if (cand / "runtime" / "pythonw.exe").is_file() and (cand / "windows" / "AudioNoteMonitor.pyw").is_file():
            return cand
    raise RuntimeError("Portable ZIP update does not contain runtime/pythonw.exe and AudioNoteMonitor.pyw")


def _launch_macos_swap_helper(
    *,
    stage_dir: Path,
    staged_app: Path,
    target_app: Path,
    host_pid: int | None,
    bridge_pid: int | None,
    relaunch: bool,
) -> None:
    log_path = UPDATES_DIR / "last_update.log"
    UPDATES_DIR.mkdir(parents=True, exist_ok=True)
    script_path = stage_dir / "apply_update.sh"
    target_escaped = str(target_app).replace("'", "'\"'\"'")
    staged_escaped = str(staged_app).replace("'", "'\"'\"'")
    stage_escaped = str(stage_dir).replace("'", "'\"'\"'")
    host_pid_str = str(host_pid) if host_pid and host_pid > 1 else ""
    bridge_pid_str = str(bridge_pid) if bridge_pid and bridge_pid > 1 else ""
    relaunch_flag = "1" if relaunch else "0"

    script_body = f"""#!/bin/bash
set -euo pipefail
TARGET='{target_escaped}'
STAGED='{staged_escaped}'
STAGE_DIR='{stage_escaped}'
HOST_PID='{host_pid_str}'
BRIDGE_PID='{bridge_pid_str}'
RELAUNCH='{relaunch_flag}'

wait_pid() {{
  local p="$1"
  [ -z "$p" ] && return 0
  local i=0
  while [ "$i" -lt 125 ]; do
    if ! kill -0 "$p" 2>/dev/null; then
      return 0
    fi
    sleep 0.2
    i=$((i + 1))
  done
  return 0
}}

wait_pid "$HOST_PID"
wait_pid "$BRIDGE_PID"

BACKUP="${{TARGET}}.anm2-backup.$$"
rm -rf "$BACKUP"
if [ -e "$TARGET" ]; then
  mv "$TARGET" "$BACKUP"
fi

if mv "$STAGED" "$TARGET" 2>/dev/null || /usr/bin/ditto "$STAGED" "$TARGET"; then
  /usr/bin/xattr -dr com.apple.quarantine "$TARGET" 2>/dev/null || true
  rm -rf "$BACKUP"
  rm -rf "$STAGE_DIR"
  if [ "$RELAUNCH" = "1" ]; then
    /usr/bin/open -n "$TARGET"
  fi
  exit 0
else
  if [ -e "$BACKUP" ] && [ ! -e "$TARGET" ]; then
    mv "$BACKUP" "$TARGET" 2>/dev/null || true
  fi
  exit 1
fi
"""
    script_path.write_text(script_body, encoding="utf-8")
    os.chmod(script_path, 0o700)

    needs_admin = not os.access(str(target_app.parent), os.W_OK)
    if needs_admin:
        # Prompt macOS admin elevation once cleanly when updating inside /Applications
        helper_cmd = (
            f"nohup /bin/bash '{str(script_path)}' > '{str(log_path)}' 2>&1 </dev/null &"
        )
        osa_arg = f'do shell script "{helper_cmd}" with administrator privileges'
        subprocess.run(["/usr/bin/osascript", "-e", osa_arg], check=True)
    else:
        log_fh = open(log_path, "wb")
        try:
            subprocess.Popen(
                ["/bin/bash", str(script_path)],
                stdin=subprocess.DEVNULL,
                stdout=log_fh,
                stderr=subprocess.STDOUT,
                start_new_session=True,
                close_fds=True,
            )
        finally:
            log_fh.close()


def _ps_quote(s: str) -> str:
    return "'" + s.replace("'", "''") + "'"


def _launch_windows_update_helper(
    *,
    mode: str,
    stage_dir: Path,
    payload_path: Path,
    target_dir: Path,
    host_pid: int | None,
    bridge_pid: int | None,
    relaunch: bool,
) -> None:
    UPDATES_DIR.mkdir(parents=True, exist_ok=True)
    log_path = UPDATES_DIR / "last_update.log"
    ps_script = stage_dir / "apply_update.ps1"

    host_pid_val = int(host_pid) if host_pid and host_pid > 1 else 0
    bridge_pid_val = int(bridge_pid) if bridge_pid and bridge_pid > 1 else 0
    relaunch_ps = "$true" if relaunch else "$false"

    if mode == "windows_installed":
        apply_block = f"""
$SetupExe = {_ps_quote(str(payload_path))}
$pInst = Start-Process -FilePath $SetupExe -ArgumentList ("/S /D=" + $TargetDir) -Wait -PassThru
if ($pInst.ExitCode -ne 0) {{
    throw "Installer exited with code $($pInst.ExitCode)"
}}
"""
    else:
        apply_block = f"""
$StagedRoot = {_ps_quote(str(payload_path))}
& robocopy.exe $StagedRoot $TargetDir /MIR /R:10 /W:1 /NFL /NDL /NJH /NJS /NP | Out-Null
$rc = $LASTEXITCODE
if ($rc -ge 8) {{
    throw "robocopy failed with exit code $rc"
}}
"""

    script_text = f"""$ErrorActionPreference = "Stop"
$LogFile = {_ps_quote(str(log_path))}
$TargetDir = {_ps_quote(str(target_dir))}
$StageDir = {_ps_quote(str(stage_dir))}
$HostPid = {host_pid_val}
$BridgePid = {bridge_pid_val}
$DoRelaunch = {relaunch_ps}

function Write-Log($m) {{
    try {{ Add-Content -Path $LogFile -Value ("[" + (Get-Date -Format s) + "] " + $m) }} catch {{}}
}}

Write-Log "Starting Windows self-update ({mode}) -> $TargetDir"
foreach ($wp in @($HostPid, $BridgePid)) {{
    if ($wp -gt 1) {{
        for ($i = 0; $i -lt 125; $i++) {{
            if (-not (Get-Process -Id $wp -ErrorAction SilentlyContinue)) {{ break }}
            Start-Sleep -Milliseconds 200
        }}
    }}
}}
for ($i = 0; $i -lt 40; $i++) {{
    $stragglers = Get-CimInstance Win32_Process -Filter "Name='pythonw.exe' OR Name='python.exe' OR Name='Audio Note Monitor.exe'" -ErrorAction SilentlyContinue |
        Where-Object {{
            ($_.ExecutablePath -and $_.ExecutablePath.StartsWith($TargetDir, [System.StringComparison]::OrdinalIgnoreCase)) -or
            ($_.CommandLine -and $_.CommandLine.IndexOf($TargetDir, [System.StringComparison]::OrdinalIgnoreCase) -ge 0)
        }}
    if (-not $stragglers) {{ break }}
    Start-Sleep -Milliseconds 250
}}

{apply_block}
Write-Log "Applied update payload cleanly."

if ($DoRelaunch) {{
    $PyW = Join-Path $TargetDir "runtime\\pythonw.exe"
    $Entry = Join-Path $TargetDir "windows\\AudioNoteMonitor.pyw"
    if ((Test-Path $PyW) -and (Test-Path $Entry)) {{
        Start-Process -FilePath $PyW -ArgumentList ('"' + $Entry + '"') -WorkingDirectory $TargetDir
        Write-Log "Relaunched $PyW $Entry"
    }}
}}

Remove-Item -LiteralPath ('\\\\?\\' + $StageDir) -Recurse -Force -ErrorAction SilentlyContinue
if (Test-Path -LiteralPath $StageDir) {{
    Remove-Item -LiteralPath $StageDir -Recurse -Force -ErrorAction SilentlyContinue
}}
Write-Log "Completed."
"""
    ps_script.write_text(script_text, encoding="utf-8")

    creation_flags = (
        int(getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000))
        | int(getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200))
    )
    subprocess.Popen(
        [
            "powershell.exe",
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-WindowStyle",
            "Hidden",
            "-File",
            str(ps_script),
        ],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=creation_flags,
        close_fds=True,
    )


def install_app_update(
    status: AppUpdateStatus,
    *,
    progress_cb: Callable[[AppUpdateStatus], None] | None = None,
    cancel_event: threading.Event | None = None,
    host_pid: int | None = None,
    target_override: Path | str | None = None,
    relaunch: bool = True,
) -> AppUpdateStatus:
    """
    Download, SHA-256 verify, stage, and schedule atomic replacement + relaunch.
    Returns an `AppUpdateStatus` ending in `state='restarting'` on success.
    """
    def emit_progress(st: AppUpdateStatus) -> None:
        if progress_cb is not None:
            progress_cb(st)

    if not _INSTALL_LOCK.acquire(blocking=False):
        raise RuntimeError("An application update is already in progress.")

    stage_dir: Path | None = None
    try:
        install_mode, target_path, asset_name, can_auto = detect_install_context(target_override=target_override)
        if not can_auto or target_path is None:
            raise RuntimeError("Automatic installation is only supported inside a packaged macOS or Windows build.")
        if not status.asset_url or not status.checksum_url:
            raise RuntimeError("Release is missing installer or SHA256SUMS.txt asset.")

        UPDATES_DIR.mkdir(parents=True, exist_ok=True)
        stage_dir = Path(tempfile.mkdtemp(prefix="stage_", dir=str(UPDATES_DIR)))
        _cleanup_stale_stages(preserve_dir=stage_dir)

        st = AppUpdateStatus(**asdict(status))
        st.install_mode = install_mode
        st.can_auto_install = True
        st.should_prompt = False
        st.state = "downloading"
        st.progress = 2.0
        st.summary = f"Downloading v{st.latest_version}…"
        st.details = "Fetching SHA256SUMS.txt…"
        emit_progress(st)

        sums_text = _download_text(st.checksum_url)
        expected_sha = parse_sha256sums(sums_text, st.asset_name or asset_name)
        if not expected_sha:
            raise ValueError(f"SHA256SUMS.txt does not list {st.asset_name or asset_name}")

        pkg_dest = stage_dir / (st.asset_name or asset_name)

        def on_chunk(done: int, total: int) -> None:
            st.downloaded_bytes = done
            st.total_bytes = total
            if total > 0:
                st.progress = round(min(90.0, 4.0 + 86.0 * (done / float(total))), 1)
                mb_done = done / (1024 * 1024)
                mb_tot = total / (1024 * 1024)
                st.details = f"{mb_done:.1f} / {mb_tot:.1f} MB"
            emit_progress(st)

        _download_verified_file(
            st.asset_url,
            pkg_dest,
            expected_sha,
            expected_size=st.asset_size,
            progress_cb=on_chunk,
            cancel_event=cancel_event,
        )

        st.state = "verifying"
        st.progress = 93.0
        st.summary = f"Verifying v{st.latest_version}…"
        st.details = "SHA-256 verified."
        emit_progress(st)

        if host_pid is None:
            env_hp = (os.environ.get("ANM2_HOST_PID") or "").strip()
            if env_hp.isdigit():
                host_pid = int(env_hp)
        bridge_pid = os.getpid()

        if install_mode == "macos_app":
            staged_app = _stage_macos_app_from_dmg(pkg_dest, stage_dir / "staged")
            pkg_dest.unlink(missing_ok=True)
            st.state = "installing"
            st.progress = 98.0
            st.summary = f"Installing v{st.latest_version}…"
            st.details = "Restarting Audio Note Monitor to finish update…"
            emit_progress(st)
            _launch_macos_swap_helper(
                stage_dir=stage_dir,
                staged_app=staged_app,
                target_app=target_path,
                host_pid=host_pid,
                bridge_pid=bridge_pid,
                relaunch=relaunch,
            )
        elif install_mode == "windows_installed":
            with open(pkg_dest, "rb") as fh:
                if fh.read(2) != b"MZ":
                    raise ValueError("Downloaded Windows installer does not have a valid PE header.")
            st.state = "installing"
            st.progress = 98.0
            st.summary = f"Installing v{st.latest_version}…"
            st.details = "Restarting Audio Note Monitor to finish update…"
            emit_progress(st)
            _launch_windows_update_helper(
                mode="windows_installed",
                stage_dir=stage_dir,
                payload_path=pkg_dest,
                target_dir=target_path,
                host_pid=host_pid,
                bridge_pid=bridge_pid,
                relaunch=relaunch,
            )
        elif install_mode == "windows_portable":
            staged_root = _extract_portable_zip_safely(pkg_dest, stage_dir / "s")
            pkg_dest.unlink(missing_ok=True)
            st.state = "installing"
            st.progress = 98.0
            st.summary = f"Installing v{st.latest_version}…"
            st.details = "Restarting Audio Note Monitor to finish update…"
            emit_progress(st)
            _launch_windows_update_helper(
                mode="windows_portable",
                stage_dir=stage_dir,
                payload_path=staged_root,
                target_dir=target_path,
                host_pid=host_pid,
                bridge_pid=bridge_pid,
                relaunch=relaunch,
            )
        else:
            raise RuntimeError(f"Unsupported install mode: {install_mode}")

        st.state = "restarting"
        st.progress = 100.0
        st.summary = f"Updating to v{st.latest_version}…"
        st.details = "Closing app to complete installation and relaunch."
        emit_progress(st)
        return st
    except Exception as exc:
        if stage_dir is not None:
            _safe_rmtree_path(stage_dir)
        err_st = AppUpdateStatus(**asdict(status))
        err_st.state = "error"
        err_st.should_prompt = False
        err_st.progress = 0.0
        err_st.summary = "Update failed"
        err_st.details = str(exc)
        err_st.error = str(exc)
        emit_progress(err_st)
        return err_st
    finally:
        _INSTALL_LOCK.release()
