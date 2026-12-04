"""
Apple macOS Tahoe Liquid Glass Dark Theme — Crystal Obsidian & Luminous Rose.

Follows Apple's Liquid Glass Human Interface Guidelines:
- Navigation & control surfaces use crystal-clear neutral dark optical glass
  with directional white micro-specular rims (never muddy tinted backgrounds).
- Content wells (pitch plots, lists, text inputs) sit in deep high-contrast
  obsidian-slate recesses (#080A10) for effortless legibility.
- Typography uses neutral crisp Apple hierarchy (#F8FAFC / #A8B3C7 / #6E788C),
  reserving luminous Rose-Pink (#FF7EB6 / #FFB3D1) strictly for focal accents,
  active states, primary CTAs, and vocal pitch contours.
"""

from __future__ import annotations

import sys
from dataclasses import dataclass
from pathlib import Path

from PyQt6.QtGui import QColor, QFont, QPalette
from PyQt6.QtWidgets import QApplication

UI_FONT_NAME = "Segoe UI" if sys.platform == "win32" else "Helvetica Neue"
FONT_FAMILY = (
    '"Segoe UI", "Arial", sans-serif'
    if sys.platform == "win32"
    else '"Helvetica Neue", "Arial"'
)
MONO_FONT_STACK = (
    "Consolas, 'Cascadia Mono', monospace"
    if sys.platform == "win32"
    else "Menlo, Monaco, monospace"
)


@dataclass(frozen=True)
class ThemeTokens:
    dark: bool
    window_frost_qss: str
    dialog_frost_qss: str
    msgbox_bg: str
    surface_card: str
    surface_blush: str
    surface_input: str
    border_glass: str
    border_hex: str
    border_subtle: str
    plot_bg: str
    plot_grid: str
    plot_guide: str
    axis_line: str
    playhead_gold: str
    text_primary: str
    text_secondary: str
    text_muted: str
    accent_pink: str
    accent_soft: str
    accent_rose: str
    accent_dim: str
    cta_bg: str
    cta_hover: str
    cta_pressed: str
    cta_stop: str
    cta_text: str
    in_tune: str
    warn_amber: str
    err_rose: str
    btn_bg: str
    btn_hover: str
    btn_pressed: str
    btn_checked_bg: str
    btn_disabled_bg: str
    btn_disabled_border: str
    mono_bg: str
    list_bg: str
    list_hover: str
    list_selected: str
    slider_track: str
    slider_handle: str
    progress_bg: str
    danger_bg: str
    danger_border: str
    danger_text: str
    danger_hover: str
    card_top_rgba: tuple[int, int, int, int]
    card_bottom_rgba: tuple[int, int, int, int]
    card_border_rgba: tuple[int, int, int, int]
    card_specular_rgba: tuple[int, int, int, int]
    spec_brush_rgba: tuple[int, int, int, int]
    tag_fill_rgba: tuple[int, int, int, int]
    plot_well_rgba: tuple[int, int, int, int]
    plot_guide_rgba: tuple[int, int, int, int]
    axis_rgba: tuple[int, int, int, int]


