"""Security and resource-leak regression tests across WebUI host, library, pipeline, prefs, and sources."""

from __future__ import annotations

import http.client
import json
import os
import re
import sys
import tempfile
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from anm2.bridge.web_host import WebBridgeHub, start_webui_server
from anm2.core import library, paths, prefs
from anm2.core.pipeline import validate_remote_url


class WebHostSecurityAndLeakTests(unittest.TestCase):
    def setUp(self) -> None:
        self.httpd, self.hub, self.port = start_webui_server()
        self.base = f"http://127.0.0.1:{self.port}"

    def tearDown(self) -> None:
        self.hub.shutdown()
        self.httpd.shutdown()
        self.httpd.server_close()

    def test_security_headers_cookie_and_meta_token_on_root(self) -> None:
        with urllib.request.urlopen(f"{self.base}/", timeout=5) as r:
            self.assertEqual(r.status, 200)
            body = r.read().decode("utf-8")
            self.assertIn(self.hub.auth_token, body)
            self.assertEqual(r.headers.get("X-Content-Type-Options"), "nosniff")
            self.assertEqual(r.headers.get("X-Frame-Options"), "DENY")
            self.assertEqual(r.headers.get("Referrer-Policy"), "no-referrer")
            csp = r.headers.get("Content-Security-Policy", "")
            self.assertIn("object-src 'none'", csp)
            self.assertIn("frame-ancestors 'none'", csp)
            cookie = r.headers.get("Set-Cookie", "")
            self.assertIn(f"anm2_session={self.hub.auth_token}", cookie)
            self.assertIn("HttpOnly", cookie)
            self.assertIn("SameSite=Strict", cookie)

    def test_rejects_unauthenticated_cross_origin_and_dns_rebinding(self) -> None:
        # 1. Missing session token on /api/cmd -> 403
        req_no_tok = urllib.request.Request(
            f"{self.base}/api/cmd",
            data=b'{"cmd":"init"}',
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with self.assertRaises(urllib.error.HTTPError) as ctx1:
            urllib.request.urlopen(req_no_tok, timeout=5)
        self.assertEqual(ctx1.exception.code, 403)

        # 2. Missing session token on /api/events -> 403
        with self.assertRaises(urllib.error.HTTPError) as ctx_ev:
            urllib.request.urlopen(f"{self.base}/api/events", timeout=5)
        self.assertEqual(ctx_ev.exception.code, 403)

        # 3. Cross-origin Origin header rejected even with token -> 403
        req_bad_origin = urllib.request.Request(
            f"{self.base}/api/cmd",
            data=b'{"cmd":"init"}',
            headers={
                "Content-Type": "application/json",
                "Origin": "https://evil.example",
                "X-ANM2-Token": self.hub.auth_token,
            },
            method="POST",
        )
        with self.assertRaises(urllib.error.HTTPError) as ctx2:
            urllib.request.urlopen(req_bad_origin, timeout=5)
        self.assertEqual(ctx2.exception.code, 403)

        # 4. Spoofed Host header (DNS rebinding) -> 403
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn.request("GET", "/", headers={"Host": "evil.attacker.com:80"})
        resp = conn.getresponse()
        resp.read()
        conn.close()
        self.assertEqual(resp.status, 403)

    def test_rejects_oversize_json_and_path_traversal_and_sse_cap(self) -> None:
        # 1. Path traversal blocked by Path.is_relative_to -> 404
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn.request("GET", "/../../etc/passwd", headers={"Host": f"127.0.0.1:{self.port}"})
        resp = conn.getresponse()
        resp.read()
        conn.close()
        self.assertEqual(resp.status, 404)

        # 2. Oversize Content-Length > 1 MB -> 413
        req_big = urllib.request.Request(
            f"{self.base}/api/cmd",
            data=b"{}",
            headers={
                "Content-Type": "application/json",
                "Content-Length": str(2_000_000),
                "X-ANM2-Token": self.hub.auth_token,
            },
            method="POST",
        )
        with self.assertRaises(urllib.error.HTTPError) as ctx_big:
            urllib.request.urlopen(req_big, timeout=5)
        self.assertEqual(ctx_big.exception.code, 413)

        # 3. SSE subscriber cap prevents unbounded memory growth
        subs = []
        for _ in range(WebBridgeHub.MAX_SSE_SUBSCRIBERS):
            s = self.hub.subscribe()
            self.assertIsNotNone(s)
            subs.append(s)
        self.assertIsNone(self.hub.subscribe())
        for s in subs:
            assert s is not None
            self.hub.unsubscribe(s)


class BackendSecurityAndLeakTests(unittest.TestCase):
    def test_remove_history_entry_never_deletes_unmanaged_user_files(self) -> None:
        with tempfile.TemporaryDirectory(prefix="anm2_sec_") as tmpd:
            tmp_path = Path(tmpd)
            user_song = tmp_path / "important_user_song.wav"
            user_song.write_bytes(b"RIFF_KEEP_ME")
            managed_dir = tmp_path / "managed_offline"
            managed_cache = managed_dir / "cache"
            managed_cache.mkdir(parents=True)
            managed_pitch = managed_cache / "song.pitch.json"
            managed_pitch.write_text("{}", encoding="utf-8")

            hist_entry = library.HistoryEntry(
                entry_id="e1",
                video_id="vid1",
                url=str(user_song),
                title="User Track",
                clip_start=None,
                clip_end=None,
                duration=10.0,
                sample_rate=44100,
                full_mix=str(user_song),
                acapella="",
                pitch_json=str(managed_pitch),
                created_at=0.0,
                updated_at=0.0,
            )
            with (
                mock.patch.object(library, "OFFLINE_DIR", managed_dir),
                mock.patch.object(library, "CACHE_DIR", managed_cache),
                mock.patch.object(library, "library_root", return_value=managed_dir),
                mock.patch.object(library, "load_history", return_value=[hist_entry]),
                mock.patch.object(library, "save_history") as mock_save,
            ):
                library.remove_history_entry("e1", delete_files=True)
                mock_save.assert_called_once_with([])

            self.assertTrue(user_song.is_file(), "User file outside managed dir was deleted!")
            self.assertFalse(managed_pitch.exists(), "Managed pitch JSON should be cleaned up")

    def test_video_id_sanitization_and_url_validation(self) -> None:
        with tempfile.TemporaryDirectory(prefix="anm2_vid_") as tmpd:
            cache = Path(tmpd) / "cache"
            cache.mkdir(parents=True)
            src = Path(tmpd) / "mix.mp3"
            src.write_bytes(b"ID3" + b"\x00" * 5000)
            with mock.patch.object(library, "cache_dir", return_value=cache):
                dst = library.cache_full_mix("../../etc/evil", src)
            self.assertTrue(dst.resolve().is_relative_to(cache.resolve()))

        self.assertEqual(
            validate_remote_url("https://www.youtube.com/watch?v=dQw4w9WgXcQ"),
            "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
        )
        for bad in ("", "file:///etc/passwd", "javascript:alert(1)", "--exec=rm", "ftp://example.com/a.mp3"):
            with self.assertRaises(ValueError, msg=f"Should reject URL: {bad}"):
                validate_remote_url(bad)

    @unittest.skipUnless(os.name == "posix", "POSIX file mode check")
    def test_save_prefs_sets_owner_only_permissions(self) -> None:
        with tempfile.TemporaryDirectory(prefix="anm2_prefs_") as tmpd:
            tmp_dir = Path(tmpd)
            prefs_file = tmp_dir / "preferences.json"
            with (
                mock.patch.object(prefs, "APP_SUPPORT", tmp_dir),
                mock.patch.object(prefs, "PREFS_PATH", prefs_file),
            ):
                prefs.save_prefs({"ytdlp_token": "secret-token"})
            mode = prefs_file.stat().st_mode & 0o777
            self.assertEqual(mode, 0o600)

    def test_no_local_username_pii_and_webui_leaks_fixed(self) -> None:
        user_path_re = re.compile(r"/Users/[^/\s\"']+/prj")
        win_path_re = re.compile(r"C:\\\\Users\\\\[^\\\\\s\"']+\\\\")

        for rel in ("main.py", "install_app.sh", "README.md"):
            txt = (PROJECT_ROOT / rel).read_text(encoding="utf-8")
            self.assertIsNone(user_path_re.search(txt), msg=f"Hardcoded macOS user path in {rel}")
            self.assertIsNone(win_path_re.search(txt), msg=f"Hardcoded Windows user path in {rel}")

        for folder in ("anm2", "macos-swift/Sources", "windows", "packaging", "docs"):
            for p in (PROJECT_ROOT / folder).rglob("*"):
                if not p.is_file() or p.suffix.lower() not in (".py", ".pyw", ".swift", ".js", ".html", ".css", ".c", ".rc", ".sh", ".ps1", ".nsi", ".md"):
                    continue
                txt = p.read_text(encoding="utf-8", errors="ignore")
                self.assertIsNone(user_path_re.search(txt), msg=f"Hardcoded macOS user path in {p}")
                self.assertIsNone(win_path_re.search(txt), msg=f"Hardcoded Windows user path in {p}")

        app_js = (PROJECT_ROOT / "anm2" / "webui" / "app.js").read_text(encoding="utf-8")
        self.assertIn("pagehide", app_js)
        self.assertIn("closeSSE", app_js)
        self.assertIn("X-ANM2-Token", app_js)

        lg_js = (PROJECT_ROOT / "anm2" / "webui" / "liquid-glass.js").read_text(encoding="utf-8")
        self.assertIn("dataset.lgKey", lg_js)

        idx_html = (PROJECT_ROOT / "anm2" / "webui" / "index.html").read_text(encoding="utf-8")
        self.assertIn('type="password"', idx_html)
        self.assertIn('name="color-scheme"', idx_html)


if __name__ == "__main__":
    unittest.main()
