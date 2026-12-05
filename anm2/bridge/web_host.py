"""
Localhost HTTP + Server-Sent Events (SSE) host wrapping `BridgeServer` so
Windows 10/11 can render the nikdelvin/liquid-glass UI natively in Edge WebView2
(or Edge/Chrome app mode) with zero external web framework dependencies.
"""

from __future__ import annotations

import ctypes
import hmac
import html
import json
import logging
import mimetypes
import os
import queue
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import webbrowser
from ctypes import POINTER, Structure, byref, c_int, c_uint, c_void_p, c_wchar_p, sizeof
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from anm2.bridge.server import BridgeServer
from anm2.core.paths import APP_SUPPORT, PROJECT_ROOT, ensure_dirs

logger = logging.getLogger("anm2.web_host")


def _resolve_webui_dir() -> Path:
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        cand = Path(meipass) / "anm2" / "webui"
        if cand.is_dir():
            return cand
    return Path(__file__).resolve().parent.parent / "webui"


WEBUI_DIR = _resolve_webui_dir()


class _DevNullStream:
    def write(self, _text: str) -> int:
        return len(_text)

    def flush(self) -> None:
        return


class WebBridgeHub:
    """Thread-safe hub fanning out BridgeServer events to SSE HTTP subscribers."""

    MAX_SSE_SUBSCRIBERS = 32

    def __init__(self) -> None:
        self._sub_lock = threading.Lock()
        self._subscribers: list[queue.Queue[str]] = []
        self._ever_connected = False
        self._cmd_lock = threading.Lock()
        self._shutting_down = False
        self._exit_cancel = threading.Event()
        self._quit_cb = None
        self.auth_token = secrets.token_urlsafe(32)
        self.server = BridgeServer(_DevNullStream())
        self.server.emit = self._fanout_emit  # type: ignore[method-assign]

    def set_quit_callback(self, cb) -> None:
        self._quit_cb = cb

    @property
    def ever_connected(self) -> bool:
        with self._sub_lock:
            return self._ever_connected

    def active_subscriber_count(self) -> int:
        with self._sub_lock:
            return len(self._subscribers)

    def subscribe(self) -> queue.Queue[str] | None:
        q: queue.Queue[str] = queue.Queue(maxsize=256)
        with self._sub_lock:
            if len(self._subscribers) >= self.MAX_SSE_SUBSCRIBERS:
                return None
            self._subscribers.append(q)
            self._ever_connected = True
        return q

    def unsubscribe(self, q: queue.Queue[str]) -> None:
        with self._sub_lock:
            try:
                self._subscribers.remove(q)
            except ValueError:
                pass

    def _fanout_emit(self, payload: dict[str, Any]) -> None:
        if self._shutting_down and payload.get("event") != "bye":
            return
        line = json.dumps(payload, allow_nan=False, separators=(",", ":"))
        is_tick = payload.get("event") in ("live_tick", "live_playhead", "offline_playhead")
        with self._sub_lock:
            subs = list(self._subscribers)
        for q in subs:
            try:
                q.put_nowait(line)
            except queue.Full:
                if is_tick:
                    try:
                        q.get_nowait()
                        q.put_nowait(line)
                    except Exception:
                        pass

        if payload.get("event") == "app_update_ready_to_restart" and self._quit_cb is not None:
            def _restart_exit() -> None:
                if self._exit_cancel.wait(0.35):
                    return
                cb = self._quit_cb
                if cb is not None:
                    try:
                        cb()
                    except Exception:
                        pass
                if self._exit_cancel.wait(2.5) or self._shutting_down:
                    return
                try:
                    self.shutdown()
                except Exception:
                    pass
                os._exit(0)

            threading.Thread(target=_restart_exit, name="anm2-update-exit", daemon=True).start()

    def dispatch(self, cmd: dict[str, Any]) -> None:
        with self._cmd_lock:
            self.server.handle_command(cmd)

    def shutdown(self) -> None:
        if self._shutting_down:
            return
        self._shutting_down = True
        self._exit_cancel.set()
        try:
            self.server.shutdown()
        except Exception:
            pass
        with self._sub_lock:
            subs = list(self._subscribers)
        for q in subs:
            try:
                q.put_nowait("")
            except queue.Full:
                pass


