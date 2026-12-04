"""
Native Windows 10 / Windows 11 DWM Acrylic & Mica Liquid Glass window bridge.

Uses Win32 Desktop Window Manager (`dwmapi.dll`) and `user32.dll` via `ctypes`:
- Immersive Dark Mode titlebar (`DWMWA_USE_IMMERSIVE_DARK_MODE = 20`)
- Native rounded window & popup corners (`DWMWA_WINDOW_CORNER_PREFERENCE = 33`)
- Seamless client frame extension (`DwmExtendFrameIntoClientArea`)
- Windows 11 22H2+ Desktop Acrylic (`DWMWA_SYSTEMBACKDROP_TYPE = 38`, `DWMSBT_TRANSIENTWINDOW = 3`)
- Windows 10 / 21H2 fallback via `SetWindowCompositionAttribute` (`ACCENT_ENABLE_ACRYLICBLURBEHIND = 4`)

Safe no-op (`"software"`) on non-Windows platforms or headless `offscreen` tests.
"""

from __future__ import annotations

import ctypes
import logging
import sys
from ctypes import POINTER, Structure, byref, c_int, c_size_t, c_uint, c_void_p, sizeof

from PyQt6.QtWidgets import QApplication, QWidget

logger = logging.getLogger(__name__)

# DWM Window Attributes
DWMWA_USE_IMMERSIVE_DARK_MODE_OLD = 19
DWMWA_USE_IMMERSIVE_DARK_MODE = 20
DWMWA_WINDOW_CORNER_PREFERENCE = 33
DWMWA_BORDER_COLOR = 34
DWMWA_SYSTEMBACKDROP_TYPE = 38

# DWM Corner Preferences (Windows 11+)
DWMWCP_ROUND = 2
DWMWCP_ROUNDSMALL = 3

# DWM System Backdrop Types (Windows 11 22H2+)
DWMSBT_MAINWINDOW = 2       # Mica
DWMSBT_TRANSIENTWINDOW = 3  # Desktop Acrylic (closest optical match to Apple Liquid Glass)
DWMSBT_TABBEDWINDOW = 4     # Mica Alt

# Windows 10 / 11 SetWindowCompositionAttribute fallback constants
WCA_ACCENT_POLICY = 19
ACCENT_ENABLE_BLURBEHIND = 3
ACCENT_ENABLE_ACRYLICBLURBEHIND = 4


class _MARGINS(Structure):
    _fields_ = [
        ("cxLeftWidth", c_int),
        ("cxRightWidth", c_int),
        ("cyTopHeight", c_int),
        ("cyBottomHeight", c_int),
    ]


class _ACCENT_POLICY(Structure):
    _fields_ = [
        ("AccentState", c_int),
        ("AccentFlags", c_uint),
        ("GradientColor", c_uint),
        ("AnimationId", c_int),
    ]


class _WINDOWCOMPOSITIONATTRIBDATA(Structure):
    _fields_ = [
        ("Attrib", c_int),
        ("pvData", c_void_p),
        ("cbData", c_size_t),
    ]


def apply_windows_glass(
    window: QWidget,
    *,
    dark: bool = True,
    corner_radius: float = 16.0,
) -> str:
    """
    Attach native Windows 11 Desktop Acrylic (or Windows 10 Composition Acrylic fallback)
    plus rounded corners and dark window chrome to `window`.

    Returns `"win11_acrylic"`, `"win11_mica"`, `"win10_acrylic"`, or `"software"`.
    Never raises on unsupported OS versions.
    """
    app = QApplication.instance()
    if sys.platform != "win32" or app is None or app.platformName() == "offscreen":
        return "software"

    try:
        hwnd = int(window.winId())
        if not hwnd:
            return "software"

        dwmapi = ctypes.windll.dwmapi  # type: ignore[attr-defined]
        user32 = ctypes.windll.user32  # type: ignore[attr-defined]

        # 1. Immersive Dark Titlebar
        dark_val = c_int(1 if dark else 0)
        hr_dark = dwmapi.DwmSetWindowAttribute(
            c_void_p(hwnd),
            c_int(DWMWA_USE_IMMERSIVE_DARK_MODE),
            byref(dark_val),
            c_int(sizeof(dark_val)),
        )
        if hr_dark != 0:
            dwmapi.DwmSetWindowAttribute(
                c_void_p(hwnd),
                c_int(DWMWA_USE_IMMERSIVE_DARK_MODE_OLD),
                byref(dark_val),
                c_int(sizeof(dark_val)),
            )

        # 2. Native Rounded Window / Popup Corners (Windows 11)
        corner_pref = c_int(DWMWCP_ROUND if corner_radius >= 10.0 else DWMWCP_ROUNDSMALL)
        dwmapi.DwmSetWindowAttribute(
            c_void_p(hwnd),
            c_int(DWMWA_WINDOW_CORNER_PREFERENCE),
            byref(corner_pref),
            c_int(sizeof(corner_pref)),
        )

        # 3. Extend sheet of glass across the entire client area so Qt's translucent
        #    Liquid Glass surfaces composite directly over live desktop refraction
        margins = _MARGINS(-1, -1, -1, -1)
        dwmapi.DwmExtendFrameIntoClientArea(c_void_p(hwnd), byref(margins))

        # 4. Windows 11 22H2+ Native Desktop Acrylic Backdrop
        backdrop = c_int(DWMSBT_TRANSIENTWINDOW)
        hr_acrylic = dwmapi.DwmSetWindowAttribute(
            c_void_p(hwnd),
            c_int(DWMWA_SYSTEMBACKDROP_TYPE),
            byref(backdrop),
            c_int(sizeof(backdrop)),
        )
        if hr_acrylic == 0:
            window._win_glass_mode = "win11_acrylic"  # type: ignore[attr-defined]
            return "win11_acrylic"

        # Fallback 4b: Windows 11 Mica
        mica = c_int(DWMSBT_MAINWINDOW)
        hr_mica = dwmapi.DwmSetWindowAttribute(
            c_void_p(hwnd),
            c_int(DWMWA_SYSTEMBACKDROP_TYPE),
            byref(mica),
            c_int(sizeof(mica)),
        )
        if hr_mica == 0:
            window._win_glass_mode = "win11_mica"  # type: ignore[attr-defined]
            return "win11_mica"

        # 5. Windows 10 / 21H2 Composition Acrylic Blur Behind Fallback
        set_wca = getattr(user32, "SetWindowCompositionAttribute", None)
        if set_wca is not None:
            set_wca.argtypes = [c_void_p, POINTER(_WINDOWCOMPOSITIONATTRIBDATA)]
            set_wca.restype = c_int
            # AABBGGRR subtle dark obsidian-rose translucent tint (alpha 0x58)
            accent = _ACCENT_POLICY(
                AccentState=ACCENT_ENABLE_ACRYLICBLURBEHIND,
                AccentFlags=2,
                GradientColor=0x58160E14,
                AnimationId=0,
            )
            data = _WINDOWCOMPOSITIONATTRIBDATA(
                Attrib=WCA_ACCENT_POLICY,
                pvData=ctypes.cast(byref(accent), c_void_p),
                cbData=sizeof(accent),
            )
            if set_wca(c_void_p(hwnd), byref(data)):
                window._win_glass_mode = "win10_acrylic"  # type: ignore[attr-defined]
                return "win10_acrylic"

        return "software"
    except Exception as e:
        logger.debug("Windows DWM glass setup skipped cleanly: %s", e)
        return "software"
