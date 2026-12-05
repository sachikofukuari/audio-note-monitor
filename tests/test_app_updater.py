from __future__ import annotations

import hashlib
import http.cookiejar
import http.server
import io
import json
import os
import re
import socketserver
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from unittest import mock

from anm2.core import app_updater
from anm2.core.app_updater import (
    CHECKSUM_ASSET,
    MACOS_ASSET,
    WIN_PORTABLE_ASSET,
    WIN_SETUP_ASSET,
    AppUpdateStatus,
    _extract_portable_zip_safely,
    _is_version_newer,
    _SafeRedirectHandler,
    check_for_app_update,
    clean_release_notes,
    detect_install_context,
    install_app_update,
    parse_sha256sums,
    skip_app_update_version,
    validate_update_url,
)


class _FakeReleaseServer:
    def __init__(self, handler_cls) -> None:
        class _Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
            daemon_threads = True
            allow_reuse_address = True

        self.httpd = _Server(("127.0.0.1", 0), handler_cls)
        self.port = int(self.httpd.server_address[1])
        self.base_url = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()


class AppUpdaterTests(unittest.TestCase):
    def test_version_notes_and_checksum_helpers(self) -> None:
        self.assertTrue(_is_version_newer("v1.1.0", "1.0.0"))
        self.assertTrue(_is_version_newer("1.2.0", "1.1.0"))
        self.assertFalse(_is_version_newer("v1.1.0", "1.1.0"))
        self.assertFalse(_is_version_newer("1.0.9", "1.1.0"))

        raw_notes = (
            "## What's New\n"
            "- Improved octave stability\n"
            "- Faster Song Studio separation\n\n"
            "## Downloads\n"
            "| Platform | File |\n|---|---|\n| macOS | .dmg |\n\n"
            "## SHA-256 Checksums\n"
            "```text\nabcd Audio-Note-Monitor-macOS.dmg\n```\n"
        )
        cleaned = clean_release_notes(raw_notes)
        self.assertIn("Improved octave stability", cleaned)
        self.assertNotIn("SHA-256", cleaned)
        self.assertNotIn("| macOS |", cleaned)

        digest = "a" * 64
        digest2 = "b" * 64
        sums = f"{digest}  {MACOS_ASSET}\n{digest2} *{WIN_SETUP_ASSET}\n"
        self.assertEqual(parse_sha256sums(sums, MACOS_ASSET), digest)
        self.assertEqual(parse_sha256sums(sums, WIN_SETUP_ASSET), digest2)
        self.assertIsNone(parse_sha256sums(sums, WIN_PORTABLE_ASSET))

    def test_strict_url_and_redirect_validation(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("ANM2_UPDATE_TEST_BASE_URL", None)
            self.assertEqual(
                validate_update_url("https://api.github.com/repos/sachikofukuari/audio-note-monitor/releases/latest"),
                "https://api.github.com/repos/sachikofukuari/audio-note-monitor/releases/latest",
            )
            self.assertEqual(
                validate_update_url("https://objects.githubusercontent.com/github-production-release-asset/foo"),
                "https://objects.githubusercontent.com/github-production-release-asset/foo",
            )
            with self.assertRaises(ValueError):
                validate_update_url("http://github.com/sachikofukuari/audio-note-monitor/releases")
            with self.assertRaises(ValueError):
                validate_update_url("https://evil.example.com/Audio-Note-Monitor-macOS.dmg")
            with self.assertRaises(ValueError):
                validate_update_url("http://127.0.0.1:8000/releases/latest")

        with mock.patch.dict(os.environ, {"ANM2_UPDATE_TEST_BASE_URL": "http://127.0.0.1:19999"}):
            self.assertEqual(
                validate_update_url("http://127.0.0.1:19999/releases/latest"),
                "http://127.0.0.1:19999/releases/latest",
            )
            with self.assertRaises(ValueError):
                validate_update_url("http://127.0.0.1:19999.evil.com/releases/latest")

        # Redirect to an untrusted host must be blocked before opening
        class _RedirectHandler(http.server.BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                self.send_response(302)
                self.send_header("Location", "https://evil.example.com/malware.dmg")
                self.end_headers()

            def log_message(self, *args) -> None:
                return

        srv = _FakeReleaseServer(_RedirectHandler)
        try:
            with mock.patch.dict(os.environ, {"ANM2_UPDATE_TEST_BASE_URL": srv.base_url}):
                opener = app_updater._build_opener()
                with self.assertRaises(ValueError):
                    opener.open(f"{srv.base_url}/releases/latest", timeout=5)
        finally:
            srv.close()

    def test_detect_install_context(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fake_app = root / "Audio Note Monitor.app"
            (fake_app / "Contents").mkdir(parents=True)
            (fake_app / "Contents" / "Info.plist").write_text("<plist/>", encoding="utf-8")
            mode, target, asset, can_auto = detect_install_context(
                platform_name="darwin", target_override=fake_app
            )
            self.assertEqual(mode, "macos_app")
            self.assertEqual(target, fake_app.resolve())
            self.assertEqual(asset, MACOS_ASSET)
            self.assertTrue(can_auto)

            mode_ro, _, _, can_ro = detect_install_context(
                platform_name="darwin", target_override="/Volumes/Audio Note Monitor/Audio Note Monitor.app"
            )
            # /Volumes path only triggers if Info.plist exists; when source fallback, still returns False
            self.assertFalse(can_ro)
            self.assertIn(mode_ro, ("macos_readonly_dmg", "source"))

            win_inst = root / "win_inst"
            (win_inst / "runtime").mkdir(parents=True)
            (win_inst / "runtime" / "pythonw.exe").write_bytes(b"MZ")
            (win_inst / "Uninstall.exe").write_bytes(b"MZ")
            m_wi, _, a_wi, c_wi = detect_install_context(platform_name="win32", target_override=win_inst)
            self.assertEqual(m_wi, "windows_installed")
            self.assertEqual(a_wi, WIN_SETUP_ASSET)
            self.assertTrue(c_wi)

            win_port = root / "win_port"
            (win_port / "runtime").mkdir(parents=True)
            (win_port / "windows").mkdir(parents=True)
            (win_port / "runtime" / "pythonw.exe").write_bytes(b"MZ")
            (win_port / "windows" / "AudioNoteMonitor.pyw").write_text("# ok", encoding="utf-8")
            m_wp, _, a_wp, c_wp = detect_install_context(platform_name="win32", target_override=win_port)
            self.assertEqual(m_wp, "windows_portable")
            self.assertEqual(a_wp, WIN_PORTABLE_ASSET)
            self.assertTrue(c_wp)

    def test_release_check_prompt_skip_and_offline(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            prefs_store: dict[str, object] = {
                "auto_check_app_updates": True,
                "skipped_app_update_version": "",
            }
            fake_app = tmp_dir / "Audio Note Monitor.app"
            (fake_app / "Contents").mkdir(parents=True)
            (fake_app / "Contents" / "Info.plist").write_text("<plist/>", encoding="utf-8")

            payload = b"dummy-dmg-payload"
            sha = hashlib.sha256(payload).hexdigest()

            class _Handler(http.server.BaseHTTPRequestHandler):
                def do_GET(self) -> None:
                    if self.path == "/releases/latest":
                        body = json.dumps(
                            {
                                "tag_name": "v1.1.0",
                                "name": "Audio Note Monitor v1.1.0",
                                "body": "- Improved pitch stability\n",
                                "html_url": f"{srv.base_url}/tag/v1.1.0",
                                "draft": False,
                                "prerelease": False,
                                "assets": [
                                    {
                                        "name": MACOS_ASSET,
                                        "browser_download_url": f"{srv.base_url}/{MACOS_ASSET}",
                                        "size": len(payload),
                                    },
                                    {
                                        "name": CHECKSUM_ASSET,
                                        "browser_download_url": f"{srv.base_url}/{CHECKSUM_ASSET}",
                                        "size": 120,
                                    },
                                ],
                            }
                        ).encode("utf-8")
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)
                        return
                    self.send_error(404)

                def log_message(self, *args) -> None:
                    return

            srv = _FakeReleaseServer(_Handler)
            try:
                with (
                    mock.patch.dict(os.environ, {"ANM2_UPDATE_TEST_BASE_URL": srv.base_url}),
                    mock.patch.object(app_updater, "UPDATES_DIR", tmp_dir / "updates"),
                    mock.patch.object(app_updater, "load_prefs", side_effect=lambda: dict(prefs_store)),
                    mock.patch.object(app_updater, "save_prefs", side_effect=lambda p: prefs_store.update(p)),
                ):
                    st = check_for_app_update(
                        force=False,
                        allow_prompt=True,
                        current_version="1.0.0",
                        target_override=fake_app,
                    )
                    self.assertEqual(st.state, "update_available")
                    self.assertEqual(st.latest_version, "1.1.0")
                    self.assertTrue(st.should_prompt)

                    skip_app_update_version("1.1.0")
                    st2 = check_for_app_update(
                        force=False,
                        allow_prompt=True,
                        current_version="1.0.0",
                        target_override=fake_app,
                    )
                    self.assertEqual(st2.state, "update_available")
                    self.assertFalse(st2.should_prompt)

                    st_force = check_for_app_update(
                        force=True,
                        allow_prompt=True,
                        current_version="1.0.0",
                        target_override=fake_app,
                    )
                    self.assertTrue(st_force.should_prompt)

                    st_same = check_for_app_update(
                        force=True,
                        allow_prompt=True,
                        current_version="1.1.0",
                        target_override=fake_app,
                    )
                    self.assertEqual(st_same.state, "up_to_date")
                    self.assertFalse(st_same.should_prompt)
            finally:
                srv.close()

            with mock.patch.object(
                app_updater,
                "_fetch_latest_release_payload",
                side_effect=urllib.error.URLError("offline"),
            ), mock.patch.object(app_updater, "load_prefs", return_value={"auto_check_app_updates": True}):
                st_off = check_for_app_update(force=True, current_version="1.0.0")
                self.assertEqual(st_off.state, "offline")
                self.assertFalse(st_off.should_prompt)

    def test_etag_304_and_403_redirect_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            with mock.patch.object(app_updater, "UPDATES_DIR", tmp_dir / "updates"):
                app_updater._save_release_cache(
                    {"etag": '"abc123"', "payload": {"tag_name": "v1.1.0", "assets": []}}
                )

                class _FakeOpener:
                    def open(self, req, timeout=8.0):
                        raise urllib.error.HTTPError(req.full_url, 304, "Not Modified", {}, None)

                with mock.patch.dict(os.environ, {}, clear=False):
                    os.environ.pop("ANM2_UPDATE_TEST_BASE_URL", None)
                    with mock.patch.object(app_updater, "_build_opener", return_value=_FakeOpener()):
                        payload = app_updater._fetch_latest_release_payload()
                        self.assertEqual(payload["tag_name"], "v1.1.0")

                    class _RateLimitedOpener:
                        def open(self, req, timeout=8.0):
                            if "api.github.com" in req.full_url:
                                raise urllib.error.HTTPError(req.full_url, 403, "rate limit", {}, None)

                            class _Resp:
                                def __enter__(self_r):
                                    return self_r

                                def __exit__(self_r, *a):
                                    return False

                                def geturl(self_r):
                                    return "https://github.com/sachikofukuari/audio-note-monitor/releases/tag/v1.1.0"

                            return _Resp()

                    with mock.patch.object(app_updater, "_build_opener", return_value=_RateLimitedOpener()):
                        fb = app_updater._fetch_latest_release_payload()
                        self.assertEqual(fb["tag_name"], "v1.1.0")
                        names = {a["name"] for a in fb["assets"]}
                        self.assertIn(CHECKSUM_ASSET, names)
                        self.assertIn(MACOS_ASSET, names)

    def test_tampered_checksum_and_cancel_abort(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            fake_app = tmp_dir / "Audio Note Monitor.app"
            (fake_app / "Contents").mkdir(parents=True)
            (fake_app / "Contents" / "Info.plist").write_text("<plist/>", encoding="utf-8")

            good_bytes = b"A" * (600 * 1024)
            wrong_sha = "0" * 64
            right_sha = hashlib.sha256(good_bytes).hexdigest()
            use_wrong_sha = [True]

            class _Handler(http.server.BaseHTTPRequestHandler):
                def do_GET(self) -> None:
                    if self.path == f"/{CHECKSUM_ASSET}":
                        digest = wrong_sha if use_wrong_sha[0] else right_sha
                        body = f"{digest}  {MACOS_ASSET}\n".encode("utf-8")
                        self.send_response(200)
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)
                        return
                    if self.path == f"/{MACOS_ASSET}":
                        self.send_response(200)
                        self.send_header("Content-Length", str(len(good_bytes)))
                        self.end_headers()
                        self.wfile.write(good_bytes)
                        return
                    self.send_error(404)

                def log_message(self, *args) -> None:
                    return

            srv = _FakeReleaseServer(_Handler)
            try:
                status = AppUpdateStatus(
                    state="update_available",
                    current_version="1.0.0",
                    latest_version="1.1.0",
                    asset_name=MACOS_ASSET,
                    asset_url=f"{srv.base_url}/{MACOS_ASSET}",
                    asset_size=len(good_bytes),
                    checksum_url=f"{srv.base_url}/{CHECKSUM_ASSET}",
                    install_mode="macos_app",
                    can_auto_install=True,
                    should_prompt=True,
                )
                updates_dir = tmp_dir / "updates"
                with (
                    mock.patch.dict(os.environ, {"ANM2_UPDATE_TEST_BASE_URL": srv.base_url}),
                    mock.patch.object(app_updater, "UPDATES_DIR", updates_dir),
                ):
                    res_bad = install_app_update(status, target_override=fake_app, relaunch=False)
                    self.assertEqual(res_bad.state, "error")
                    self.assertIn("SHA-256 verification failed", res_bad.error)
                    self.assertEqual(list(updates_dir.glob("stage_*")), [])

                    use_wrong_sha[0] = False
                    cancel_ev = threading.Event()
                    seen_states: list[str] = []

                    def on_prog(st: AppUpdateStatus) -> None:
                        seen_states.append(st.state)
                        if st.downloaded_bytes > 0:
                            cancel_ev.set()

                    res_cancel = install_app_update(
                        status,
                        progress_cb=on_prog,
                        cancel_event=cancel_ev,
                        target_override=fake_app,
                        relaunch=False,
                    )
                    self.assertEqual(res_cancel.state, "error")
                    self.assertIn("cancelled", res_cancel.error.lower())
                    self.assertIn("downloading", seen_states)
                    self.assertEqual(list(updates_dir.glob("stage_*")), [])
            finally:
                srv.close()

    def test_zip_slip_rejected_and_valid_portable_zip_extracted(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            evil_zip = tmp_dir / "evil.zip"
            with zipfile.ZipFile(evil_zip, "w") as zf:
                zf.writestr("../../outside.txt", "pwned")
            with self.assertRaises(ValueError):
                _extract_portable_zip_safely(evil_zip, tmp_dir / "out_evil")

            good_zip = tmp_dir / "good.zip"
            deep_rel = "Audio-Note-Monitor-Windows/" + ("a" * 70) + "/" + ("b" * 70) + "/" + ("c" * 70) + "/LICENSE.txt"
            with zipfile.ZipFile(good_zip, "w") as zf:
                zf.writestr("Audio-Note-Monitor-Windows/runtime/pythonw.exe", b"MZ")
                zf.writestr("Audio-Note-Monitor-Windows/windows/AudioNoteMonitor.pyw", "# ok")
                zf.writestr(deep_rel, "apache")
            extracted = _extract_portable_zip_safely(good_zip, tmp_dir / "out_good")
            self.assertEqual(extracted.name, "Audio-Note-Monitor-Windows")
            self.assertTrue((extracted / "runtime" / "pythonw.exe").is_file())
            self.assertTrue((extracted / ("a" * 70) / ("b" * 70) / ("c" * 70) / "LICENSE.txt").is_file())

    def test_webui_sse_app_update_roundtrip(self) -> None:
        from anm2.bridge.web_host import start_webui_server

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            prefs_store: dict[str, object] = {"auto_check_app_updates": True, "skipped_app_update_version": ""}

            class _RelHandler(http.server.BaseHTTPRequestHandler):
                def do_GET(self) -> None:
                    if self.path == "/releases/latest":
                        body = json.dumps(
                            {
                                "tag_name": "v1.1.0",
                                "name": "Audio Note Monitor v1.1.0",
                                "body": "- Octave fix",
                                "html_url": f"{rel_srv.base_url}/tag/v1.1.0",
                                "draft": False,
                                "prerelease": False,
                                "assets": [
                                    {
                                        "name": MACOS_ASSET,
                                        "browser_download_url": f"{rel_srv.base_url}/{MACOS_ASSET}",
                                        "size": 123,
                                    },
                                    {
                                        "name": WIN_SETUP_ASSET,
                                        "browser_download_url": f"{rel_srv.base_url}/{WIN_SETUP_ASSET}",
                                        "size": 123,
                                    },
                                    {
                                        "name": CHECKSUM_ASSET,
                                        "browser_download_url": f"{rel_srv.base_url}/{CHECKSUM_ASSET}",
                                        "size": 64,
                                    },
                                ],
                            }
                        ).encode("utf-8")
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)
                        return
                    self.send_error(404)

                def log_message(self, *args) -> None:
                    return

            rel_srv = _FakeReleaseServer(_RelHandler)
            httpd, hub, port = start_webui_server()
            try:
                with (
                    mock.patch.dict(
                        os.environ,
                        {"ANM2_UPDATE_TEST_BASE_URL": rel_srv.base_url, "ANM2_APP_VERSION_OVERRIDE": "1.0.0"},
                    ),
                    mock.patch.object(app_updater, "UPDATES_DIR", tmp_dir / "updates"),
                    mock.patch.object(app_updater, "load_prefs", side_effect=lambda: dict(prefs_store)),
                    mock.patch.object(app_updater, "save_prefs", side_effect=lambda p: prefs_store.update(p)),
                ):
                    base = f"http://127.0.0.1:{port}"
                    cj = http.cookiejar.CookieJar()
                    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
                    with opener.open(base + "/", timeout=5) as r:
                        html_doc = r.read().decode("utf-8")
                    token = re.search(r'<meta\s+name="anm2-token"\s+content="([^"]+)"', html_doc).group(1)
                    sse = opener.open(base + "/api/events", timeout=5)
                    try:
                        req = urllib.request.Request(
                            base + "/api/cmd",
                            data=json.dumps({"id": "u1", "cmd": "app_update_check", "force": True, "allow_prompt": True}).encode(),
                            headers={"Content-Type": "application/json", "X-ANM2-Token": token},
                            method="POST",
                        )
                        with opener.open(req, timeout=5) as cr:
                            self.assertEqual(cr.status, 200)

                        events = []
                        for _ in range(25):
                            line = sse.readline().decode("utf-8", "replace")
                            if line.startswith("data: "):
                                ev = json.loads(line[6:])
                                events.append(ev)
                                if ev.get("event") == "app_update_status":
                                    break
                        st = next(e["status"] for e in events if e.get("event") == "app_update_status")
                        self.assertEqual(st["state"], "update_available")
                        self.assertEqual(st["latest_version"], "1.1.0")
                        self.assertTrue(st["should_prompt"])

                        req_skip = urllib.request.Request(
                            base + "/api/cmd",
                            data=json.dumps({"id": "u2", "cmd": "app_update_skip", "version": "1.1.0"}).encode(),
                            headers={"Content-Type": "application/json", "X-ANM2-Token": token},
                            method="POST",
                        )
                        with opener.open(req_skip, timeout=5) as cr:
                            self.assertEqual(cr.status, 200)
                        for _ in range(25):
                            line = sse.readline().decode("utf-8", "replace")
                            if line.startswith("data: "):
                                ev = json.loads(line[6:])
                                if ev.get("event") == "app_update_status":
                                    self.assertFalse(ev["status"]["should_prompt"])
                                    break
                        self.assertEqual(prefs_store["skipped_app_update_version"], "1.1.0")

                        # Ensure app_update_install actually invokes install_app_update and emits status + ready_to_restart
                        fake_app = tmp_dir / "Audio Note Monitor.app"
                        (fake_app / "Contents").mkdir(parents=True, exist_ok=True)
                        (fake_app / "Contents" / "Info.plist").write_text("<plist/>", encoding="utf-8")

                        def _fake_install(cur_st, *, progress_cb=None, **kwargs):
                            s1 = AppUpdateStatus(**cur_st.to_dict())
                            s1.state = "downloading"
                            s1.progress = 50.0
                            if progress_cb:
                                progress_cb(s1)
                            s2 = AppUpdateStatus(**cur_st.to_dict())
                            s2.state = "restarting"
                            s2.progress = 100.0
                            return s2

                        with mock.patch.object(app_updater, "install_app_update", side_effect=_fake_install):
                            # Patch reference inside anm2.bridge.server as well
                            import anm2.bridge.server as bridge_srv_mod

                            with mock.patch.object(bridge_srv_mod, "install_app_update", side_effect=_fake_install):
                                hub.server._latest_app_update.can_auto_install = True
                                req_inst = urllib.request.Request(
                                    base + "/api/cmd",
                                    data=json.dumps({"id": "u3", "cmd": "app_update_install"}).encode(),
                                    headers={"Content-Type": "application/json", "X-ANM2-Token": token},
                                    method="POST",
                                )
                                with opener.open(req_inst, timeout=5) as cr:
                                    self.assertEqual(cr.status, 200)

                                seen_install_events = []
                                for _ in range(30):
                                    line = sse.readline().decode("utf-8", "replace")
                                    if line.startswith("data: "):
                                        ev = json.loads(line[6:])
                                        seen_install_events.append(ev.get("event"))
                                        if ev.get("event") == "app_update_ready_to_restart":
                                            break
                                self.assertIn("app_update_status", seen_install_events)
                                self.assertIn("app_update_ready_to_restart", seen_install_events)
                    finally:
                        sse.close()
            finally:
                hub.shutdown()
                httpd.shutdown()
                httpd.server_close()
                rel_srv.close()

    def test_web_hub_quit_callback_and_cancel_on_shutdown(self) -> None:
        from anm2.bridge.web_host import WebBridgeHub

        hub = WebBridgeHub()
        called = threading.Event()
        hub.set_quit_callback(called.set)
        try:
            with mock.patch("os._exit") as mock_exit:
                hub._fanout_emit({"event": "app_update_ready_to_restart", "version": "1.1.0"})
                self.assertTrue(called.wait(timeout=2.0), "quit callback was not invoked cleanly")
                hub.shutdown()
                import time

                time.sleep(0.2)
                mock_exit.assert_not_called()
        finally:
            hub.shutdown()


if __name__ == "__main__":
    unittest.main()
