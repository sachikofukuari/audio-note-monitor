"""
Cross-platform native Liquid Glass window bridge:
- macOS Tahoe+: ARM64-safe AppKit `NSGlassEffectView` (with `NSVisualEffectView` fallback)
  inserted strictly below Qt's `QNSView` (`contentView`) inside `NSThemeFrame` with untinted
  adaptive Dark Aqua optical refraction and content lensing enabled.
- Windows 10/11: delegates to `anm2.ui.windows_glass.apply_windows_glass` (DWM Desktop Acrylic +
  Immersive Dark Mode + native rounded corners).
"""

from __future__ import annotations

import ctypes
import logging
import sys
from ctypes import CFUNCTYPE, c_bool, c_char_p, c_double, c_long, c_ulong, c_void_p

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication, QWidget

from .windows_glass import apply_windows_glass

logger = logging.getLogger(__name__)


class _NSRect(ctypes.Structure):
    _fields_ = [
        ("x", c_double),
        ("y", c_double),
        ("width", c_double),
        ("height", c_double),
    ]


def prepare_translucent_window(window: QWidget) -> None:
    """Configure Qt translucency before native macOS / Windows glass view attachment."""
    try:
        window.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
    except Exception:
        pass


def apply_macos_glass(
    window: QWidget,
    *,
    dark: bool = True,
    corner_radius: float = 16.0,
) -> str:
    """
    Attach or update native OS Liquid Glass backdrop on `window` (or popup panel):
    - macOS Cocoa: `NSGlassEffectView` / `NSVisualEffectView` strictly below `contentView`.
    - Windows 10/11: DWM Desktop Acrylic + rounded corners via `apply_windows_glass`.

    Returns one of: `"liquid_glass"`, `"visual_effect"`, `"win11_acrylic"`, `"win11_mica"`,
    `"win10_acrylic"`, or `"software"`. Never raises on unsupported OS versions.
    """
    if sys.platform == "win32":
        return apply_windows_glass(window, dark=dark, corner_radius=corner_radius)

    app = QApplication.instance()
    if sys.platform != "darwin" or app is None or app.platformName() != "cocoa":
        return "software"

    try:
        libobjc = ctypes.CDLL("/usr/lib/libobjc.A.dylib")
        ctypes.CDLL("/System/Library/Frameworks/AppKit.framework/AppKit")
    except Exception as e:
        logger.debug("AppKit not loadable: %s", e)
        return "software"

    try:
        libobjc.objc_getClass.restype = c_void_p
        libobjc.objc_getClass.argtypes = [c_char_p]
        libobjc.sel_registerName.restype = c_void_p
        libobjc.sel_registerName.argtypes = [c_char_p]
        libobjc.class_respondsToSelector.restype = c_bool
        libobjc.class_respondsToSelector.argtypes = [c_void_p, c_void_p]
        libobjc.object_getClass.restype = c_void_p
        libobjc.object_getClass.argtypes = [c_void_p]

        msg_ptr = CFUNCTYPE(c_void_p, c_void_p, c_void_p)(("objc_msgSend", libobjc))
        msg_ptr_str = CFUNCTYPE(c_void_p, c_void_p, c_void_p, c_char_p)(("objc_msgSend", libobjc))
        msg_ptr_ptr = CFUNCTYPE(c_void_p, c_void_p, c_void_p, c_void_p)(("objc_msgSend", libobjc))
        msg_void_ptr = CFUNCTYPE(None, c_void_p, c_void_p, c_void_p)(("objc_msgSend", libobjc))
        msg_void_bool = CFUNCTYPE(None, c_void_p, c_void_p, c_bool)(("objc_msgSend", libobjc))
        msg_void_long = CFUNCTYPE(None, c_void_p, c_void_p, c_long)(("objc_msgSend", libobjc))
        msg_void_ulong = CFUNCTYPE(None, c_void_p, c_void_p, c_ulong)(("objc_msgSend", libobjc))
        msg_void_double = CFUNCTYPE(None, c_void_p, c_void_p, c_double)(("objc_msgSend", libobjc))
        msg_rect = CFUNCTYPE(_NSRect, c_void_p, c_void_p)(("objc_msgSend", libobjc))
        msg_init_frame = CFUNCTYPE(c_void_p, c_void_p, c_void_p, _NSRect)(("objc_msgSend", libobjc))
        msg_add_subview = CFUNCTYPE(None, c_void_p, c_void_p, c_void_p, c_long, c_void_p)(
            ("objc_msgSend", libobjc)
        )

        def sel(name: bytes) -> c_void_p:
            return c_void_p(libobjc.sel_registerName(name))

        def cls(name: bytes) -> int | None:
            return libobjc.objc_getClass(name)

        def responds(obj_ptr: int, selector_bytes: bytes) -> bool:
            obj_cls = libobjc.object_getClass(c_void_p(obj_ptr))
            if not obj_cls:
                return False
            return bool(libobjc.class_respondsToSelector(c_void_p(obj_cls), sel(selector_bytes)))

        view_ptr = int(window.winId())
        if not view_ptr:
            return "software"

        ns_window = msg_ptr(c_void_p(view_ptr), sel(b"window"))
        if not ns_window:
            return "software"

        ns_string_cls = cls(b"NSString")
        ns_app_cls = cls(b"NSAppearance")
        ns_color_cls = cls(b"NSColor")
        appearance = None
        if ns_string_cls and ns_app_cls:
            app_name = b"NSAppearanceNameDarkAqua"
            app_str = msg_ptr_str(
                c_void_p(ns_string_cls), sel(b"stringWithUTF8String:"), app_name
            )
            appearance = msg_ptr_ptr(
                c_void_p(ns_app_cls), sel(b"appearanceNamed:"), c_void_p(app_str)
            )
            if appearance and responds(ns_window, b"setAppearance:"):
                msg_void_ptr(c_void_p(ns_window), sel(b"setAppearance:"), c_void_p(appearance))

        if responds(ns_window, b"setOpaque:"):
            msg_void_bool(c_void_p(ns_window), sel(b"setOpaque:"), False)
        if ns_color_cls and responds(ns_window, b"setBackgroundColor:"):
            clear = msg_ptr(c_void_p(ns_color_cls), sel(b"clearColor"))
            if clear:
                msg_void_ptr(c_void_p(ns_window), sel(b"setBackgroundColor:"), c_void_p(clear))
        if responds(ns_window, b"setTitlebarAppearsTransparent:"):
            msg_void_bool(c_void_p(ns_window), sel(b"setTitlebarAppearsTransparent:"), True)

        existing_view = getattr(window, "_macos_glass_view_ptr", None)
        existing_mode = getattr(window, "_macos_glass_mode", None)

        glass_cls = cls(b"NSGlassEffectView")
        mode = existing_mode or ("liquid_glass" if glass_cls else "visual_effect")

        if existing_view:
            effect_view = existing_view
        else:
            content_view = msg_ptr(c_void_p(ns_window), sel(b"contentView"))
            if not content_view:
                return "software"
            theme_frame = msg_ptr(c_void_p(content_view), sel(b"superview"))
            if not theme_frame:
                return "software"
            bounds = msg_rect(c_void_p(theme_frame), sel(b"bounds"))
            if bounds.width <= 0 or bounds.height <= 0:
                bounds = _NSRect(0.0, 0.0, float(max(40, window.width())), float(max(24, window.height())))

            effect_cls = glass_cls or cls(b"NSVisualEffectView")
            if not effect_cls:
                return "software"
            alloc_obj = msg_ptr(c_void_p(effect_cls), sel(b"alloc"))
            effect_view = msg_init_frame(c_void_p(alloc_obj), sel(b"initWithFrame:"), bounds)
            if not effect_view:
                return "software"

            if responds(effect_view, b"setAutoresizingMask:"):
                msg_void_ulong(c_void_p(effect_view), sel(b"setAutoresizingMask:"), 18)
            msg_add_subview(
                c_void_p(theme_frame),
                sel(b"addSubview:positioned:relativeTo:"),
                c_void_p(effect_view),
                -1,
                c_void_p(content_view),
            )
            window._macos_glass_view_ptr = effect_view  # type: ignore[attr-defined]
            window._macos_glass_mode = mode  # type: ignore[attr-defined]

        if appearance and responds(effect_view, b"setAppearance:"):
            msg_void_ptr(c_void_p(effect_view), sel(b"setAppearance:"), c_void_p(appearance))

        if mode == "liquid_glass":
            # Style 0 = Regular macOS Tahoe optical Liquid Glass
            if responds(effect_view, b"setStyle:"):
                msg_void_long(c_void_p(effect_view), sel(b"setStyle:"), 0)
            if responds(effect_view, b"setCornerRadius:"):
                msg_void_double(c_void_p(effect_view), sel(b"setCornerRadius:"), float(corner_radius))
            if responds(effect_view, b"setEffectIsInteractive:"):
                msg_void_bool(c_void_p(effect_view), sel(b"setEffectIsInteractive:"), True)
            if responds(effect_view, b"set_contentLensing:"):
                msg_void_bool(c_void_p(effect_view), sel(b"set_contentLensing:"), True)
            # Clear any artificial tint so Apple's native untinted chromatic refraction shines cleanly
            if responds(effect_view, b"setTintColor:"):
                msg_void_ptr(c_void_p(effect_view), sel(b"setTintColor:"), c_void_p(0))
        else:
            # Dark -> NSVisualEffectMaterialUnderWindowBackground / HUDWindow (13)
            if responds(effect_view, b"setMaterial:"):
                msg_void_long(c_void_p(effect_view), sel(b"setMaterial:"), 13)
            if responds(effect_view, b"setBlendingMode:"):
                msg_void_long(c_void_p(effect_view), sel(b"setBlendingMode:"), 0)
            if responds(effect_view, b"setState:"):
                msg_void_long(c_void_p(effect_view), sel(b"setState:"), 1)

        return mode
    except Exception as e:
        logger.debug("Liquid glass setup skipped cleanly: %s", e)
        return "software"


apply_window_glass = apply_macos_glass