def _pick_local_file_win32(kind: str = "audio") -> str:
    """Native Windows Explorer GetOpenFileNameW via comdlg32 (zero tkinter dependency)."""
    class OPENFILENAMEW(Structure):
        _fields_ = [
            ("lStructSize", c_uint),
            ("hwndOwner", c_void_p),
            ("hInstance", c_void_p),
            ("lpstrFilter", c_wchar_p),
            ("lpstrCustomFilter", c_wchar_p),
            ("nMaxCustFilter", c_uint),
            ("nFilterIndex", c_uint),
            ("lpstrFile", c_void_p),
            ("nMaxFile", c_uint),
            ("lpstrFileTitle", c_void_p),
            ("nMaxFileTitle", c_uint),
            ("lpstrInitialDir", c_wchar_p),
            ("lpstrTitle", c_wchar_p),
            ("Flags", c_uint),
            ("nFileOffset", ctypes.c_ushort),
            ("nFileExtension", ctypes.c_ushort),
            ("lpstrDefExt", c_wchar_p),
            ("lCustData", c_void_p),
            ("lpfnHook", c_void_p),
            ("lpTemplateName", c_wchar_p),
            ("pvReserved", c_void_p),
            ("dwReserved", c_uint),
            ("FlagsEx", c_uint),
        ]

    buf = ctypes.create_unicode_buffer(4096)
    ofn = OPENFILENAMEW()
    ofn.lStructSize = sizeof(OPENFILENAMEW)
    ofn.lpstrFile = ctypes.addressof(buf)
    ofn.nMaxFile = len(buf)
    if kind == "cookies":
        ofn.lpstrTitle = "Select cookies.txt"
        ofn.lpstrFilter = "Cookies (*.txt)\0*.txt\0All Files (*.*)\0*.*\0\0"
    else:
        ofn.lpstrTitle = "Open Audio File for Song Studio"
        ofn.lpstrFilter = "Audio Files\0*.wav;*.mp3;*.m4a;*.flac;*.ogg;*.aac;*.opus;*.webm\0All Files (*.*)\0*.*\0\0"
    ofn.nFilterIndex = 1
    ofn.Flags = 0x00080000 | 0x00001000 | 0x00000800  # OFN_EXPLORER | OFN_FILEMUSTEXIST | OFN_PATHMUSTEXIST
    comdlg32 = ctypes.windll.comdlg32  # type: ignore[attr-defined]
    ok = comdlg32.GetOpenFileNameW(byref(ofn))
    return str(buf.value or "") if ok else ""


def _apply_windows_dwm_to_title(title: str) -> None:
    """Apply Windows 11 Immersive Dark Titlebar, rounded corners, Acrylic, and taskbar icon to the WebView2 HWND."""
    if sys.platform != "win32":
        return
    try:
        user32 = ctypes.windll.user32  # type: ignore[attr-defined]
        dwmapi = ctypes.windll.dwmapi  # type: ignore[attr-defined]
        hwnd = user32.FindWindowW(None, title)
        if not hwnd:
            return
        dark = c_int(1)
        dwmapi.DwmSetWindowAttribute(c_void_p(hwnd), c_int(20), byref(dark), c_int(sizeof(dark)))
        corner = c_int(2)  # DWMWCP_ROUND
        dwmapi.DwmSetWindowAttribute(c_void_p(hwnd), c_int(33), byref(corner), c_int(sizeof(corner)))
        backdrop = c_int(3)  # DWMSBT_TRANSIENTWINDOW (Acrylic)
        dwmapi.DwmSetWindowAttribute(c_void_p(hwnd), c_int(38), byref(backdrop), c_int(sizeof(backdrop)))

        # Set WM_SETICON (ICON_SMALL=0, ICON_BIG=1) from AppIcon.ico if available
        for ico_rel in ("windows/AppIcon.ico", "AppIcon.ico"):
            ico_path = PROJECT_ROOT / ico_rel
            if ico_path.is_file():
                IMAGE_ICON = 1
                LR_LOADFROMFILE = 0x0010
                LR_DEFAULTSIZE = 0x0040
                h_icon_big = user32.LoadImageW(
                    None, str(ico_path), IMAGE_ICON, 48, 48, LR_LOADFROMFILE | LR_DEFAULTSIZE
                )
                h_icon_small = user32.LoadImageW(
                    None, str(ico_path), IMAGE_ICON, 16, 16, LR_LOADFROMFILE | LR_DEFAULTSIZE
                )
                WM_SETICON = 0x0080
                if h_icon_big:
                    user32.SendMessageW(c_void_p(hwnd), WM_SETICON, 1, c_void_p(h_icon_big))
                if h_icon_small:
                    user32.SendMessageW(c_void_p(hwnd), WM_SETICON, 0, c_void_p(h_icon_small))
                break
    except Exception:
        pass


