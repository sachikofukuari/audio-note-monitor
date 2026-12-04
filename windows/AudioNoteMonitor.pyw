#!/usr/bin/env python3
"""
Windowless Windows GUI entrypoint (.pyw) for Audio Note Monitor.
Launches directly via pythonw.exe without opening a command-prompt console window,
enabling Per-Monitor V2 High-DPI scaling and Windows taskbar icon identity.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
os.chdir(str(ROOT))

if sys.platform == "win32":
    try:
        import ctypes

        # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except Exception:
        pass
    try:
        import ctypes

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("AudioNoteMonitor")
    except Exception:
        pass

from main import _ensure_stdio_streams, _show_windows_crash_dialog, main

_ensure_stdio_streams()

if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SystemExit:
        raise
    except Exception as exc:
        _show_windows_crash_dialog(exc)
        raise SystemExit(1)
