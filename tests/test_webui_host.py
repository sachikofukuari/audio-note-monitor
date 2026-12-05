"""Integration tests for anm2.bridge.web_host and anm2/webui/ Liquid Glass assets."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import unittest
import urllib.request
from pathlib import Path

from anm2.bridge.web_host import WEBUI_DIR, start_webui_server

PROJECT_ROOT = Path(__file__).resolve().parent.parent


class WebUIAssetTests(unittest.TestCase):
    def test_webui_files_and_liquid_glass_svg_filters(self) -> None:
        for name in ("index.html", "styles.css", "liquid-glass.js", "app.js"):
            p = WEBUI_DIR / name
            self.assertTrue(p.is_file(), f"Missing webui asset: {p}")

        lg = (WEBUI_DIR / "liquid-glass.js").read_text(encoding="utf-8")
        self.assertIn("feDisplacementMap", lg)
        self.assertIn("feColorMatrix", lg)
        self.assertIn("backdropFilter", lg)
        self.assertIn("ResizeObserver", lg)

        html = (WEBUI_DIR / "index.html").read_text(encoding="utf-8")
        app_js = (WEBUI_DIR / "app.js").read_text(encoding="utf-8")
        for forbidden in ("&#x1F50A;", "&#x1F507;", "&#x1F50D;", "&#x266B;", "&#x1F3A4;", "&#x2715;"):
            self.assertNotIn(forbidden, html)
            self.assertNotIn(forbidden, app_js)
        self.assertIn("<svg ", html)
        self.assertIn("FFT Spectrum · listening…", app_js)
        self.assertIn("setSettingsTab", app_js)

        bundle_script = (PROJECT_ROOT / "packaging" / "build_windows_bundle.py").read_text(encoding="utf-8")
        self.assertIn("pywebview", bundle_script)
        nsi = (PROJECT_ROOT / "windows" / "installer.nsi").read_text(encoding="utf-8")
        self.assertIn("AudioNoteMonitor.pyw", nsi)

        node = shutil.which("node")
        if node:
            for js_name in ("liquid-glass.js", "app.js"):
                res = subprocess.run(
                    [node, "--check", str(WEBUI_DIR / js_name)],
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
                self.assertEqual(res.returncode, 0, f"JS syntax error in {js_name}: {res.stderr}")


class WebUIHostServerTests(unittest.TestCase):
    def test_http_assets_and_sse_command_roundtrip(self) -> None:
        httpd, hub, port = start_webui_server()
        sse_resp = None
        try:
            base = f"http://127.0.0.1:{port}"
            with urllib.request.urlopen(f"{base}/", timeout=5) as r:
                self.assertEqual(r.status, 200)
                html_doc = r.read().decode("utf-8")
                self.assertIn("Audio Note Monitor", html_doc)
                self.assertIn('name="anm2-token"', html_doc)
                cookie_hdr = r.headers.get("Set-Cookie", "")
                self.assertIn("HttpOnly", cookie_hdr)
                self.assertIn("SameSite=Strict", cookie_hdr)

            with urllib.request.urlopen(f"{base}/assets/liquid-glass.js", timeout=5) as r:
                self.assertEqual(r.status, 200)
                self.assertIn("getDisplacementFilter", r.read().decode("utf-8"))

            req_ping = urllib.request.Request(
                f"{base}/api/ping",
                data=b"{}",
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req_ping, timeout=5) as r:
                ping_data = json.loads(r.read().decode("utf-8"))
                self.assertTrue(ping_data["ok"])

            req_events = urllib.request.Request(
                f"{base}/api/events",
                headers={"X-ANM2-Token": hub.auth_token},
                method="GET",
            )
            sse_resp = urllib.request.urlopen(req_events, timeout=5)
            # Send init + list_devices + history_list over /api/cmd and read SSE events
            for cid, cmd in (("t1", "init"), ("t2", "list_devices"), ("t3", "history_list")):
                payload = json.dumps({"id": cid, "cmd": cmd, "refresh": False}).encode("utf-8")
                req = urllib.request.Request(
                    f"{base}/api/cmd",
                    data=payload,
                    headers={
                        "Content-Type": "application/json",
                        "X-ANM2-Token": hub.auth_token,
                    },
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=5) as cr:
                    self.assertEqual(cr.status, 200)

            seen_events: set[str] = set()
            for _ in range(40):
                raw_line = sse_resp.readline().decode("utf-8")
                if not raw_line:
                    break
                if raw_line.startswith("data: "):
                    ev = json.loads(raw_line[6:])
                    if "event" in ev:
                        seen_events.add(ev["event"])
                    if {"ready", "devices", "history_updated"}.issubset(seen_events):
                        break

            self.assertTrue(
                {"ready", "devices", "history_updated"}.issubset(seen_events),
                f"Expected SSE events missing; got {seen_events}",
            )
        finally:
            if sse_resp is not None:
                try:
                    sse_resp.close()
                except Exception:
                    pass
            hub.shutdown()
            httpd.shutdown()
            httpd.server_close()

    def test_launch_windows_webui_fallback_keeps_server_alive(self) -> None:
        import tempfile
        import types
        from unittest import mock

        from anm2.bridge import web_host

        ping_results: list[dict] = []

        class _FakeProc:
            def __init__(self, argv: list[str]) -> None:
                self.argv = argv

            def wait(self) -> int:
                # Sleep > 2.5s so launch_windows_webui treats this as a normal closed window
                app_arg = next(a for a in self.argv if a.startswith("--app="))
                url = app_arg[len("--app="):]
                req = urllib.request.Request(
                    f"{url}api/ping",
                    data=b"{}",
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=5) as r:
                    ping_results.append(json.loads(r.read().decode("utf-8")))
                import time

                time.sleep(2.6)
                return 0

        fake_webview = types.ModuleType("webview")
        fake_webview.create_window = lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("simulated WebView2 failure"))  # type: ignore[attr-defined]
        fake_webview.start = lambda *a, **kw: None  # type: ignore[attr-defined]

        with tempfile.TemporaryDirectory(prefix="anm2_portfile_") as tmpd:
            port_file = Path(tmpd) / "port.txt"
            env_patch = {"ANM2_WEBUI_PORT_FILE": str(port_file)}
            with (
                mock.patch.dict(os.environ, env_patch, clear=False),
                mock.patch.dict(sys.modules, {"webview": fake_webview}),
                mock.patch.object(web_host, "_find_chromium_app_browser", return_value="/usr/bin/fake-edge"),
                mock.patch.object(web_host.subprocess, "Popen", side_effect=lambda argv: _FakeProc(argv)),
            ):
                ok = web_host.launch_windows_webui()

            self.assertTrue(ok)
            self.assertTrue(ping_results and ping_results[0].get("ok") is True)
            self.assertTrue(port_file.is_file())
            self.assertTrue(port_file.read_text(encoding="utf-8").strip().startswith("http://127.0.0.1:"))


if __name__ == "__main__":
    unittest.main()