def _pick_local_file(kind: str = "audio") -> str:
    """Open native OS file dialog safely."""
    if sys.platform == "win32":
        try:
            return _pick_local_file_win32(kind)
        except Exception as e:
            logger.warning("Win32 GetOpenFileNameW failed (%s); falling back to tkinter", e)
    try:
        import tkinter as tk
        from tkinter import filedialog

        root = tk.Tk()
        root.withdraw()
        try:
            root.attributes("-topmost", True)
        except Exception:
            pass
        if kind == "cookies":
            path = filedialog.askopenfilename(
                title="Select cookies.txt",
                filetypes=[("Cookies file", "*.txt"), ("All files", "*.*")],
            )
        else:
            path = filedialog.askopenfilename(
                title="Open Audio File for Song Studio",
                filetypes=[
                    ("Audio files", "*.wav *.mp3 *.m4a *.flac *.ogg *.aac *.opus *.webm"),
                    ("All files", "*.*"),
                ],
            )
        root.destroy()
        return str(path or "")
    except Exception as e:
        logger.warning("Native file dialog failed: %s", e)
        return ""


def _reveal_app_support() -> bool:
    ensure_dirs()
    try:
        if sys.platform == "win32":
            os.startfile(str(APP_SUPPORT))  # type: ignore[attr-defined]
            return True
        if sys.platform == "darwin":
            subprocess.Popen(["open", str(APP_SUPPORT)])
            return True
        subprocess.Popen(["xdg-open", str(APP_SUPPORT)])
        return True
    except Exception as e:
        logger.warning("Failed opening App Support directory: %s", e)
        return False


