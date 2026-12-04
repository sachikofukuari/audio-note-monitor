#!/usr/bin/env python3
"""
Audio Note Monitor V2.0 — Pastel Pink Liquid Glass Edition (macOS & Windows).
Fast, resilient entrypoint with rotating file logs and native OS Liquid Glass / Acrylic.
"""

from __future__ import annotations

import logging
import os
import sys
import traceback
from pathlib import Path


def _ensure_stdio_streams() -> None:
    """Under pythonw.exe on Windows sys.stdout/sys.stderr are None; redirect safely before imports."""
    if sys.stdout is not None and sys.stderr is not None:
        return
    try:
        if sys.platform == "win32":
            base = Path(os.environ.get("APPDATA") or (Path.home() / "AppData" / "Roaming"))
            log_dir = base / "AudioNoteMonitor"
        else:
            log_dir = Path.home() / "Library" / "Application Support" / "AudioNoteMonitor"
        log_dir.mkdir(parents=True, exist_ok=True)
        stdio_path = log_dir / "stdio.log"
        stream = open(stdio_path, "a", encoding="utf-8", errors="replace", buffering=1)
    except Exception:
        stream = open(os.devnull, "w", encoding="utf-8", errors="replace")
    if sys.stdout is None:
        sys.stdout = stream  # type: ignore[assignment]
    if sys.stderr is None:
        sys.stderr = stream  # type: ignore[assignment]


_ensure_stdio_streams()

from anm2.core.logging_setup import setup_logging
from anm2.core.paths import APP_SUPPORT, PROJECT_ROOT, ensure_dirs, ensure_runtime_path


def _show_windows_crash_dialog(exc: BaseException | str) -> None:
    """Write full traceback to %APPDATA%\\AudioNoteMonitorV2\\crash.log and show Win32 MessageBoxW."""
    if isinstance(exc, BaseException):
        tb_text = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
        summary = str(exc) or exc.__class__.__name__
    else:
        tb_text = str(exc)
        summary = str(exc)
    crash_path = APP_SUPPORT / "crash.log"
    try:
        ensure_dirs()
        with open(crash_path, "a", encoding="utf-8", errors="replace") as fh:
            fh.write("=== Audio Note Monitor Startup Crash ===\n")
            fh.write(tb_text + "\n")
    except Exception:
        pass
    try:
        logging.getLogger(__name__).critical("Fatal startup error: %s\n%s", summary, tb_text)
    except Exception:
        pass
    if sys.platform == "win32":
        try:
            import ctypes

            msg = (
                f"Audio Note Monitor failed to start:\n\n{summary}\n\n"
                f"Details were saved to:\n{crash_path}"
            )
            ctypes.windll.user32.MessageBoxW(None, msg, "Audio Note Monitor", 0x10)  # type: ignore[attr-defined]
        except Exception:
            pass


def _configure_windows_shell() -> None:
    """Register explicit Windows AppUserModelID so the taskbar uses AppIcon.ico."""
    if sys.platform != "win32":
        return
    try:
        import ctypes

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(  # type: ignore[attr-defined]
            "AudioNoteMonitor"
        )
    except Exception:
        pass


def main() -> int:
    try:
        ensure_runtime_path()
        setup_logging()
        _configure_windows_shell()

        force_pyqt = "--pyqt" in sys.argv or os.environ.get("ANM2_USE_PYQT") == "1"
        want_webui = (sys.platform == "win32" and not force_pyqt) or "--webui" in sys.argv
        if want_webui:
            try:
                from anm2.bridge.web_host import launch_windows_webui

                if launch_windows_webui():
                    return 0
            except Exception as e:
                logging.getLogger(__name__).warning(
                    "WebUI launch failed (%s); checking PyQt6 fallback", e, exc_info=True
                )

        try:
            from PyQt6.QtCore import Qt
            from PyQt6.QtGui import QIcon
            from PyQt6.QtWidgets import QApplication

            from anm2.ui.macos_glass import apply_macos_glass, prepare_translucent_window
            from anm2.ui.main_window import MonitorWindow
            from anm2.ui.theme import apply_theme
        except ImportError as exc:
            msg = (
                "No compatible desktop UI runtime (Edge WebView2, Microsoft Edge/Chrome, or PyQt6) "
                f"was found: {exc}"
            )
            logging.getLogger(__name__).error(msg)
            if sys.platform == "win32":
                _show_windows_crash_dialog(msg)
            return 1

        QApplication.setHighDpiScaleFactorRoundingPolicy(
            Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
        )

        qt_argv = list(sys.argv)
        if sys.platform == "darwin" and "-ApplePersistenceIgnoreState" not in qt_argv:
            qt_argv.extend(["-ApplePersistenceIgnoreState", "YES"])

        app = QApplication(qt_argv)
        app.setApplicationName("Audio Note Monitor")
        app.setOrganizationName("AudioNoteMonitor")

        for ico_rel in ("windows/AppIcon.ico", "AppIcon.ico"):
            ico_path = PROJECT_ROOT / ico_rel
            if ico_path.is_file():
                app.setWindowIcon(QIcon(str(ico_path)))
                break

        apply_theme(app, dark=True)

        win = MonitorWindow()
        prepare_translucent_window(win)
        win.show()

        glass_mode = apply_macos_glass(win, dark=True)
        logging.getLogger(__name__).info("Window shown (glass_mode=%s, dark=True)", glass_mode)

        return app.exec()
    except Exception as exc:
        _show_windows_crash_dialog(exc)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