DARK_THEME = ThemeTokens(
    dark=True,
    window_frost_qss="rgba(10, 12, 18, 88)",
    dialog_frost_qss=(
        "qlineargradient(x1:0, y1:0, x2:1, y2:1,"
        " stop:0 rgba(14, 17, 26, 212), stop:1 rgba(10, 12, 19, 224))"
    ),
    msgbox_bg="#10131C",
    surface_card="#161A26",
    surface_blush="#1E2333",
    surface_input="rgba(7, 9, 15, 162)",
    border_glass="rgba(255, 255, 255, 46)",
    border_hex="#3B4358",
    border_subtle="rgba(255, 255, 255, 24)",
    plot_bg="#080A10",
    plot_grid="#151925",
    plot_guide="#22293A",
    axis_line="#333C52",
    playhead_gold="#FBBF24",
    text_primary="#F8FAFC",
    text_secondary="#A8B3C7",
    text_muted="#6E788C",
    accent_pink="#FF7EB6",
    accent_soft="#FFB3D1",
    accent_rose="#FFE4EF",
    accent_dim="#E05692",
    cta_bg="rgba(244, 102, 162, 168)",
    cta_hover="rgba(255, 126, 182, 192)",
    cta_pressed="rgba(208, 72, 132, 178)",
    cta_stop="rgba(239, 68, 102, 168)",
    cta_text="#FFFFFF",
    in_tune="#34D399",
    warn_amber="#FBBF24",
    err_rose="#FB7185",
    btn_bg="rgba(255, 255, 255, 18)",
    btn_hover="rgba(255, 255, 255, 30)",
    btn_pressed="rgba(255, 255, 255, 44)",
    btn_checked_bg="rgba(255, 126, 182, 58)",
    btn_disabled_bg="rgba(255, 255, 255, 7)",
    btn_disabled_border="rgba(255, 255, 255, 16)",
    mono_bg="rgba(255, 255, 255, 16)",
    list_bg="rgba(255, 255, 255, 12)",
    list_hover="rgba(255, 255, 255, 28)",
    list_selected="rgba(255, 134, 188, 68)",
    slider_track="rgba(255, 255, 255, 32)",
    slider_handle="#FFFFFF",
    progress_bg="rgba(255, 255, 255, 18)",
    danger_bg="rgba(244, 63, 94, 34)",
    danger_border="rgba(251, 113, 133, 105)",
    danger_text="#FDA4AF",
    danger_hover="rgba(244, 63, 94, 68)",
    card_top_rgba=(255, 255, 255, 28),
    card_bottom_rgba=(14, 17, 25, 108),
    card_border_rgba=(255, 255, 255, 64),
    card_specular_rgba=(255, 255, 255, 185),
    spec_brush_rgba=(255, 126, 182, 68),
    tag_fill_rgba=(24, 14, 24, 224),
    plot_well_rgba=(28, 12, 26, 56),
    plot_guide_rgba=(255, 192, 222, 46),
    axis_rgba=(255, 210, 232, 74),
)

LIGHT_THEME = DARK_THEME
_DARK = True

# Backwards-compatible module constants
PLOT_BG = DARK_THEME.plot_bg
PLOT_GRID = DARK_THEME.plot_grid
PLOT_GUIDE = DARK_THEME.plot_guide
PLAYHEAD_GOLD = DARK_THEME.playhead_gold
TEXT_PRIMARY = DARK_THEME.text_primary
TEXT_SECONDARY = DARK_THEME.text_secondary
TEXT_MUTED = DARK_THEME.text_muted
ACCENT_PINK = DARK_THEME.accent_pink
ACCENT_SOFT = DARK_THEME.accent_soft
ACCENT_ROSE = DARK_THEME.accent_rose
ACCENT_DIM = DARK_THEME.accent_dim
IN_TUNE = DARK_THEME.in_tune
WARN_AMBER = DARK_THEME.warn_amber
ERR_ROSE = DARK_THEME.err_rose


def is_dark_mode() -> bool:
    return True


def get_theme() -> ThemeTokens:
    return DARK_THEME


