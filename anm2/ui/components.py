"""Shared pyqtgraph pitch axes, pan-aware viewbox, and translucent Liquid Glass chart styling."""

from __future__ import annotations

import numpy as np
import pyqtgraph as pg
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor, QFont
from PyQt6.QtWidgets import QFrame
from pyqtgraph import AxisItem

from anm2.core.notes import (
    MIDI_MAX,
    MIDI_MIN,
    is_c_note,
    midi_to_frequency,
    midi_to_note_name,
)

from .theme import UI_FONT_NAME, get_theme


def _midi_ticks_for_size(minVal: float, maxVal: float, size: float) -> list[int]:
    lo = max(MIDI_MIN, int(np.floor(minVal)))
    hi = min(MIDI_MAX, int(np.ceil(maxVal)))
    if lo > hi:
        return []
    px_per_st = float(size) / max(1.0, float(maxVal - minVal))
    if px_per_st >= 13.5:
        return list(range(lo, hi + 1))
    if px_per_st >= 6.8:
        return [m for m in range(lo, hi + 1) if (m % 12) in (0, 2, 4, 7, 9)]
    if px_per_st >= 2.2:
        return [m for m in range(lo, hi + 1) if (m % 12) in (0, 7)]
    return [m for m in range(lo, hi + 1) if is_c_note(m)]


class NoteAxis(AxisItem):
    """Inner right Y-axis: musical note names."""

    def tickValues(self, minVal, maxVal, size):  # noqa: N802
        ticks = _midi_ticks_for_size(minVal, maxVal, size)
        return [(1.0, ticks)] if ticks else []

    def tickStrings(self, values, scale, spacing):  # noqa: N802, ARG002
        out = []
        for v in values:
            m = int(round(v))
            out.append(midi_to_note_name(m) if MIDI_MIN <= m <= MIDI_MAX else "")
        return out


class HzAxis(AxisItem):
    """Outer right Y-axis: frequency in Hz aligned to MIDI scale."""

    def tickValues(self, minVal, maxVal, size):  # noqa: N802
        ticks = _midi_ticks_for_size(minVal, maxVal, size)
        return [(1.0, ticks)] if ticks else []

    def tickStrings(self, values, scale, spacing):  # noqa: N802, ARG002
        out = []
        for v in values:
            m = int(round(v))
            if m < MIDI_MIN or m > MIDI_MAX:
                out.append("")
            else:
                hz = midi_to_frequency(m)
                out.append(f"{hz:.0f}" if hz >= 100 else f"{hz:.1f}")
        return out


class PanAwareViewBox(pg.ViewBox):
    """ViewBox reporting manual drag/wheel so live follow can pause cleanly."""

    def __init__(self, *args, on_user_view_change=None, **kwargs):
        super().__init__(*args, **kwargs)
        self._on_user_view_change = on_user_view_change
        self._user_panned = False

    def mouseDragEvent(self, ev, axis=None):  # noqa: N802
        super().mouseDragEvent(ev, axis)
        if self._on_user_view_change is not None and ev.isAccepted():
            self._user_panned = True
            self._on_user_view_change()

    def wheelEvent(self, ev, axis=None):  # noqa: N802
        super().wheelEvent(ev, axis)
        if self._on_user_view_change is not None:
            self._user_panned = True
            self._on_user_view_change()


def style_pitch_plot(
    plot_widget: pg.PlotWidget,
    vb: pg.ViewBox,
    hz_axis: AxisItem | None = None,
) -> None:
    """Configure translucent rose-kissed Liquid Glass PlotWidget and high-contrast axes."""
    th = get_theme()
    try:
        plot_widget.setFrameShape(QFrame.Shape.NoFrame)
        plot_widget.setStyleSheet("background: transparent; border: none;")
        plot_widget.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        vp = plot_widget.viewport()
        if vp is not None:
            vp.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
            vp.setAutoFillBackground(False)
    except Exception:
        pass

    plot_widget.setBackground(None)
    vb.setBackgroundColor(QColor(*th.plot_well_rgba))
    vb.border = pg.mkPen(color=QColor(255, 206, 230, 38), width=1.0)

    pi = plot_widget.getPlotItem()
    try:
        pi.setContentsMargins(4, 8, 4, 2)
    except Exception:
        pass

    axis_pen = pg.mkPen(color=QColor(*th.axis_rgba), width=1.0)
    tick_color = QColor("#EDE6EC")
    tick_font = QFont(UI_FONT_NAME)
    tick_font.setPixelSize(10)
    tick_font.setWeight(QFont.Weight.DemiBold)

    bottom_ax = pi.getAxis("bottom")
    if bottom_ax is not None:
        try:
            bottom_ax.enableAutoSIPrefix(False)
        except Exception:
            pass

    axes = [bottom_ax, pi.getAxis("right"), pi.getAxis("left")]
    if hz_axis is not None:
        axes.append(hz_axis)
    for ax in axes:
        if ax is None:
            continue
        ax.setPen(axis_pen)
        ax.setTextPen(tick_color)
        ax.setTickFont(tick_font)
        try:
            ax.label.setDefaultTextColor(tick_color)
        except Exception:
            pass

    if pi.titleLabel is not None:
        try:
            pi.titleLabel.item.setDefaultTextColor(tick_color)
        except Exception:
            pass