def start_webui_server(
    hub: WebBridgeHub | None = None,
    *,
    webui_dir: Path | None = None,
    host: str = "127.0.0.1",
    port: int = 0,
) -> tuple[ThreadingHTTPServer, WebBridgeHub, int]:
    """Start daemonized loopback HTTP/SSE server and return (httpd, hub, port)."""
    active_hub = hub or WebBridgeHub()
    static_root = (webui_dir or WEBUI_DIR).resolve()
    max_json_body_bytes = 1_048_576
    csp_policy = (
        "default-src 'self'; "
        "script-src 'self'; "
        "style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data:; "
        "connect-src 'self'; "
        "object-src 'none'; "
        "base-uri 'none'; "
        "frame-ancestors 'none'"
    )

    class _PayloadTooLargeError(Exception):
        pass

    class _InvalidBodyError(Exception):
        pass

    class _Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        bound_port_box: list[int] = [0]

        def setup(self) -> None:
            super().setup()
            try:
                self.request.settimeout(15.0)
            except Exception:
                pass

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            logger.debug("webui http: " + format, *args)

        def _send_security_headers(self, *, is_html: bool = False) -> None:
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Vary", "Sec-Fetch-Dest, Sec-Fetch-Mode, Sec-Fetch-Site")
            if is_html:
                self.send_header("Content-Security-Policy", csp_policy)

        def _allowed_hosts_and_origins(self) -> tuple[set[str], set[str]]:
            p = self.bound_port_box[0]
            hosts = {f"127.0.0.1:{p}", f"localhost:{p}", "127.0.0.1", "localhost"}
            origins = {f"http://127.0.0.1:{p}", f"http://localhost:{p}"}
            return hosts, origins

        def _check_loopback_origin_and_host(self) -> bool:
            hosts, origins = self._allowed_hosts_and_origins()
            req_host = (self.headers.get("Host") or "").strip().lower()
            if not req_host or req_host not in hosts:
                self._send_json(HTTPStatus.FORBIDDEN, {"ok": False, "error": "Invalid Host header"})
                return False
            origin = (self.headers.get("Origin") or "").strip().lower()
            if origin and origin not in origins:
                self._send_json(HTTPStatus.FORBIDDEN, {"ok": False, "error": "Cross-origin request rejected"})
                return False
            fetch_site = (self.headers.get("Sec-Fetch-Site") or "").strip().lower()
            if fetch_site and fetch_site not in ("same-origin", "none"):
                self._send_json(HTTPStatus.FORBIDDEN, {"ok": False, "error": "Cross-site fetch rejected"})
                return False
            return True

        def _check_api_auth(self) -> bool:
            if not self._check_loopback_origin_and_host():
                return False
            expected = active_hub.auth_token
            hdr_token = (self.headers.get("X-ANM2-Token") or "").strip()
            if hdr_token and hmac.compare_digest(hdr_token, expected):
                return True
            cookie_hdr = self.headers.get("Cookie") or ""
            if cookie_hdr:
                jar = SimpleCookie()
                try:
                    jar.load(cookie_hdr)
                except Exception:
                    jar = SimpleCookie()
                morsel = jar.get("anm2_session")
                if morsel is not None and hmac.compare_digest(morsel.value, expected):
                    return True
            self._send_json(HTTPStatus.FORBIDDEN, {"ok": False, "error": "Missing or invalid session token"})
            return False

        def _send_json(self, code: int, obj: Any) -> None:
            body = json.dumps(obj, allow_nan=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self._send_security_headers()
            self.end_headers()
            self.wfile.write(body)

        def _read_json_body(self) -> dict[str, Any]:
            raw_len = (self.headers.get("Content-Length") or "0").strip()
            try:
                length = int(raw_len)
            except ValueError as exc:
                raise _InvalidBodyError("Invalid Content-Length") from exc
            if length < 0:
                raise _InvalidBodyError("Negative Content-Length")
            if length > max_json_body_bytes:
                raise _PayloadTooLargeError(f"Request body exceeds {max_json_body_bytes} bytes")
            raw = self.rfile.read(length) if length > 0 else b"{}"
            try:
                parsed = json.loads(raw.decode("utf-8") or "{}")
            except Exception as exc:
                raise _InvalidBodyError("Malformed JSON payload") from exc
            return parsed if isinstance(parsed, dict) else {}

        def do_GET(self) -> None:  # noqa: N802
            if not self._check_loopback_origin_and_host():
                return
            parsed = urlparse(self.path)
            rel = parsed.path

            if rel == "/api/events":
                if not self._check_api_auth():
                    return
                sub = active_hub.subscribe()
                if sub is None:
                    self._send_json(HTTPStatus.SERVICE_UNAVAILABLE, {"ok": False, "error": "Too many SSE clients"})
                    return
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Connection", "keep-alive")
                self._send_security_headers()
                self.end_headers()

                try:
                    self.wfile.write(b": connected\n\n")
                    self.wfile.flush()
                    while not active_hub._shutting_down:
                        try:
                            frame = sub.get(timeout=15.0)
                            if not frame:
                                break
                            msg = f"data: {frame}\n\n".encode("utf-8")
                        except queue.Empty:
                            msg = b": keepalive\n\n"
                        self.wfile.write(msg)
                        self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                    pass
                finally:
                    active_hub.unsubscribe(sub)
                return

            is_root = rel == "/" or rel == ""
            if is_root:
                rel = "index.html"
            else:
                rel = rel.lstrip("/")
                if rel.startswith("assets/"):
                    rel = rel[len("assets/"):]

            target = (static_root / rel).resolve()
            if not target.is_relative_to(static_root) or not target.is_file():
                self.send_error(HTTPStatus.NOT_FOUND, "Not found")
                return

            ctype, _ = mimetypes.guess_type(str(target))
            if target.suffix == ".js":
                ctype = "application/javascript; charset=utf-8"
            elif target.suffix == ".css":
                ctype = "text/css; charset=utf-8"
            elif target.suffix == ".html":
                ctype = "text/html; charset=utf-8"
            data = target.read_bytes()
            is_html = target.suffix == ".html"
            if is_html:
                token_meta = f'<meta name="anm2-token" content="{html.escape(active_hub.auth_token, quote=True)}" />'
                text = data.decode("utf-8", errors="replace")
                if "</head>" in text:
                    text = text.replace("</head>", f"  {token_meta}\n</head>", 1)
                data = text.encode("utf-8")

            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", ctype or "application/octet-stream")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            if is_root or is_html:
                self.send_header(
                    "Set-Cookie",
                    f"anm2_session={active_hub.auth_token}; HttpOnly; SameSite=Strict; Path=/",
                )
            self._send_security_headers(is_html=is_html)
            self.end_headers()
            self.wfile.write(data)

        def do_POST(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            rel = parsed.path

            if rel == "/api/ping":
                if not self._check_loopback_origin_and_host():
                    return
                self._send_json(HTTPStatus.OK, {"ok": True, "app": "Audio Note Monitor"})
                return

            if not self._check_api_auth():
                return

            try:
                if rel == "/api/pick_file":
                    body = self._read_json_body()
                    chosen = _pick_local_file(str(body.get("kind") or "audio"))
                    self._send_json(HTTPStatus.OK, {"path": chosen})
                    return

                if rel == "/api/reveal_app_support":
                    ok = _reveal_app_support()
                    self._send_json(HTTPStatus.OK, {"ok": ok})
                    return

                if rel == "/api/cmd":
                    try:
                        cmd = self._read_json_body()
                        active_hub.dispatch(cmd)
                        self._send_json(HTTPStatus.OK, {"ok": True})
                    except (_PayloadTooLargeError, _InvalidBodyError):
                        raise
                    except Exception as e:
                        logger.exception("WebUI command failed")
                        self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(e)})
                    return
            except _PayloadTooLargeError as e:
                self._send_json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"ok": False, "error": str(e)})
                return
            except _InvalidBodyError as e:
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(e)})
                return

            self.send_error(HTTPStatus.NOT_FOUND, "Not found")

    class _ReusableThreadingHTTPServer(ThreadingHTTPServer):
        daemon_threads = True
        allow_reuse_address = True

    httpd = _ReusableThreadingHTTPServer((host, port), _Handler)
    bound_port = int(httpd.server_address[1])
    _Handler.bound_port_box[0] = bound_port
    th = threading.Thread(target=httpd.serve_forever, name="anm2-webui-http", daemon=True)
    th.start()
    return httpd, active_hub, bound_port