def apply_theme(app: QApplication, *, dark: bool = True) -> None:  # noqa: ARG001
    """Apply Fusion style, OS-native font substitutions, and Apple Liquid Glass Dark QSS."""
    global _DARK
    _DARK = True
    t = DARK_THEME

    for alias in ("Sans Serif", "sans-serif", "-apple-system", "BlinkMacSystemFont", "Segoe UI", "Helvetica Neue"):
        if alias != UI_FONT_NAME:
            QFont.insertSubstitution(alias, UI_FONT_NAME)
    app.setFont(QFont(UI_FONT_NAME, 10 if sys.platform == "win32" else 13))
    app.setStyle("Fusion")

    pal = QPalette()
    pal.setColor(QPalette.ColorRole.Window, QColor(10, 12, 18, 175))
    pal.setColor(QPalette.ColorRole.WindowText, QColor(t.text_primary))
    pal.setColor(QPalette.ColorRole.Base, QColor(t.surface_card))
    pal.setColor(QPalette.ColorRole.AlternateBase, QColor(t.surface_blush))
    pal.setColor(QPalette.ColorRole.ToolTipBase, QColor(t.surface_card))
    pal.setColor(QPalette.ColorRole.ToolTipText, QColor(t.text_primary))
    pal.setColor(QPalette.ColorRole.Text, QColor(t.text_primary))
    pal.setColor(QPalette.ColorRole.Button, QColor(t.surface_card))
    pal.setColor(QPalette.ColorRole.ButtonText, QColor(t.text_primary))
    pal.setColor(QPalette.ColorRole.BrightText, QColor(t.accent_pink))
    pal.setColor(QPalette.ColorRole.Highlight, QColor(255, 126, 182, 145))
    pal.setColor(QPalette.ColorRole.HighlightedText, QColor("#FFFFFF"))
    pal.setColor(QPalette.ColorRole.PlaceholderText, QColor(t.text_muted))
    app.setPalette(pal)

    disabled_cta_bg = "rgba(255, 255, 255, 12)"
    disabled_cta_bd = "rgba(255, 255, 255, 22)"
    disabled_cta_fg = "#6E788C"
    checked_fg = "#FFFFFF"
    combo_bg = "#131722"
    check_png = Path(__file__).resolve().parent / "checkmark.png"
    check_img_qss = f'image: url("{check_png.as_posix()}");' if check_png.exists() else ""

    qss = f"""
    QMainWindow {{
        background: transparent;
        color: {t.text_primary};
        font-family: {FONT_FAMILY};
    }}
    QWidget#MainShell {{
        background: {t.window_frost_qss};
        color: {t.text_primary};
        font-family: {FONT_FAMILY};
    }}
    QWidget#DialogShell {{
        background: {t.dialog_frost_qss};
        color: {t.text_primary};
        font-family: {FONT_FAMILY};
    }}
    QDialog, QMessageBox {{
        background: {t.msgbox_bg};
        color: {t.text_primary};
        font-family: {FONT_FAMILY};
    }}
    QWidget {{
        color: {t.text_primary};
        font-family: {FONT_FAMILY};
    }}
    QLabel {{
        background: transparent;
    }}
    QLabel#AppTitle {{
        font-size: 19px;
        font-weight: 700;
        color: {t.text_primary};
        letter-spacing: -0.2px;
    }}
    QLabel#SectionLabel {{
        font-size: 10.5px;
        font-weight: 700;
        color: {t.text_secondary};
        letter-spacing: 0.7px;
        text-transform: uppercase;
    }}
    QLabel#CategoryPill {{
        background: rgba(255, 255, 255, 14);
        border: 1px solid rgba(255, 255, 255, 28);
        border-radius: 8px;
        padding: 2px 7px;
        font-size: 10px;
        font-weight: 700;
        color: {t.text_secondary};
        letter-spacing: 0.6px;
    }}
    QLabel#MutedLabel {{
        font-size: 12px;
        color: {t.text_secondary};
    }}
    QLabel#TrackTitle {{
        font-size: 15px;
        font-weight: 700;
        color: {t.text_primary};
        letter-spacing: -0.1px;
    }}
    QLabel#HeroNote {{
        font-size: 46px;
        font-weight: 800;
        color: {t.accent_pink};
    }}
    QLabel#HeroHz {{
        font-size: 32px;
        font-weight: 700;
        color: {t.text_primary};
    }}
    QLabel#MonoBadge {{
        background: {t.mono_bg};
        border: 1px solid {t.border_subtle};
        border-radius: 9px;
        padding: 3px 8px;
        font-family: {MONO_FONT_STACK};
        font-size: 11.5px;
        font-weight: 600;
        color: {t.text_primary};
    }}

    /* Neutral Crystal Apple Liquid Glass Capsule Buttons */
    QPushButton {{
        background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
            stop:0 rgba(255, 255, 255, 26),
            stop:0.5 rgba(255, 255, 255, 14),
            stop:1 rgba(255, 255, 255, 19));
        border: 1px solid rgba(255, 255, 255, 52);
        border-radius: 14px;
        padding: 6px 12px;
        color: {t.text_primary};
        font-size: 12.5px;
        font-weight: 600;
    }}
    QPushButton:hover {{
        background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
            stop:0 rgba(255, 255, 255, 38),
            stop:0.5 rgba(255, 255, 255, 22),
            stop:1 rgba(255, 255, 255, 28));
        border-color: rgba(255, 255, 255, 92);
    }}
    QPushButton:pressed {{
        background: rgba(255, 255, 255, 42);
        border-color: rgba(255, 255, 255, 115);
    }}
    QPushButton:checked {{
        background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
            stop:0 rgba(255, 142, 192, 78),
            stop:0.5 rgba(244, 102, 162, 52),
            stop:1 rgba(224, 82, 144, 64));
        border: 1px solid rgba(255, 192, 220, 148);
        color: {checked_fg};
    }}
    QPushButton:disabled {{
        background: {t.btn_disabled_bg};
        border-color: {t.btn_disabled_border};
        color: {t.text_muted};
    }}

    /* Apple tintProminence Tinted Liquid Glass Primary CTA Capsule */
    QPushButton#PrimaryCTA {{
        background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
            stop:0 rgba(255, 150, 196, 192),
            stop:0.48 rgba(240, 96, 156, 168),
            stop:1 rgba(214, 70, 130, 182));
        border: 1px solid rgba(255, 222, 238, 185);
        border-radius: 14px;
        padding: 6px 14px;
        color: {t.cta_text};
        font-weight: 700;
    }}
    QPushButton#PrimaryCTA:hover {{
        background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
            stop:0 rgba(255, 168, 208, 214),
            stop:0.48 rgba(248, 110, 168, 188),
            stop:1 rgba(226, 82, 142, 198));
        border-color: rgba(255, 240, 248, 220);
    }}
    QPushButton#PrimaryCTA:pressed {{
        background: {t.cta_pressed};
    }}
    QPushButton#PrimaryCTA[running="true"] {{
        background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
            stop:0 rgba(251, 113, 133, 188),
            stop:1 rgba(205, 48, 78, 174));
        border-color: rgba(255, 205, 215, 190);
        color: #FFFFFF;
    }}
    QPushButton#PrimaryCTA:disabled {{
        background: {disabled_cta_bg};
        border-color: {disabled_cta_bd};
        color: {disabled_cta_fg};
    }}

    QPushButton#DangerPill {{
        background: {t.danger_bg};
        border: 1px solid {t.danger_border};
        border-radius: 14px;
        color: {t.danger_text};
        padding: 6px 12px;
        font-weight: 600;
    }}
    QPushButton#DangerPill:hover {{
        background: {t.danger_hover};
        border-color: {t.err_rose};
    }}
    QPushButton#DangerPill:disabled {{
        background: {t.btn_disabled_bg};
        border-color: {t.btn_disabled_border};
        color: {t.text_muted};
    }}

    /* Recessed Dark Content Wells for Inputs & Comboboxes (HIG Content Rule) */
    QLineEdit, QAbstractSpinBox {{
        background: {t.surface_input};
        border: 1px solid rgba(255, 255, 255, 34);
        border-radius: 12px;
        padding: 6px 12px;
        color: {t.text_primary};
        selection-background-color: rgba(255, 126, 182, 135);
        selection-color: #FFFFFF;
    }}
    QLineEdit:focus, QAbstractSpinBox:focus {{
        border: 1.5px solid {t.accent_pink};
        background: rgba(12, 15, 24, 195);
    }}

    QComboBox {{
        background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
            stop:0 rgba(255, 255, 255, 24),
            stop:0.5 rgba(255, 255, 255, 13),
            stop:1 rgba(255, 255, 255, 18));
        border: 1px solid rgba(255, 255, 255, 58);
        border-radius: 12px;
        padding: 5px 12px;
        min-height: 20px;
        color: {t.text_primary};
        font-weight: 600;
    }}
    QComboBox:hover {{
        border-color: rgba(255, 255, 255, 102);
        background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
            stop:0 rgba(255, 255, 255, 36),
            stop:0.5 rgba(255, 255, 255, 20),
            stop:1 rgba(255, 255, 255, 26));
    }}
    QComboBox::drop-down {{
        border: none;
        width: 24px;
    }}
    QComboBox QAbstractItemView {{
        background: transparent;
        border: none;
        border-radius: 12px;
        padding: 3px;
        color: {t.text_primary};
        selection-background-color: {t.list_selected};
        selection-color: #FFFFFF;
        outline: none;
    }}

    /* Luminous Rose-Pink Sliders with macOS Tahoe Capsule Glass Thumb */
    QSlider::groove:horizontal {{
        height: 6px;
        background: {t.slider_track};
        border-radius: 3px;
    }}
    QSlider::sub-page:horizontal {{
        background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #E05692, stop:1 #FF85B8);
        border-radius: 3px;
    }}
    QSlider::handle:horizontal {{
        background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #FFFFFF, stop:1 #E8ECF4);
        border: 1px solid rgba(255, 255, 255, 230);
        width: 18px;
        margin: -5px 0;
        border-radius: 8px;
    }}
    QSlider::handle:horizontal:hover {{
        border-color: {t.accent_pink};
        background: #FFFFFF;
    }}

    /* Sleek Modern Progress Track */
    QProgressBar {{
        border: none;
        border-radius: 4px;
        background: {t.progress_bg};
        text-align: center;
        color: {t.text_primary};
        font-size: 10px;
        font-weight: 700;
    }}
    QProgressBar::chunk {{
        background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #E05692, stop:0.5 #FF7EB6, stop:1 #FFB3D1);
        border-radius: 4px;
    }}

    /* Translucent Apple Liquid Glass List Menus */
    QListWidget {{
        background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
            stop:0 rgba(255, 255, 255, 20),
            stop:0.45 rgba(18, 16, 26, 68),
            stop:1 rgba(255, 174, 212, 16));
        border: 1px solid rgba(255, 255, 255, 52);
        border-radius: 14px;
        padding: 5px;
        color: {t.text_primary};
        outline: none;
    }}
    QListWidget::item {{
        padding: 8px 10px;
        border-radius: 9px;
        margin: 1px 0px;
        border: 1px solid transparent;
    }}
    QListWidget::item:hover {{
        background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
            stop:0 rgba(255, 255, 255, 34),
            stop:1 rgba(255, 205, 228, 22));
        border: 1px solid rgba(255, 255, 255, 68);
    }}
    QListWidget::item:selected {{
        background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
            stop:0 rgba(255, 148, 198, 86),
            stop:1 rgba(232, 88, 150, 68));
        border: 1px solid rgba(255, 206, 230, 156);
        color: #FFFFFF;
        font-weight: 600;
    }}

    /* Checkboxes */
    QCheckBox {{
        spacing: 8px;
        color: {t.text_primary};
        font-weight: 500;
    }}
    QCheckBox::indicator {{
        width: 18px;
        height: 18px;
        border-radius: 6px;
        border: 1.5px solid rgba(255, 255, 255, 64);
        background: rgba(255, 255, 255, 14);
    }}
    QCheckBox::indicator:checked {{
        background: {t.cta_bg};
        border-color: {t.accent_pink};
        {check_img_qss}
    }}

    /* Subtle Glass Splitter Handle */
    QSplitter::handle {{
        background: rgba(255, 255, 255, 32);
        width: 3px;
        border-radius: 1px;
        margin: 10px 2px;
    }}

    /* Minimal macOS-Style Scrollbars */
    QScrollBar:vertical {{
        background: transparent;
        width: 8px;
        margin: 4px 1px;
    }}
    QScrollBar::handle:vertical {{
        background: rgba(255, 255, 255, 56);
        border-radius: 4px;
        min-height: 28px;
    }}
    QScrollBar::handle:vertical:hover {{
        background: rgba(255, 255, 255, 105);
    }}
    QScrollBar:horizontal {{
        background: transparent;
        height: 8px;
        margin: 1px 4px;
    }}
    QScrollBar::handle:horizontal {{
        background: rgba(255, 255, 255, 56);
        border-radius: 4px;
        min-width: 28px;
    }}
    QScrollBar::handle:horizontal:hover {{
        background: rgba(255, 255, 255, 105);
    }}
    QScrollBar::add-line, QScrollBar::sub-line,
    QScrollBar::add-page, QScrollBar::sub-page {{
        background: none;
        width: 0px;
        height: 0px;
    }}

    /* Tooltips */
    QToolTip {{
        background: {combo_bg};
        color: {t.text_primary};
        border: 1px solid rgba(255, 255, 255, 58);
        border-radius: 9px;
        padding: 6px 10px;
        font-size: 12px;
    }}
    """
    app.setStyleSheet(qss)
