"""Comprehensive verification suite for Audio Note Monitor V2.0."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


class TestProductionV2(unittest.TestCase):
    def test_lazy_imports_in_fresh_subprocess(self) -> None:
        code = (
            "import sys\n"
            "import anm2.core.notes\n"
            "import anm2.core.vocal\n"
            "import anm2.core.crepe\n"
            "import anm2.core.engine\n"
            "assert 'torch' not in sys.modules, 'torch imported eagerly!'\n"
            "assert 'torchcrepe' not in sys.modules, 'torchcrepe imported eagerly!'\n"
            "assert 'scipy.signal' not in sys.modules, 'scipy.signal imported eagerly!'\n"
            "assert anm2.core.crepe.crepe_available() is True\n"
            "assert anm2.core.vocal.demucs_available() is True\n"
            "assert 'torch' not in sys.modules, 'availability check imported torch!'\n"
            "print('LAZY_OK')\n"
        )
        r = subprocess.run(
            [sys.executable, "-c", code],
            cwd=str(PROJECT_ROOT),
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(r.returncode, 0, msg=r.stderr + r.stdout)
        self.assertIn("LAZY_OK", r.stdout)

    def test_system_audio_helper_found(self) -> None:
        from anm2.core.system_audio import find_helper

        helper = find_helper()
        self.assertIsNotNone(helper)
        self.assertTrue(helper.is_file())
        self.assertTrue(os.access(helper, os.X_OK))

    def test_bluetooth_ranking(self) -> None:
        from anm2.core.audio_io import (
            SYSTEM_AUDIO_ID,
            is_bluetooth_device,
            pick_best_input_device,
            rank_input_device,
        )

        for name in (
            "AirPods Pro [Core Audio]",
            "Sony WF-1000XM5 [Core Audio]",
            "WH-1000XM4 Hands-Free [Core Audio]",
            "Bose QuietComfort [Core Audio]",
            "Beats Fit Pro [Core Audio]",
        ):
            self.assertTrue(is_bluetooth_device(name), msg=name)

        self.assertFalse(is_bluetooth_device("MacBook Pro Microphone  [Core Audio]"))
        self.assertFalse(is_bluetooth_device("BlackHole 2ch  [Core Audio]"))

        devices = [
            (0, "AirPods Pro  [Core Audio]"),
            (2, "BlackHole 2ch  [Core Audio]"),
            (4, "MacBook Pro Microphone  [Core Audio]"),
            (SYSTEM_AUDIO_ID, "System Audio (what your Mac is playing)"),
        ]
        self.assertEqual(pick_best_input_device(devices), SYSTEM_AUDIO_ID)
        no_sys = devices[:3]
        self.assertEqual(pick_best_input_device(no_sys), 4)
        self.assertGreater(
            rank_input_device(0, "AirPods Pro"),
            rank_input_device(2, "BlackHole 2ch"),
        )

    def test_pitch_yin_and_vocal(self) -> None:
        from anm2.core.notes import detect_pitch
        from anm2.core.vocal import prepare_full_mix_chunk

        sr = 48000
        n = 4800  # 100 ms
        t = np.arange(n, dtype=np.float32) / float(sr)

        for target_hz in (440.0, 261.63):
            sig = (0.4 * np.sin(2 * np.pi * target_hz * t)).astype(np.float32)
            est = detect_pitch(sig, sr, fmin=50.0, fmax=2000.0)
            self.assertIsNotNone(est)
            self.assertLess(abs(est - target_hz), 2.0, msg=f"got {est} for {target_hz}")

        # Complex harmonic tone (strong 2nd & 3rd harmonics, weak fundamental)
        f0 = 196.0
        harm_sig = (
            0.2 * np.sin(2 * np.pi * f0 * t)
            + 0.5 * np.sin(2 * np.pi * (2 * f0) * t)
            + 0.4 * np.sin(2 * np.pi * (3 * f0) * t)
        ).astype(np.float32)
        est_harm = detect_pitch(harm_sig, sr, fmin=50.0, fmax=2000.0)
        self.assertIsNotNone(est_harm)
        self.assertLess(abs(est_harm - f0), 2.5, msg=f"got {est_harm} for harmonic {f0}")

        stereo = np.stack(
            [
                0.5 * np.sin(2 * np.pi * 440.0 * t),
                0.5 * np.sin(2 * np.pi * 440.0 * t) + 0.2 * np.cos(2 * np.pi * 120.0 * t),
            ],
            axis=1,
        ).astype(np.float32)
        prep_s = prepare_full_mix_chunk(stereo, sr)
        prep_m = prepare_full_mix_chunk(stereo[:, 0], sr)
        self.assertEqual(prep_s.shape, (n,))
        self.assertEqual(prep_m.shape, (n,))

    def test_crepe_direct_speed_and_accuracy(self) -> None:
        from anm2.core.crepe import CrepePitchTracker

        tr = CrepePitchTracker(model="full", fmin=50.0, fmax=2000.0, conf_threshold=0.15)
        tr.warm_up()

        sr = 48000
        t = np.arange(int(0.08 * sr), dtype=np.float32) / float(sr)
        sine = (0.5 * np.sin(2 * np.pi * 440.0 * t)).astype(np.float32)

        # Measure 10 frames after warmup
        t0 = time.perf_counter()
        last_hz = None
        for _ in range(10):
            hz, conf = tr.estimate(sine, sr)
            last_hz = hz
            self.assertIsNotNone(hz)
            self.assertGreater(conf, 0.5)
        avg_ms = ((time.perf_counter() - t0) / 10.0) * 1000.0

        self.assertIsNotNone(last_hz)
        self.assertGreaterEqual(last_hz, 435.0)
        self.assertLessEqual(last_hz, 448.0)
        if tr.device == "mps":
            self.assertLess(avg_ms, 30.0, msg=f"MPS frame latency too high: {avg_ms:.2f}ms")

    def test_import_v1_history_and_atomic_io(self) -> None:
        from anm2.core.library import import_v1_history

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            v1_dir = root / "AudioNoteMonitor" / "offline"
            v2_dir = root / "AudioNoteMonitorV2" / "offline"
            (v1_dir / "cache").mkdir(parents=True)
            v2_dir.mkdir(parents=True)

            mix_v1 = v1_dir / "cache" / "abc123_full.mp3"
            aca_v1 = v1_dir / "cache" / "abc123_acapella.wav"
            pj_v1 = v1_dir / "cache" / "abc123_full.pitch.json"
            mix_v1.write_bytes(b"fake_mp3_data" * 500)
            aca_v1.write_bytes(b"fake_wav_data" * 500)
            pj_v1.write_text(
                json.dumps(
                    {
                        "title": "Demo Song",
                        "full_mix": str(mix_v1),
                        "acapella": str(aca_v1),
                        "full_t": [0.0, 0.1],
                        "full_midi": [69.0, 69.1],
                    }
                ),
                encoding="utf-8",
            )
            hist_v1 = {
                "version": 1,
                "entries": [
                    {
                        "entry_id": "e1",
                        "video_id": "abc123",
                        "url": "https://youtu.be/abc123",
                        "title": "Demo Song",
                        "clip_start": None,
                        "clip_end": None,
                        "duration": 10.0,
                        "sample_rate": 44100,
                        "full_mix": str(mix_v1),
                        "acapella": str(aca_v1),
                        "pitch_json": str(pj_v1),
                        "created_at": 100.0,
                        "updated_at": 200.0,
                    }
                ],
            }
            (v1_dir / "history.json").write_text(json.dumps(hist_v1), encoding="utf-8")

            res1 = import_v1_history(legacy_dir=v1_dir, target_dir=v2_dir)
            self.assertEqual(res1["entries_added"], 1)
            self.assertEqual(res1["files_copied"], 3)

            # Verify rewritten paths in sidecar and V2 history.json
            migrated_pj = json.loads((v2_dir / "cache" / "abc123_full.pitch.json").read_text())
            self.assertTrue(migrated_pj["full_mix"].startswith(str(v2_dir)))
            self.assertTrue(migrated_pj["acapella"].startswith(str(v2_dir)))

            v2_hist = json.loads((v2_dir / "history.json").read_text())
            self.assertEqual(len(v2_hist["entries"]), 1)
            self.assertTrue(v2_hist["entries"][0]["full_mix"].startswith(str(v2_dir)))

            # Second import must skip duplicates cleanly
            res2 = import_v1_history(legacy_dir=v1_dir, target_dir=v2_dir)
            self.assertEqual(res2["entries_added"], 0)
            self.assertEqual(res2["files_copied"], 0)
            self.assertEqual(res2["already_present"], 1)

    def test_diagnostics_and_updater(self) -> None:
        import ssl
        from anm2.core.diagnostics import classify_error, collect_system_health
        from anm2.core.paths import resolve_ca_bundle
        from anm2.core import updater

        ca = resolve_ca_bundle()
        self.assertTrue(bool(ca) and os.path.isfile(ca), msg=f"Invalid CA bundle: {ca!r}")
        ctx = updater._build_ssl_context()
        self.assertIsInstance(ctx, ssl.SSLContext)

        items = collect_system_health(probe_heavy=False)
        names = {it.name for it in items}
        self.assertIn("yt-dlp", names)
        self.assertIn("Deno JS Runtime", names)
        self.assertIn("ffmpeg & ffprobe", names)

        self.assertEqual(classify_error("PortAudio error -9986").issue_key, "bluetooth_hfp_9986")
        self.assertEqual(classify_error("HTTP Error 403: Forbidden").issue_key, "youtube_403_sabr")
        self.assertEqual(classify_error("SABR streaming forced").issue_key, "youtube_403_sabr")
        self.assertEqual(classify_error("AudioHardwareCreateProcessTap failed").issue_key, "system_audio_perm")
        self.assertEqual(classify_error("Could not copy Chrome cookie database").issue_key, "youtube_403_sabr")

        self.assertTrue(updater._is_newer("2026.9.1", "2026.8.19"))
        self.assertFalse(updater._is_newer("2026.8.19", "2026.8.19"))

        with mock.patch("anm2.core.updater._fetch_pypi_latest", return_value=None):
            st = updater.check_and_maybe_update(auto_install=True, force=True)
            self.assertEqual(st.state, "offline")

    def test_headless_ui_and_startup_time(self) -> None:
        env = dict(os.environ)
        env["QT_QPA_PLATFORM"] = "offscreen"
        code = (
            "import sys, time\n"
            "t0 = time.perf_counter()\n"
            "from PyQt6.QtCore import Qt\n"
            "from PyQt6.QtWidgets import QApplication, QComboBox, QWidget\n"
            "from anm2.core.prefs import load_prefs, save_prefs\n"
            "from anm2.ui.theme import apply_theme, is_dark_mode\n"
            "from anm2.ui.main_window import MonitorWindow\n"
            "from anm2.ui.diagnostics_dialog import DiagnosticsDialog\n"
            "orig_prefs = dict(load_prefs())\n"
            "app = QApplication(sys.argv)\n"
            "try:\n"
            "    apply_theme(app, dark=True)\n"
            "    win = MonitorWindow()\n"
            "    win.show()\n"
            "    app.processEvents()\n"
            "    elapsed = time.perf_counter() - t0\n"
            "    assert is_dark_mode() is True\n"
            "    win._set_dark_mode(False)\n"
            "    app.processEvents()\n"
            "    assert is_dark_mode() is True and win._prefs['dark_mode'] is True\n"
            "    assert not hasattr(win, 'theme_btn'), 'theme_btn should be removed in Dark-Only mode'\n"
            "    win.resize(1240, 820)\n"
            "    app.processEvents()\n"
            "    assert win.output_combo.width() >= 360, f'output_combo too narrow at 1240w: {win.output_combo.width()}'\n"
            "    for cmb in (win.output_combo, win.device_combo):\n"
            "        assert getattr(cmb, '_glass_combo_installed', False) is True\n"
            "        pop = cmb.view().window()\n"
            "        assert pop.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground) is True\n"
            "    assert win.offline_tab.history_list.viewport().testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground) is True\n"
            "    win.resize(940, 640)\n"
            "    win.offline_tab.history_btn.setChecked(True)\n"
            "    app.processEvents()\n"
            "    rects = win.seg_tabs.segment_rects()\n"
            "    assert len(rects) == 2\n"
            "    assert rects[0].width() > 0 and rects[1].width() > 0\n"
            "    assert rects[0].right() < rects[1].left(), f'Tabs overlap: {rects}'\n"
            "    assert win.seg_tabs.width() >= rects[1].right(), (win.seg_tabs.width(), rects)\n"
            "    assert win.seg_tabs.geometry().right() < win.output_combo.geometry().left(), (\n"
            "        win.seg_tabs.geometry().right(), win.output_combo.geometry().left()\n"
            "    )\n"
            "    assert win.output_combo.width() >= 165, f'output_combo too narrow at 940w: {win.output_combo.width()}'\n"
            "    hp = win.offline_tab.history_panel\n"
            "    assert hp.findChild(QWidget, 'cookies_browser_combo') is None\n"
            "    assert not hp.findChildren(QComboBox)\n"
            "    assert not hasattr(win.offline_tab, 'cookies_browser_combo')\n"
            "    assert not hasattr(win.offline_tab, 'ytdlp_token_edit')\n"
            "    dlg = DiagnosticsDialog(win)\n"
            "    assert hasattr(dlg, 'cookies_browser_combo') and hasattr(dlg, 'ytdlp_token_edit')\n"
            "    assert getattr(dlg.cookies_browser_combo, '_glass_combo_installed', False) is True\n"
            "    assert dlg.cookies_browser_combo.view().window().testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground) is True\n"
            "    assert len(dlg.seg.segment_rects()) == 3 and dlg.stack.count() == 3\n"
            "    dlg.focus_issue('youtube_403_sabr')\n"
            "    assert dlg.stack.currentIndex() == 2\n"
            "    dlg.close()\n"
            "    win.seg_tabs.setCurrentIndex(1, emit=True)\n"
            "    app.processEvents()\n"
            "    rp = win.offline_tab.readout_pill\n"
            "    rpw = rp.parentWidget()\n"
            "    assert abs(rp.geometry().center().x() - rpw.rect().center().x()) <= 3, (rp.geometry(), rpw.rect())\n"
            "    assert win.offline_tab.note_label.minimumWidth() >= 88\n"
            "    assert '38px' in win.offline_tab.note_label.styleSheet()\n"
            "    win.seg_tabs.setCurrentIndex(0, emit=True)\n"
            "    app.processEvents()\n"
            "    win.offline_tab.history_btn.setChecked(True)\n"
            "    app.processEvents()\n"
            "    win.offline_tab.history_btn.setChecked(False)\n"
            "    app.processEvents()\n"
            "    win.spec_btn.setChecked(True)\n"
            "    app.processEvents()\n"
            "    win.spec_btn.setChecked(False)\n"
            "    app.processEvents()\n"
            "    win.note_card.set_active_glow(True)\n"
            "    app.processEvents()\n"
            "    win.note_card.set_active_glow(False)\n"
            "    app.processEvents()\n"
            "    win.close()\n"
            "    print(f'STARTUP_SEC={elapsed:.3f}')\n"
            "    assert elapsed < 1.5, f'Startup too slow: {elapsed:.3f}s'\n"
            "finally:\n"
            "    save_prefs(orig_prefs)\n"
        )
        r = subprocess.run(
            [sys.executable, "-c", code],
            cwd=str(PROJECT_ROOT),
            env=env,
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(r.returncode, 0, msg=r.stderr + r.stdout)
        self.assertIn("STARTUP_SEC=", r.stdout)
        self.assertNotIn("Populating font family aliases", r.stderr)

    @unittest.skipUnless(sys.platform == "darwin", "macOS SwiftUI Liquid Glass test")
    def test_macos_swiftui_liquid_glass_and_bundle(self) -> None:
        swift_dir = PROJECT_ROOT / "macos-swift" / "Sources" / "AudioNoteMonitorV2"
        self.assertTrue(swift_dir.is_dir(), f"Missing SwiftUI source dir: {swift_dir}")
        swift_files = sorted(swift_dir.glob("*.swift"))
        self.assertTrue(swift_files, "Expected SwiftUI source files")
        combined = "\n".join(p.read_text(encoding="utf-8") for p in swift_files)
        for token in (
            ".glassEffect(",
            "GlassEffectContainer",
            "WindowTranslucencyBridge",
            ".toolbarBackgroundVisibility(.hidden, for: .windowToolbar)",
            ".darkAqua",
        ):
            self.assertIn(token, combined, f"Missing native Liquid Glass token: {token}")
        self.assertNotIn("step:", combined, "Unexpected stepped Slider tick-mark regression")

        app_bundle = PROJECT_ROOT / "Audio Note Monitor.app"
        if app_bundle.exists():
            res_dir = app_bundle / "Contents" / "Resources"
            for req in (
                res_dir / "runtime" / "bin" / "python3",
                res_dir / "bin" / "ffmpeg",
                res_dir / "bin" / "ffprobe",
                res_dir / "bin" / "deno",
                res_dir / "native" / "system-audio-capture",
            ):
                self.assertTrue(req.exists(), msg=f"Missing bundled macOS runtime file: {req}")
            r = subprocess.run(
                ["codesign", "--verify", "--deep", "--strict", str(app_bundle)],
                capture_output=True,
                text=True,
                timeout=60,
            )
            self.assertEqual(r.returncode, 0, msg=r.stderr + r.stdout)

    def test_120hz_animations_and_overlays(self) -> None:
        off_env = dict(os.environ)
        off_env["QT_QPA_PLATFORM"] = "offscreen"
        off_code = (
            "import sys\n"
            "from PyQt6.QtCore import QEventLoop\n"
            "from PyQt6.QtWidgets import QApplication\n"
            "from anm2.ui.animations import PreciseAnimation120Hz, ease_out_cubic\n"
            "app = QApplication(sys.argv)\n"
            "vals = []\n"
            "anim = PreciseAnimation120Hz(duration_ms=160, easing=ease_out_cubic, interval_ms=3)\n"
            "assert anim.state() == anim.State.Stopped\n"
            "anim.valueChanged.connect(vals.append)\n"
            "loop = QEventLoop()\n"
            "anim.finished.connect(loop.quit)\n"
            "anim.start()\n"
            "assert anim.state() == anim.State.Running\n"
            "loop.exec()\n"
            "assert anim.state() == anim.State.Stopped\n"
            "assert vals[0] == 0.0 and vals[-1] == 1.0\n"
            "assert anim.fps >= 120.0, f'Expected >=120 FPS, got {anim.fps:.1f}'\n"
            "print(f'OFFSCREEN_120HZ_OK fps={anim.fps:.1f}')\n"
        )
        r_off = subprocess.run(
            [sys.executable, "-c", off_code],
            cwd=str(PROJECT_ROOT),
            env=off_env,
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(r_off.returncode, 0, msg=r_off.stderr + r_off.stdout)
        self.assertIn("OFFSCREEN_120HZ_OK", r_off.stdout)

        # Windows WebUI animation & Liquid Glass SVG shader invariants
        webui_dir = PROJECT_ROOT / "anm2" / "webui"
        app_js = (webui_dir / "app.js").read_text(encoding="utf-8")
        lg_js = (webui_dir / "liquid-glass.js").read_text(encoding="utf-8")
        self.assertIn("requestAnimationFrame(drawCanvas)", app_js)
        self.assertIn("centeredFollowRange", app_js)
        self.assertIn("feDisplacementMap", lg_js)
        self.assertIn("feColorMatrix", lg_js)

        if sys.platform == "darwin" and shutil.which("swiftc") is not None:
            models_swift = PROJECT_ROOT / "macos-swift" / "Sources" / "AudioNoteMonitorV2" / "Models.swift"
            theme_swift = PROJECT_ROOT / "macos-swift" / "Sources" / "AudioNoteMonitorV2" / "Theme.swift"
            verify_swift = PROJECT_ROOT / "macos-swift" / "Tests" / "verify_math.swift"
            with tempfile.TemporaryDirectory(prefix="anm2_swift_bench_") as tmpdir:
                bin_path = Path(tmpdir) / "verify_math"
                r_build = subprocess.run(
                    ["swiftc", "-parse-as-library", "-O", str(models_swift), str(theme_swift), str(verify_swift), "-o", str(bin_path)],
                    cwd=str(PROJECT_ROOT),
                    capture_output=True,
                    text=True,
                    timeout=60,
                )
                self.assertEqual(r_build.returncode, 0, msg=r_build.stderr + r_build.stdout)
                r_bench = subprocess.run(
                    [str(bin_path)],
                    cwd=str(PROJECT_ROOT),
                    capture_output=True,
                    text=True,
                    timeout=30,
                )
                self.assertEqual(r_bench.returncode, 0, msg=r_bench.stderr + r_bench.stdout)
                self.assertIn("PERF_120FPS:", r_bench.stdout)
                self.assertIn("PASS:", r_bench.stdout)

    def test_windows_port_cross_platform_and_bundle(self) -> None:
        import zipfile
        from anm2.core.audio_io import pick_best_input_device, rank_input_device
        from anm2.core.paths import resolve_platform_dirs
        from anm2.core.system_audio import WindowsSystemAudioCapture, system_audio_label
        from anm2.ui.windows_glass import apply_windows_glass

        win_env = {
            "APPDATA": "/tmp/Roaming",
            "LOCALAPPDATA": "/tmp/Local",
        }
        app_sup, cache_rt, leg_sup = resolve_platform_dirs("win32", env=win_env, home=Path("/tmp"))
        self.assertEqual(app_sup, Path("/tmp/Roaming/AudioNoteMonitor"))
        self.assertEqual(cache_rt, Path("/tmp/Local/AudioNoteMonitor/Cache"))
        self.assertEqual(leg_sup, Path("/tmp/Roaming/AudioNoteMonitorV2"))

        self.assertIn("PC", system_audio_label("win32"))
        self.assertIn("Mac", system_audio_label("darwin"))

        win_devices = [
            (0, "AirPods Pro Hands-Free  [Windows WASAPI]"),
            (1, "Stereo Mix (Realtek Audio)  [Windows WASAPI]"),
            (2, "Microphone Array (Realtek High Definition Audio)  [Windows WASAPI]"),
        ]
        self.assertEqual(pick_best_input_device(win_devices), 2)
        self.assertLess(rank_input_device(1, "Stereo Mix (Realtek)"), rank_input_device(0, "AirPods Hands-Free"))

        cap = WindowsSystemAudioCapture(None, lambda x: None)
        cap.stop()
        self.assertEqual(apply_windows_glass(mock.MagicMock()), "software")

        for rel in (
            "windows/AppIcon.ico",
            "windows/Audio Note Monitor.exe",
            "windows/AudioNoteMonitor.pyw",
            "windows/AudioNoteMonitorV2.spec",
            "windows/installer.nsi",
            "windows/launcher_win.c",
            "windows/launcher_win.rc",
            "windows/launcher_win.manifest",
            "windows/sign_windows.ps1",
            "windows/SIGNING.md",
            "windows/Install & Launch (Windows).bat",
            "packaging/build_windows_bundle.py",
            "dist/Audio-Note-Monitor-Windows-Portable.zip",
            "dist/Audio-Note-Monitor-Windows/Audio Note Monitor.exe",
            "dist/Audio-Note-Monitor-Windows-Setup.exe",
            "dist/Audio-Note-Monitor-Windows/runtime/pythonw.exe",
            "dist/Audio-Note-Monitor-Windows/runtime/msvcp140.dll",
            "dist/Audio-Note-Monitor-Windows/runtime/Lib/site-packages/webview/__init__.py",
            "dist/Audio-Note-Monitor-Windows/runtime/Lib/site-packages/proxy_tools/__init__.py",
            "dist/Audio-Note-Monitor-Windows/bin/ffmpeg.exe",
            "dist/Audio-Note-Monitor-Windows/bin/ffprobe.exe",
            "dist/Audio-Note-Monitor-Windows/bin/deno.exe",
            "dist/Audio-Note-Monitor-Windows/anm2/webui/index.html",
        ):
            p = PROJECT_ROOT / rel
            self.assertTrue(p.is_file(), msg=f"Missing Windows port artifact: {p}")

        for script_rel in ("windows/installer.nsi", "windows/launcher_win.c"):
            txt = (PROJECT_ROOT / script_rel).read_text(encoding="utf-8").lower()
            self.assertNotIn("executionpolicy bypass", txt, msg=f"Found AV trigger in {script_rel}")
            self.assertNotIn("powershell.exe", txt, msg=f"Found powershell.exe call in {script_rel}")

        for pkg_rel in (
            "dist/Audio-Note-Monitor-Windows-Setup.exe",
            "dist/Audio-Note-Monitor-Windows-Portable.zip",
        ):
            pkg_p = PROJECT_ROOT / pkg_rel
            self.assertGreater(
                pkg_p.stat().st_size,
                100 * 1024 * 1024,
                msg=f"Self-contained Windows package too small (<100MB): {pkg_p}",
            )

        for exe_rel in (
            "windows/Audio Note Monitor.exe",
            "dist/Audio-Note-Monitor-Windows/Audio Note Monitor.exe",
            "dist/Audio-Note-Monitor-Windows-Setup.exe",
        ):
            exe_p = PROJECT_ROOT / exe_rel
            self.assertGreater(exe_p.stat().st_size, 100_000, msg=f"EXE too small: {exe_p}")
            with open(exe_p, "rb") as fh:
                self.assertEqual(fh.read(2), b"MZ", msg=f"Not a valid PE MZ header: {exe_p}")

        with zipfile.ZipFile(PROJECT_ROOT / "dist" / "Audio-Note-Monitor-Windows-Portable.zip", "r") as zf:
            names = set(zf.namelist())
            for expected in (
                "Audio-Note-Monitor-Windows/main.py",
                "Audio-Note-Monitor-Windows/Audio Note Monitor.exe",
                "Audio-Note-Monitor-Windows/windows/AppIcon.ico",
                "Audio-Note-Monitor-Windows/Install & Launch (Windows).bat",
                "Audio-Note-Monitor-Windows/runtime/pythonw.exe",
                "Audio-Note-Monitor-Windows/runtime/msvcp140.dll",
                "Audio-Note-Monitor-Windows/runtime/Lib/site-packages/webview/__init__.py",
                "Audio-Note-Monitor-Windows/runtime/Lib/site-packages/proxy_tools/__init__.py",
                "Audio-Note-Monitor-Windows/bin/ffmpeg.exe",
                "Audio-Note-Monitor-Windows/bin/ffprobe.exe",
                "Audio-Note-Monitor-Windows/bin/deno.exe",
                "Audio-Note-Monitor-Windows/anm2/webui/index.html",
            ):
                self.assertIn(expected, names, msg=f"Missing from portable ZIP: {expected}")

    def test_macos_dmg_installer_verified(self) -> None:
        dmg = PROJECT_ROOT / "dist" / "Audio-Note-Monitor-macOS.dmg"
        self.assertTrue(dmg.is_file(), msg=f"Missing macOS DMG installer: {dmg}")
        self.assertGreater(
            dmg.stat().st_size,
            100 * 1024 * 1024,
            msg=f"Self-contained macOS DMG too small (<100MB): {dmg}",
        )
        if sys.platform == "darwin":
            r = subprocess.run(
                ["hdiutil", "verify", str(dmg)],
                capture_output=True,
                text=True,
                timeout=120,
            )
            self.assertEqual(r.returncode, 0, msg=r.stderr + r.stdout)


if __name__ == "__main__":
    unittest.main()