def _find_chromium_app_browser() -> str | None:
    """Locate Edge or Chrome binary for standalone Chromium --app window hosting."""
    candidates: list[str] = []
    if sys.platform == "win32":
        prog = os.environ.get("ProgramFiles", r"C:\Program Files")
        prog86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
        local = os.environ.get("LOCALAPPDATA", "")
        candidates.extend(
            [
                rf"{prog86}\Microsoft\Edge\Application\msedge.exe",
                rf"{prog}\Microsoft\Edge\Application\msedge.exe",
                rf"{local}\Microsoft\Edge\Application\msedge.exe",
                rf"{prog}\Google\Chrome\Application\chrome.exe",
                rf"{prog86}\Google\Chrome\Application\chrome.exe",
                rf"{local}\Google\Chrome\Application\chrome.exe",
            ]
        )
    elif sys.platform == "darwin":
        candidates.extend(
            [
                "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
                "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            ]
        )

    for p in candidates:
        if p and os.path.isfile(p):
            return p
    for cmd_name in ("msedge", "google-chrome", "chromium"):
        found = shutil.which(cmd_name)
        if found:
            return found
    return None


def _wait_for_sse_session(
    hub: WebBridgeHub,
    *,
    connect_timeout_s: float = 6.0,
    idle_grace_s: float = 4.0,
) -> bool:
    """Wait for an external browser/handoff SSE session to connect and disconnect cleanly."""
    deadline = time.monotonic() + connect_timeout_s
    while not hub.ever_connected and time.monotonic() < deadline:
        time.sleep(0.1)
    if not hub.ever_connected:
        return False

    zero_since: float | None = None
    while True:
        if hub.active_subscriber_count() > 0:
            zero_since = None
        else:
            if zero_since is None:
                zero_since = time.monotonic()
            elif (time.monotonic() - zero_since) >= idle_grace_s:
                return True
        time.sleep(0.2)


def launch_windows_webui() -> bool:
    """
    Launch Audio Note Monitor V2's nikdelvin/liquid-glass UI in:
      Tier 1: native pywebview (Edge WebView2)
      Tier 2: Edge/Chrome standalone --app window (handles Startup Boost handoff)
      Tier 3: default Windows browser fallback
    Keeps the local HTTP/SSE server alive across fallbacks. Returns False only if
    WEBUI assets are missing or all web tiers fail (allowing PyQt6 fallback).
    """
    if not (WEBUI_DIR / "index.html").is_file():
        return False

    httpd, hub, port = start_webui_server()
    url = f"http://127.0.0.1:{port}/"
    port_file = (os.environ.get("ANM2_WEBUI_PORT_FILE") or "").strip()
    if port_file:
        try:
            pf_path = Path(port_file)
            pf_path.parent.mkdir(parents=True, exist_ok=True)
            tmp_path = pf_path.with_suffix(".tmp")
            tmp_path.write_text(f"{url}\n", encoding="utf-8")
            os.replace(tmp_path, pf_path)
        except Exception as e:
            logger.warning("Failed writing ANM2_WEBUI_PORT_FILE=%s: %s", port_file, e)

    engine_pref = (os.environ.get("ANM2_WEBUI_ENGINE") or "").strip().lower()

    try:
        # Tier 1: pywebview (Edge WebView2 on Windows)
        if engine_pref not in ("edge", "chrome", "chromium", "browser"):
            try:
                import webview  # type: ignore[import-not-found]
            except Exception as e:
                logger.warning("pywebview import unavailable (%s); trying Chromium app mode", e)
                webview = None

            if webview is not None:
                try:
                    win = webview.create_window(
                        "Audio Note Monitor",
                        url,
                        width=1280,
                        height=840,
                        min_size=(960, 660),
                        background_color="#09070D",
                    )
                    if sys.platform == "win32":
                        try:
                            win.events.shown += lambda: _apply_windows_dwm_to_title("Audio Note Monitor")
                        except Exception:
                            pass
                    hub.set_quit_callback(win.destroy)
                    gui_backend = "edgechromium" if sys.platform == "win32" else None
                    webview.start(gui=gui_backend)
                    return True
                except Exception as e:
                    logger.warning(
                        "pywebview launch failed (%s); falling back to Chromium app mode",
                        e,
                        exc_info=True,
                    )

        # Tier 2: Microsoft Edge / Chrome standalone --app window
        if engine_pref != "browser":
            browser_exe = _find_chromium_app_browser()
            if browser_exe is not None:
                profile_dir = tempfile.mkdtemp(prefix="anm2_edge_app_")
                try:
                    t0 = time.monotonic()
                    proc = subprocess.Popen(
                        [
                            browser_exe,
                            f"--app={url}",
                            "--window-size=1280,840",
                            "--new-window",
                            "--disable-background-mode",
                            f"--user-data-dir={profile_dir}",
                            "--no-first-run",
                            "--no-default-browser-check",
                            "--disable-features=TranslateUI",
                        ]
                    )
                    hub.set_quit_callback(getattr(proc, "terminate", None))
                    rc = proc.wait()
                    elapsed = time.monotonic() - t0
                    if elapsed < 2.5:
                        # Edge/Chrome may hand off the window to a pre-warmed Startup Boost process.
                        _wait_for_sse_session(hub, connect_timeout_s=6.0, idle_grace_s=4.0)
                    if rc == 0 or hub.ever_connected:
                        return True
                    logger.warning("Chromium --app exited with code %s and no SSE connection", rc)
                except Exception as e:
                    logger.warning("Chromium app-mode launch failed (%s); trying default browser", e, exc_info=True)
                finally:
                    shutil.rmtree(profile_dir, ignore_errors=True)

        # Tier 3: Default Windows browser fallback
        if sys.platform == "win32" or engine_pref == "browser":
            try:
                hub.set_quit_callback(hub.shutdown)
                if webbrowser.open(url):
                    if _wait_for_sse_session(hub, connect_timeout_s=15.0, idle_grace_s=8.0):
                        return True
            except Exception as e:
                logger.warning("Default browser fallback failed (%s)", e, exc_info=True)

        return False
    finally:
        hub.shutdown()
        httpd.shutdown()
        httpd.server_close()
