"""
Apple macOS Tahoe Liquid Glass custom Qt widgets with 120+ FPS optical physics:
- GlassCard: 6-layer physical Liquid Glass (contact hairline, 4-stop refractive body
  with bottom caustic bounce, pointer-tracking radial specular lensing on control/focal
  surfaces, inner Fresnel dispersion ring, 135° dual-corner opposition specular bevel,
  and top meniscus arc).
- SegmentedTabBar: recessed dark glass capsule with a crystal-clear convex Liquid Glass
  sliding droplet thumb and 120+ FPS spring/hover physics.
- TuningMeter, LevelMeter, WarningBanner, StatusPill, GlassDivider.
"""

from __future__ import annotations

import math
import time

import numpy as np
from PyQt6.QtCore import (
    QEvent,
    QObject,
    QPointF,
    QRectF,
    QSize,
    QTimer,
    Qt,
    pyqtSignal,
)
from PyQt6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QFontMetrics,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QRadialGradient,
)
from PyQt6.QtWidgets import (
    QApplication,
    QComboBox,
    QFrame,
    QGraphicsDropShadowEffect,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QStyle,
    QStyledItemDelegate,
    QWidget,
)

from .animations import (
    PreciseAnimation120Hz,
    animate_widget_height,
    ease_out_back,
    ease_out_cubic,
)
from .macos_glass import apply_macos_glass
from .theme import UI_FONT_NAME, get_theme


def _is_offscreen() -> bool:
    app = QApplication.instance()
    return app is None or app.platformName() == "offscreen"


def make_glass_divider(*, height: int = 20) -> QFrame:
    """Create a crisp 1px vertical Liquid Glass group separator."""
    sep = QFrame()
    sep.setFixedSize(1, height)
    sep.setStyleSheet(
        "background: qlineargradient(x1:0, y1:0, x2:0, y2:1,"
        " stop:0 rgba(255, 255, 255, 10),"
        " stop:0.5 rgba(255, 255, 255, 58),"
        " stop:1 rgba(255, 255, 255, 14));"
        " border: none;"
    )
    return sep


def add_soft_shadow(
    widget: QWidget,
    *,
    blur: int = 24,
    y_offset: int = 6,
    alpha: int = 68,
) -> None:
    """Apply subtle elevation shadow to small floating pills (NEVER on PlotWidget containers)."""
    try:
        eff = QGraphicsDropShadowEffect(widget)
        eff.setBlurRadius(blur)
        eff.setOffset(0, y_offset)
        eff.setColor(QColor(0, 0, 0, alpha))
        widget.setGraphicsEffect(eff)
    except Exception:
        pass


class GlassCard(QFrame):
    """
    6-layer Apple macOS Tahoe Liquid Glass surface:
      - "default": crystal-clear neutral dark optical glass for navigation & control bars
      - "pink": focal glass lens with delicate rose-quartz internal caustic & active vocal bloom
      - "timeline": translucent rose-kissed smoked optical glass for readable pitch timelines
      - "recessed": calm obsidian-slate content well (for dialog info cards)
    """

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        radius: int = 18,
        shadow: bool = False,
        tint: str = "default",
    ) -> None:
        super().__init__(parent)
        self._radius = float(radius)
        self._tint = tint if tint in ("default", "pink", "timeline", "recessed") else "default"
        self._custom_colors = False
        self._tint_top = QColor(255, 255, 255, 26)
        self._tint_bottom = QColor(14, 17, 25, 110)
        self._border_color = QColor(255, 255, 255, 68)
        self._glow = 0.0
        self._glow_anim: PreciseAnimation120Hz | None = None

        # Interactive pointer specular lensing (enabled on control & focal cards; disabled on chart containers)
        self._interactive_lens = self._tint in ("default", "pink")
        self._hover_pos: QPointF | None = None
        self._hover_alpha = 0.0
        self._hover_anim: PreciseAnimation120Hz | None = None
        if self._interactive_lens:
            self.setMouseTracking(True)

        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        if shadow:
            add_soft_shadow(self)

    def set_active_glow(self, active: bool, *, duration_ms: int = 160) -> None:
        """Smoothly fade an active luminous rose inner bloom when monitoring starts/stops."""
        target = 1.0 if active else 0.0
        if self._glow_anim is not None:
            try:
                self._glow_anim.stop()
            except Exception:
                pass
        if _is_offscreen() or not self.isVisible():
            self._glow = target
            self.update()
            return
        anim = PreciseAnimation120Hz(
            self,
            duration_ms=max(80, int(duration_ms)),
            start_value=float(self._glow),
            end_value=target,
            easing=ease_out_cubic,
            interval_ms=4,
        )

        def _step(v: float) -> None:
            self._glow = float(v)
            self.update()

        anim.valueChanged.connect(_step)
        self._glow_anim = anim
        anim.start()

    def _animate_hover(self, target: float) -> None:
        if not self._interactive_lens:
            return
        if self._hover_anim is not None:
            try:
                self._hover_anim.stop()
            except Exception:
                pass
        if _is_offscreen() or not self.isVisible():
            self._hover_alpha = target
            self.update()
            return
        anim = PreciseAnimation120Hz(
            self,
            duration_ms=140,
            start_value=float(self._hover_alpha),
            end_value=target,
            easing=ease_out_cubic,
            interval_ms=4,
        )

        def _step(v: float) -> None:
            self._hover_alpha = float(v)
            self.update()

        anim.valueChanged.connect(_step)
        self._hover_anim = anim
        anim.start()

    def enterEvent(self, event) -> None:  # noqa: N802
        if self._interactive_lens:
            if hasattr(event, "position"):
                self._hover_pos = event.position()
            self._animate_hover(1.0)
        super().enterEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if self._interactive_lens:
            self._hover_pos = event.position()
            if self._hover_alpha > 0.01:
                self.update()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        if self._interactive_lens:
            self._animate_hover(0.0)
        super().leaveEvent(event)

    def paintEvent(self, event) -> None:  # noqa: N802, ARG002
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        w = float(self.width())
        h = float(self.height())
        if w < 4.0 or h < 4.0:
            p.end()
            return

        r = QRectF(1.0, 1.0, max(1.0, w - 2.0), max(1.0, h - 2.0))
        rad = min(self._radius, r.height() * 0.5, r.width() * 0.5)

        path = QPainterPath()
        path.addRoundedRect(r, rad, rad)

        if self._custom_colors:
            grad = QLinearGradient(r.left(), r.top(), r.left(), r.bottom())
            grad.setColorAt(0.0, self._tint_top)
            grad.setColorAt(1.0, self._tint_bottom)
            p.fillPath(path, QBrush(grad))
            p.setPen(QPen(self._border_color, 1.0))
            p.drawPath(path)

            inset = min(rad, 14.0)
            if r.width() > 2.0 * inset:
                spec_grad = QLinearGradient(r.left() + inset, r.top() + 1.0, r.right() - inset, r.top() + 1.0)
                spec_grad.setColorAt(0.0, QColor(255, 245, 225, 0))
                spec_grad.setColorAt(0.5, QColor(255, 248, 232, 145))
                spec_grad.setColorAt(1.0, QColor(255, 245, 225, 0))
                p.setPen(QPen(QBrush(spec_grad), 1.1))
                p.drawLine(QPointF(r.left() + inset, r.top() + 1.0), QPointF(r.right() - inset, r.top() + 1.0))
            p.end()
            return

        # Layer 1: Subtle outer ambient contact shadow ring (grounds floating glass lens)
        if self._tint != "recessed":
            outer_r = QRectF(0.4, 0.5, max(1.0, w - 0.8), max(1.0, h - 0.8))
            outer_path = QPainterPath()
            outer_path.addRoundedRect(outer_r, rad + 0.5, rad + 0.5)
            p.setPen(QPen(QColor(0, 0, 0, 95), 0.9))
            p.drawPath(outer_path)

        # Layer 2: Non-linear refractive optical body gradient (with bottom caustic bounce)
        body = QLinearGradient(r.left(), r.top(), r.left() + r.width() * 0.25, r.bottom())
        if self._tint == "pink":
            body.setColorAt(0.00, QColor(255, 196, 224, 34))
            body.setColorAt(0.28, QColor(255, 255, 255, 13))
            body.setColorAt(0.72, QColor(16, 18, 27, 96))
            body.setColorAt(1.00, QColor(255, 142, 194, 22))
        elif self._tint == "timeline":
            # Translucent rose-kissed smoked Liquid Glass: readable curves + live desktop refraction
            body.setColorAt(0.00, QColor(255, 196, 226, 40))
            body.setColorAt(0.24, QColor(46, 20, 38, 92))
            body.setColorAt(0.74, QColor(20, 11, 20, 114))
            body.setColorAt(1.00, QColor(255, 152, 202, 32))
        elif self._tint == "recessed":
            body.setColorAt(0.00, QColor(13, 16, 24, 168))
            body.setColorAt(0.50, QColor(9, 11, 17, 182))
            body.setColorAt(1.00, QColor(12, 15, 22, 176))
        else:
            body.setColorAt(0.00, QColor(255, 255, 255, 30))
            body.setColorAt(0.26, QColor(255, 255, 255, 12))
            body.setColorAt(0.74, QColor(15, 18, 27, 86))
            body.setColorAt(1.00, QColor(255, 255, 255, 17))
        p.fillPath(path, QBrush(body))

        # Active vocal bloom (smoothly lit when singing / live tracking)
        if self._glow > 0.01:
            bloom = QLinearGradient(r.left(), r.top(), r.left(), r.bottom())
            bloom.setColorAt(0.0, QColor(255, 146, 196, int(round(44 * self._glow))))
            bloom.setColorAt(0.6, QColor(255, 126, 182, int(round(16 * self._glow))))
            bloom.setColorAt(1.0, QColor(255, 168, 208, int(round(26 * self._glow))))
            p.fillPath(path, QBrush(bloom))

        # Layer 3: Interactive pointer specular lensing (Apple Liquid Glass fluid response)
        if self._interactive_lens and self._hover_alpha > 0.01 and self._hover_pos is not None:
            radius_spot = max(130.0, min(260.0, max(w, h) * 0.55))
            spot = QRadialGradient(self._hover_pos, radius_spot)
            a_spot = int(round(20 * self._hover_alpha))
            spot.setColorAt(0.0, QColor(255, 255, 255, a_spot))
            spot.setColorAt(0.45, QColor(255, 225, 240, int(round(8 * self._hover_alpha))))
            spot.setColorAt(1.0, QColor(255, 255, 255, 0))
            p.fillPath(path, QBrush(spot))

        # Layer 4: Inner Fresnel dispersion & lensing ring (1px inset)
        r_in = r.adjusted(1.0, 1.0, -1.0, -1.0)
        if r_in.width() > 4.0 and r_in.height() > 4.0:
            in_path = QPainterPath()
            in_path.addRoundedRect(r_in, max(2.0, rad - 1.0), max(2.0, rad - 1.0))
            in_grad = QLinearGradient(r_in.left(), r_in.top(), r_in.left(), r_in.bottom())
            if self._tint == "recessed":
                in_grad.setColorAt(0.0, QColor(255, 255, 255, 22))
                in_grad.setColorAt(0.5, QColor(255, 255, 255, 4))
                in_grad.setColorAt(1.0, QColor(255, 255, 255, 10))
            elif self._tint == "timeline":
                in_grad.setColorAt(0.0, QColor(255, 228, 242, 54))
                in_grad.setColorAt(0.48, QColor(255, 186, 218, 8))
                in_grad.setColorAt(1.0, QColor(255, 168, 210, 28))
            else:
                glow_boost = int(round(32 * self._glow))
                in_grad.setColorAt(0.0, QColor(255, 255, 255, min(255, 58 + glow_boost)))
                in_grad.setColorAt(0.48, QColor(255, 255, 255, 6))
                bottom_tint = (
                    QColor(255, 186, 218, min(255, 34 + glow_boost))
                    if self._tint == "pink"
                    else QColor(220, 234, 255, 24)
                )
                in_grad.setColorAt(1.0, bottom_tint)
            p.setPen(QPen(QBrush(in_grad), 1.0))
            p.drawPath(in_path)

        # Layer 5: 135° Dual-Corner Opposition Specular Rim (signature Apple Liquid Glass edge)
        rim = QLinearGradient(r.left(), r.top(), r.right(), r.bottom())
        if self._tint == "recessed":
            rim.setColorAt(0.00, QColor(255, 255, 255, 62))
            rim.setColorAt(0.45, QColor(255, 255, 255, 18))
            rim.setColorAt(1.00, QColor(255, 255, 255, 34))
        elif self._tint == "timeline":
            rim.setColorAt(0.00, QColor(255, 238, 248, 162))
            rim.setColorAt(0.40, QColor(255, 192, 222, 36))
            rim.setColorAt(0.65, QColor(255, 192, 222, 26))
            rim.setColorAt(1.00, QColor(255, 214, 234, 98))
        elif self._tint == "pink":
            rb = int(round(58 * self._glow))
            rim.setColorAt(0.00, QColor(255, 238, 246, min(255, 168 + rb)))
            rim.setColorAt(0.38, QColor(255, 186, 216, min(255, 42 + rb)))
            rim.setColorAt(0.64, QColor(255, 186, 216, min(255, 30 + rb)))
            rim.setColorAt(1.00, QColor(255, 212, 232, min(255, 98 + rb)))
        else:
            hb = int(round(24 * self._hover_alpha))
            rim.setColorAt(0.00, QColor(255, 255, 255, min(255, 152 + hb)))
            rim.setColorAt(0.38, QColor(255, 255, 255, min(255, 30 + hb // 2)))
            rim.setColorAt(0.64, QColor(255, 255, 255, min(255, 22 + hb // 2)))
            rim.setColorAt(1.00, QColor(255, 255, 255, min(255, 86 + hb)))
        p.setPen(QPen(QBrush(rim), 1.0))
        p.drawPath(path)

        # Layer 6: Top Meniscus Specular Crest
        if self._tint != "recessed":
            inset = min(rad, 20.0)
            if r.right() - r.left() > 2.0 * inset:
                y_crest = r.top() + 0.9
                spec = QLinearGradient(r.left() + inset, y_crest, r.right() - inset, y_crest)
                peak_a = min(255, 195 + int(round(40 * self._glow)))
                mid_a = min(255, 140 + int(round(30 * self._glow)))
                spec.setColorAt(0.00, QColor(255, 255, 255, 0))
                spec.setColorAt(0.24, QColor(255, 255, 255, mid_a))
                spec.setColorAt(0.50, QColor(255, 255, 255, peak_a))
                spec.setColorAt(0.76, QColor(255, 255, 255, mid_a))
                spec.setColorAt(1.00, QColor(255, 255, 255, 0))
                p.setPen(QPen(QBrush(spec), 1.15))
                p.drawLine(QPointF(r.left() + inset, y_crest), QPointF(r.right() - inset, y_crest))

        p.end()


class SegmentedTabBar(QWidget):
    """
    macOS Tahoe NSSegmentedControl-style Apple Liquid Glass capsule switcher:
      - Recessed dark optical track
      - Crystal-clear convex Liquid Glass droplet active thumb with dual-corner
        opposition specular rim and subtle rose caustic reflection
      - 120+ FPS spring glide & hover/press physics
    """

    currentChanged = pyqtSignal(int)

    def __init__(self, labels: list[str], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._labels = [str(x).replace("&&", "&") for x in labels]
        self._current = 0
        self._hover = -1
        self._pressed_idx = -1
        self._press_amount = 0.0
        self._hover_alphas = [0.0 for _ in self._labels]
        self._pad = 3.5
        self._gap = 4.0
        self._h = 36

        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        bold_font = QFont(UI_FONT_NAME)
        bold_font.setPixelSize(13)
        bold_font.setWeight(QFont.Weight.Bold)
        fm = QFontMetrics(bold_font)
        self._seg_widths = [max(106, fm.horizontalAdvance(lbl) + 28) for lbl in self._labels]
        n = len(self._seg_widths)
        total_w = int(round(2.0 * self._pad + sum(self._seg_widths) + self._gap * max(0, n - 1)))
        self.setFixedSize(max(120, total_w), self._h)

        rects = self.segment_rects()
        self._anim_x = float(rects[0].x()) if rects else float(self._pad)
        self._anim_w = float(rects[0].width()) if rects else 106.0

        self._slide_anim: PreciseAnimation120Hz | None = None
        self._fx_last_t = time.perf_counter()
        self._fx_timer = QTimer(self)
        self._fx_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._fx_timer.setInterval(4)
        self._fx_timer.timeout.connect(self._step_fx)

    def segment_rects(self) -> list[QRectF]:
        rects: list[QRectF] = []
        x = float(self._pad)
        seg_h = float(self._h) - 2.0 * self._pad
        for w in self._seg_widths:
            rects.append(QRectF(x, float(self._pad), float(w), seg_h))
            x += float(w) + float(self._gap)
        return rects

    def refresh_theme(self) -> None:
        self.update()

    def currentIndex(self) -> int:
        return self._current

    def setCurrentIndex(self, index: int, *, emit: bool = False) -> None:
        if not self._labels:
            return
        idx = max(0, min(len(self._labels) - 1, int(index)))
        changed = idx != self._current
        self._current = idx

        rects = self.segment_rects()
        target_r = rects[idx]
        if self._slide_anim is not None:
            try:
                self._slide_anim.stop()
            except Exception:
                pass

        if not _is_offscreen() and self.isVisible() and abs(self._anim_x - target_r.x()) > 0.5:
            sx, sw = float(self._anim_x), float(self._anim_w)
            tx, tw = float(target_r.x()), float(target_r.width())
            anim = PreciseAnimation120Hz(
                self,
                duration_ms=180,
                start_value=0.0,
                end_value=1.0,
                easing=ease_out_back,
                interval_ms=8,
            )

            def _step(v: float) -> None:
                t = float(v)
                self._anim_x = sx + (tx - sx) * t
                self._anim_w = sw + (tw - sw) * t
                self.update()

            anim.valueChanged.connect(_step)
            self._slide_anim = anim
            anim.start()
        else:
            self._anim_x = float(target_r.x())
            self._anim_w = float(target_r.width())
            self.update()

        if emit and changed:
            self.currentChanged.emit(idx)

    def _hit_segment(self, pos: QPointF) -> int:
        for i, rect in enumerate(self.segment_rects()):
            if rect.contains(pos):
                return i
        return -1

    def _ensure_fx_timer(self) -> None:
        if _is_offscreen() or not self.isVisible():
            for i in range(len(self._hover_alphas)):
                self._hover_alphas[i] = 1.0 if (i == self._hover and i != self._current) else 0.0
            self._press_amount = 1.0 if self._pressed_idx >= 0 else 0.0
            self.update()
            return
        if not self._fx_timer.isActive():
            self._fx_last_t = time.perf_counter()
            self._fx_timer.start()

    def _step_fx(self) -> None:
        now = time.perf_counter()
        dt = min(0.05, max(0.001, now - self._fx_last_t))
        self._fx_last_t = now
        a_hover = 1.0 - math.exp(-dt * 20.0)
        a_press = 1.0 - math.exp(-dt * 26.0)

        active = False
        for i in range(len(self._hover_alphas)):
            target = 1.0 if (i == self._hover and i != self._current) else 0.0
            cur = self._hover_alphas[i]
            diff = target - cur
            if abs(diff) > 0.015:
                self._hover_alphas[i] = cur + diff * a_hover
                active = True
            else:
                self._hover_alphas[i] = target

        press_target = 1.0 if self._pressed_idx >= 0 else 0.0
        pdiff = press_target - self._press_amount
        if abs(pdiff) > 0.015:
            self._press_amount += pdiff * a_press
            active = True
        else:
            self._press_amount = press_target

        self.update()
        if not active:
            self._fx_timer.stop()

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        idx = self._hit_segment(event.position())
        if idx != self._hover:
            self._hover = idx
            self._ensure_fx_timer()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        if self._hover != -1 or self._pressed_idx != -1:
            self._hover = -1
            self._pressed_idx = -1
            self._ensure_fx_timer()
        super().leaveEvent(event)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            idx = self._hit_segment(event.position())
            if idx >= 0:
                self._pressed_idx = idx
                self._ensure_fx_timer()
                self.setCurrentIndex(idx, emit=True)
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if self._pressed_idx != -1:
            self._pressed_idx = -1
            self._ensure_fx_timer()
        super().mouseReleaseEvent(event)

    def paintEvent(self, event) -> None:  # noqa: N802, ARG002
        th = get_theme()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        # Recessed dark capsule track
        outer = QRectF(0.75, 0.75, max(1.0, self.width() - 1.5), max(1.0, self.height() - 1.5))
        outer_r = outer.height() * 0.5
        outer_path = QPainterPath()
        outer_path.addRoundedRect(outer, outer_r, outer_r)

        p.fillPath(outer_path, QColor(6, 8, 13, 158))
        track_rim = QLinearGradient(outer.left(), outer.top(), outer.left(), outer.bottom())
        track_rim.setColorAt(0.0, QColor(255, 255, 255, 28))
        track_rim.setColorAt(1.0, QColor(255, 255, 255, 52))
        p.setPen(QPen(QBrush(track_rim), 1.0))
        p.drawPath(outer_path)

        rects = self.segment_rects()

        # Subtle glass hover glow under inactive segments
        for i, seg_r in enumerate(rects):
            ha = self._hover_alphas[i] if i < len(self._hover_alphas) else 0.0
            if i != self._current and ha > 0.01:
                seg_radius = seg_r.height() * 0.5
                hp = QPainterPath()
                hp.addRoundedRect(seg_r, seg_radius, seg_radius)
                p.fillPath(hp, QColor(255, 255, 255, int(round(22 * ha))))

        # Sliding convex Liquid Glass droplet active thumb
        if rects:
            seg_h = rects[0].height()
            press_inset = 0.9 * self._press_amount if self._pressed_idx == self._current else 0.0
            pill_r = QRectF(
                self._anim_x + press_inset,
                float(self._pad) + press_inset * 0.5,
                max(10.0, self._anim_w - 2.0 * press_inset),
                max(10.0, seg_h - 1.0 * press_inset),
            )
            pill_rad = pill_r.height() * 0.5
            pill_path = QPainterPath()
            pill_path.addRoundedRect(pill_r, pill_rad, pill_rad)

            # Subtle elevation shadow behind the floating droplet
            sh_path = QPainterPath()
            sh_path.addRoundedRect(pill_r.adjusted(0.0, 1.0, 0.0, 1.2), pill_rad, pill_rad)
            p.fillPath(sh_path, QColor(0, 0, 0, 95))

            # Crystal convex glass lens with delicate rose bottom caustic
            lens = QLinearGradient(pill_r.left(), pill_r.top(), pill_r.left(), pill_r.bottom())
            lens.setColorAt(0.00, QColor(255, 255, 255, 64))
            lens.setColorAt(0.45, QColor(255, 198, 224, 34))
            lens.setColorAt(0.82, QColor(34, 38, 52, 86))
            lens.setColorAt(1.00, QColor(255, 152, 198, 42))
            p.fillPath(pill_path, QBrush(lens))

            # Dual-corner opposition specular rim
            prim = QLinearGradient(pill_r.left(), pill_r.top(), pill_r.right(), pill_r.bottom())
            prim.setColorAt(0.00, QColor(255, 255, 255, 195))
            prim.setColorAt(0.45, QColor(255, 214, 234, 62))
            prim.setColorAt(1.00, QColor(255, 255, 255, 128))
            p.setPen(QPen(QBrush(prim), 1.0))
            p.drawPath(pill_path)

            # Top meniscus highlight
            inset = min(pill_rad, 12.0)
            if pill_r.width() > 2.0 * inset:
                y_sp = pill_r.top() + 0.9
                sp = QLinearGradient(pill_r.left() + inset, y_sp, pill_r.right() - inset, y_sp)
                sp.setColorAt(0.0, QColor(255, 255, 255, 0))
                sp.setColorAt(0.5, QColor(255, 255, 255, 200))
                sp.setColorAt(1.0, QColor(255, 255, 255, 0))
                p.setPen(QPen(QBrush(sp), 1.1))
                p.drawLine(QPointF(pill_r.left() + inset, y_sp), QPointF(pill_r.right() - inset, y_sp))

        # Crisp platform-native labels
        for i, seg_r in enumerate(rects):
            if i == self._current:
                font = QFont(UI_FONT_NAME)
                font.setPixelSize(13)
                font.setWeight(QFont.Weight.Bold)
                p.setFont(font)
                p.setPen(QColor("#FFFFFF"))
            else:
                font = QFont(UI_FONT_NAME)
                font.setPixelSize(13)
                font.setWeight(QFont.Weight.DemiBold)
                p.setFont(font)
                ha = self._hover_alphas[i] if i < len(self._hover_alphas) else 0.0
                base_c = QColor(th.text_secondary)
                if ha > 0.02:
                    base_c = QColor(
                        int(base_c.red() + (248 - base_c.red()) * ha),
                        int(base_c.green() + (250 - base_c.green()) * ha),
                        int(base_c.blue() + (252 - base_c.blue()) * ha),
                    )
                p.setPen(base_c)
            p.drawText(seg_r, Qt.AlignmentFlag.AlignCenter, self._labels[i])

        p.end()


class TuningMeter(QWidget):
    """Smooth 120+ FPS -50c ... 0c ... +50c optical glass tuning bar."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._cents: float | None = None
        self._display_cents = 0.0
        self._presence = 0.0
        self.setMinimumSize(140, 22)
        self.setMaximumHeight(24)

        self._last_anim_t = time.perf_counter()
        self._smooth_timer = QTimer(self)
        self._smooth_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._smooth_timer.setInterval(4)
        self._smooth_timer.timeout.connect(self._step_anim)

    def set_cents(self, cents: float | None) -> None:
        val = None if (cents is None or not np.isfinite(cents)) else float(np.clip(cents, -50.0, 50.0))
        if val == self._cents:
            return
        self._cents = val
        if _is_offscreen() or not self.isVisible():
            if val is None:
                self._presence = 0.0
            else:
                self._display_cents = val
                self._presence = 1.0
            self.update()
            return
        if not self._smooth_timer.isActive():
            self._last_anim_t = time.perf_counter()
            self._smooth_timer.start()

    def _step_anim(self) -> None:
        now = time.perf_counter()
        dt = min(0.05, max(0.001, now - self._last_anim_t))
        self._last_anim_t = now
        a_pres = 1.0 - math.exp(-dt * 18.0)
        a_cents = 1.0 - math.exp(-dt * 22.0)

        target_p = 0.0 if self._cents is None else 1.0
        self._presence += (target_p - self._presence) * a_pres
        if self._cents is not None:
            self._display_cents += (self._cents - self._display_cents) * a_cents

        settled_p = abs(target_p - self._presence) < 0.015
        settled_c = self._cents is None or abs(self._cents - self._display_cents) < 0.12
        if settled_p and settled_c:
            self._presence = target_p
            if self._cents is not None:
                self._display_cents = self._cents
            self._smooth_timer.stop()
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802, ARG002
        th = get_theme()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        w = float(self.width())
        h = float(self.height())
        track_h = 7.0
        y0 = (h - track_h) * 0.5
        rect = QRectF(8.0, y0, max(20.0, w - 16.0), track_h)

        p.setPen(QPen(QColor(255, 255, 255, 38), 1.0))
        p.setBrush(QColor(8, 10, 16, 175))
        p.drawRoundedRect(rect, 3.5, 3.5)

        cx = rect.center().x()
        sweet_w = rect.width() * 0.20
        sweet_rect = QRectF(cx - sweet_w * 0.5, y0 + 1.0, sweet_w, track_h - 2.0)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(52, 211, 153, 68))
        p.drawRoundedRect(sweet_rect, 2.5, 2.5)

        p.setPen(QPen(QColor(255, 255, 255, 130), 1.2))
        p.drawLine(int(cx), int(y0 - 3), int(cx), int(y0 + track_h + 3))

        if self._presence > 0.02:
            norm = (self._display_cents + 50.0) / 100.0
            px = rect.left() + norm * rect.width()
            absc = abs(self._display_cents)
            if absc < 10.0:
                dot_col = QColor(th.in_tune)
            elif absc < 25.0:
                dot_col = QColor(th.warn_amber)
            else:
                dot_col = QColor(th.err_rose)

            p.setPen(Qt.PenStyle.NoPen)
            halo = QColor(dot_col)
            halo.setAlpha(int(round(82 * self._presence)))
            p.setBrush(halo)
            p.drawEllipse(QRectF(px - 9.0, h * 0.5 - 9.0, 18.0, 18.0))

            orb = QColor(dot_col)
            orb.setAlpha(int(round(255 * self._presence)))
            rim = QColor(255, 255, 255, int(round(255 * self._presence)))
            p.setBrush(orb)
            p.setPen(QPen(rim, 1.5))
            p.drawEllipse(QRectF(px - 5.2, h * 0.5 - 5.2, 10.4, 10.4))
        p.end()


class LevelMeter(QWidget):
    """Smooth 120+ FPS 18-segment audio level meter with peak hold."""

    SEGMENTS = 18

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._norm = 0.0
        self._display_norm = 0.0
        self._peak = 0.0
        self.setMinimumSize(120, 22)
        self.setMaximumHeight(26)

        self._last_anim_t = time.perf_counter()
        self._smooth_timer = QTimer(self)
        self._smooth_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._smooth_timer.setInterval(4)
        self._smooth_timer.timeout.connect(self._step_anim)

    def set_level(self, rms: float) -> float:
        r = max(1e-6, float(rms))
        db = 20.0 * np.log10(r)
        norm = float(np.clip((db + 54.0) / 51.0, 0.0, 1.0))
        self._norm = norm
        if norm >= self._peak:
            self._peak = norm
        else:
            self._peak = max(norm, self._peak - 0.025)

        if _is_offscreen() or not self.isVisible():
            self._display_norm = norm
            self.update()
            return norm

        if not self._smooth_timer.isActive():
            self._last_anim_t = time.perf_counter()
            self._smooth_timer.start()
        return norm

    def reset(self) -> None:
        self._norm = 0.0
        if _is_offscreen() or not self.isVisible():
            self._display_norm = 0.0
            self._peak = 0.0
            self.update()
            return
        if not self._smooth_timer.isActive():
            self._last_anim_t = time.perf_counter()
            self._smooth_timer.start()

    def _step_anim(self) -> None:
        now = time.perf_counter()
        dt = min(0.05, max(0.001, now - self._last_anim_t))
        self._last_anim_t = now
        rate = 1.0 - math.exp(-dt * (37.0 if self._norm >= self._display_norm else 15.5))
        self._display_norm += (self._norm - self._display_norm) * rate
        if self._norm < self._peak:
            self._peak = max(self._display_norm, self._peak - dt * 0.94)

        if abs(self._norm - self._display_norm) < 0.008 and abs(self._peak - self._display_norm) < 0.01:
            self._display_norm = self._norm
            self._peak = max(self._norm, self._peak) if self._norm > 0.0 else 0.0
            self._smooth_timer.stop()
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802, ARG002
        th = get_theme()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        n = self.SEGMENTS
        pad_x = 4.0
        gap = 3.0
        usable_w = max(20.0, float(self.width()) - 2 * pad_x)
        seg_w = max(2.0, (usable_w - gap * (n - 1)) / n)
        seg_h = max(8.0, float(self.height()) - 8.0)
        y0 = (float(self.height()) - seg_h) * 0.5

        active_count = int(round(self._display_norm * n))
        peak_idx = int(round(self._peak * n)) - 1 if self._peak > 0.02 else -1
        dim_col = QColor(255, 255, 255, 22)

        p.setPen(Qt.PenStyle.NoPen)
        for i in range(n):
            x = pad_x + i * (seg_w + gap)
            r = QRectF(x, y0, seg_w, seg_h)
            lit = i < active_count or i == peak_idx
            if lit:
                frac = i / max(1, n - 1)
                if frac > 0.85:
                    col = QColor(th.err_rose)
                elif frac > 0.65:
                    col = QColor(th.warn_amber)
                else:
                    col = QColor(th.accent_pink)
            else:
                col = dim_col
            p.setBrush(col)
            p.drawRoundedRect(r, 2.5, 2.5)
        p.end()


class WarningBanner(GlassCard):
    """Contextual animated amber-obsidian Liquid Glass warning banner."""

    actionClicked = pyqtSignal()
    dismissed = pyqtSignal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent, radius=14)
        self._custom_colors = True

        lay = QHBoxLayout(self)
        lay.setContentsMargins(12, 7, 10, 7)
        lay.setSpacing(10)

        self._icon = QLabel("⚠")
        lay.addWidget(self._icon)

        self._msg = QLabel("")
        self._msg.setWordWrap(True)
        lay.addWidget(self._msg, 1)

        self._action_btn = QPushButton("")
        self._action_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._action_btn.clicked.connect(self.actionClicked.emit)
        self._action_btn.hide()
        lay.addWidget(self._action_btn)

        self._close_btn = QPushButton("✕")
        self._close_btn.setFixedSize(24, 24)
        self._close_btn.clicked.connect(self._on_dismiss)
        lay.addWidget(self._close_btn)

        self.refresh_theme()
        self.hide()

    def refresh_theme(self) -> None:
        th = get_theme()
        self._tint_top = QColor(68, 46, 16, 185)
        self._tint_bottom = QColor(28, 20, 10, 195)
        self._border_color = QColor(251, 191, 36, 132)
        btn_bg = "rgba(251, 191, 36, 38)"
        btn_fg = "#FDE68A"
        btn_hv = "rgba(251, 191, 36, 68)"

        self._icon.setStyleSheet(f"font-size: 15px; font-weight: 800; color: {th.warn_amber};")
        self._msg.setStyleSheet(f"font-size: 12.5px; font-weight: 500; color: {th.text_primary};")
        self._action_btn.setStyleSheet(
            f"""
            QPushButton {{
                background: {btn_bg};
                border: 1px solid rgba(251, 191, 36, 145);
                border-radius: 11px;
                padding: 4px 12px;
                color: {btn_fg};
                font-size: 12px;
                font-weight: 700;
            }}
            QPushButton:hover {{
                background: {btn_hv};
            }}
            """
        )
        self._close_btn.setStyleSheet(
            f"""
            QPushButton {{
                background: transparent;
                border: none;
                border-radius: 12px;
                color: {btn_fg};
                font-weight: 700;
                padding: 0;
            }}
            QPushButton:hover {{
                background: rgba(251, 191, 36, 48);
            }}
            """
        )
        self.update()

    def show_warning(self, message: str, *, action_text: str = "") -> None:
        self._msg.setText(message)
        if action_text:
            self._action_btn.setText(action_text.replace("&", "&&"))
            self._action_btn.show()
        else:
            self._action_btn.hide()
        animate_widget_height(self, True, target_height=44)

    def _on_dismiss(self) -> None:
        animate_widget_height(self, False)
        self.dismissed.emit()


class StatusPill(QPushButton):
    """Compact Liquid Glass status capsule showing a live status dot and non-clipping label."""

    def __init__(self, text: str = "Checking…", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._state = "checking"
        self._raw_text = text
        self._dot_color = QColor("#FF7EB6")
        self._style_applied = False
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(32)
        self.setStatus("checking", text)

    def setStatus(self, state: str, text: str) -> None:
        self._state = state
        self._raw_text = text
        self.refresh_theme()

    def refresh_theme(self) -> None:
        th = get_theme()
        dot_map = {
            "ok": th.in_tune,
            "up_to_date": th.in_tune,
            "updated": th.in_tune,
            "checking": th.accent_pink,
            "idle": th.text_secondary,
            "offline": "#94A3B8",
            "warn": th.warn_amber,
            "update_available": th.warn_amber,
            "error": th.err_rose,
        }
        self._dot_color = QColor(dot_map.get(self._state, th.accent_soft))
        safe = self._raw_text.replace("&", "&&")
        self.setText(safe)

        f = QFont(UI_FONT_NAME)
        f.setPixelSize(12)
        f.setWeight(QFont.Weight.DemiBold)
        fm = QFontMetrics(f)
        self.setMinimumWidth(fm.horizontalAdvance(self._raw_text) + 34)

        if not self._style_applied:
            self._style_applied = True
            self.setStyleSheet(
                f"""
                QPushButton {{
                    background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
                        stop:0 rgba(255, 255, 255, 26),
                        stop:1 rgba(255, 255, 255, 14));
                    border: 1px solid rgba(255, 255, 255, 58);
                    border-radius: 16px;
                    padding: 5px 12px 5px 24px;
                    font-size: 12px;
                    font-weight: 600;
                    color: {th.text_primary};
                }}
                QPushButton:hover {{
                    background: rgba(255, 255, 255, 34);
                    border-color: rgba(255, 255, 255, 105);
                }}
                """
            )
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        super().paintEvent(event)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        cy = float(self.height()) * 0.5
        p.setPen(Qt.PenStyle.NoPen)
        halo = QColor(self._dot_color)
        halo.setAlpha(68)
        p.setBrush(halo)
        p.drawEllipse(QRectF(8.0, cy - 6.0, 12.0, 12.0))
        p.setBrush(self._dot_color)
        p.drawEllipse(QRectF(10.5, cy - 3.5, 7.0, 7.0))
        p.end()


class _ComboPopupGlassBackdrop(QWidget):
    """
    6-layer translucent Apple Liquid Glass backdrop rendered behind QComboBox popup menus.
    """

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self._radius = 14.0
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)

    def paintEvent(self, event) -> None:  # noqa: N802, ARG002
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        w = float(self.width())
        h = float(self.height())
        if w < 4.0 or h < 4.0:
            p.end()
            return

        r = QRectF(1.0, 1.0, max(1.0, w - 2.0), max(1.0, h - 2.0))
        rad = min(self._radius, r.width() * 0.5, r.height() * 0.5)
        path = QPainterPath()
        path.addRoundedRect(r, rad, rad)

        # Layer 1: Outer ambient contact ring
        outer = QPainterPath()
        outer.addRoundedRect(QRectF(0.4, 0.5, max(1.0, w - 0.8), max(1.0, h - 0.8)), rad + 0.5, rad + 0.5)
        p.setPen(QPen(QColor(0, 0, 0, 115), 0.9))
        p.drawPath(outer)

        # Layer 2: Crystal-obsidian translucent optical body (matches macOS Tahoe NSMenu Liquid Glass)
        body = QLinearGradient(r.left(), r.top(), r.left() + r.width() * 0.22, r.bottom())
        body.setColorAt(0.00, QColor(28, 32, 44, 136))
        body.setColorAt(0.32, QColor(15, 18, 27, 148))
        body.setColorAt(0.76, QColor(12, 15, 23, 156))
        body.setColorAt(1.00, QColor(24, 22, 34, 144))
        p.fillPath(path, QBrush(body))

        # Layer 3: Upper frost specular wash
        sheen = QLinearGradient(r.left(), r.top(), r.left(), r.top() + min(54.0, r.height() * 0.45))
        sheen.setColorAt(0.0, QColor(255, 255, 255, 30))
        sheen.setColorAt(1.0, QColor(255, 255, 255, 0))
        p.fillPath(path, QBrush(sheen))

        # Layer 4: Inner 1px Fresnel dispersion ring
        r_in = r.adjusted(1.0, 1.0, -1.0, -1.0)
        if r_in.width() > 4.0 and r_in.height() > 4.0:
            in_path = QPainterPath()
            in_path.addRoundedRect(r_in, max(2.0, rad - 1.0), max(2.0, rad - 1.0))
            in_grad = QLinearGradient(r_in.left(), r_in.top(), r_in.left(), r_in.bottom())
            in_grad.setColorAt(0.0, QColor(255, 255, 255, 62))
            in_grad.setColorAt(0.5, QColor(255, 255, 255, 8))
            in_grad.setColorAt(1.0, QColor(225, 235, 255, 26))
            p.setPen(QPen(QBrush(in_grad), 1.0))
            p.drawPath(in_path)

        # Layer 5: 135° Dual-Corner Opposition Specular Rim
        rim = QLinearGradient(r.left(), r.top(), r.right(), r.bottom())
        rim.setColorAt(0.00, QColor(255, 255, 255, 186))
        rim.setColorAt(0.40, QColor(255, 255, 255, 38))
        rim.setColorAt(0.68, QColor(255, 255, 255, 28))
        rim.setColorAt(1.00, QColor(255, 255, 255, 110))
        p.setPen(QPen(QBrush(rim), 1.0))
        p.drawPath(path)

        # Layer 6: Top Meniscus Crest
        inset = min(rad, 16.0)
        if r.width() > 2.0 * inset:
            y_crest = r.top() + 0.9
            spec = QLinearGradient(r.left() + inset, y_crest, r.right() - inset, y_crest)
            spec.setColorAt(0.00, QColor(255, 255, 255, 0))
            spec.setColorAt(0.25, QColor(255, 255, 255, 150))
            spec.setColorAt(0.50, QColor(255, 255, 255, 215))
            spec.setColorAt(0.75, QColor(255, 255, 255, 150))
            spec.setColorAt(1.00, QColor(255, 255, 255, 0))
            p.setPen(QPen(QBrush(spec), 1.15))
            p.drawLine(QPointF(r.left() + inset, y_crest), QPointF(r.right() - inset, y_crest))

        p.end()


class GlassComboItemDelegate(QStyledItemDelegate):
    """Renders QComboBox popup list items as luminous Liquid Glass capsules with checkmarks."""

    def __init__(self, combo: QComboBox) -> None:
        super().__init__(combo)
        self._combo = combo

    def sizeHint(self, option, index) -> QSize:  # noqa: N802
        sh = super().sizeHint(option, index)
        return QSize(sh.width() + 34, max(32, sh.height() + 8))

    def paint(self, painter: QPainter, option, index) -> None:
        th = get_theme()
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        rect = QRectF(option.rect).adjusted(3.0, 1.5, -3.0, -1.5)
        rad = 9.0
        is_hovered = bool(
            option.state & (QStyle.StateFlag.State_Selected | QStyle.StateFlag.State_MouseOver)
        )
        is_active = index.row() == self._combo.currentIndex()
        is_enabled = bool(option.state & QStyle.StateFlag.State_Enabled)

        if is_hovered:
            pill = QPainterPath()
            pill.addRoundedRect(rect, rad, rad)
            grad = QLinearGradient(rect.left(), rect.top(), rect.left(), rect.bottom())
            grad.setColorAt(0.0, QColor(255, 150, 198, 86))
            grad.setColorAt(0.5, QColor(244, 104, 164, 62))
            grad.setColorAt(1.0, QColor(228, 86, 148, 72))
            painter.fillPath(pill, QBrush(grad))
            painter.setPen(QPen(QColor(255, 214, 234, 165), 1.0))
            painter.drawPath(pill)

        # Active checkmark (macOS NSMenu style)
        if is_active:
            chk_font = QFont(UI_FONT_NAME)
            chk_font.setPixelSize(13)
            chk_font.setWeight(QFont.Weight.Bold)
            painter.setFont(chk_font)
            painter.setPen(QColor("#FFFFFF" if is_hovered else th.accent_pink))
            chk_rect = QRectF(rect.left() + 8.0, rect.top(), 18.0, rect.height())
            painter.drawText(chk_rect, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignCenter, "✓")

        # Item text
        txt_font = QFont(UI_FONT_NAME)
        txt_font.setPixelSize(13)
        txt_font.setWeight(QFont.Weight.DemiBold if (is_active or is_hovered) else QFont.Weight.Medium)
        painter.setFont(txt_font)
        if not is_enabled:
            fg = QColor(th.text_muted)
        elif is_active or is_hovered:
            fg = QColor("#FFFFFF")
        else:
            fg = QColor(th.text_primary)
        painter.setPen(fg)

        text_rect = QRectF(rect.left() + 28.0, rect.top(), max(16.0, rect.width() - 38.0), rect.height())
        raw_text = str(index.data(Qt.ItemDataRole.DisplayRole) or "")
        fm = QFontMetrics(txt_font)
        elided = fm.elidedText(raw_text, Qt.TextElideMode.ElideRight, int(text_rect.width()))
        painter.drawText(text_rect, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, elided)

        painter.restore()


class _GlassComboPopupFilter(QObject):
    """Synchronizes Liquid Glass popup geometry, auto-width, and native OS glass on Show."""

    def __init__(
        self,
        combo: QComboBox,
        popup: QWidget,
        backdrop: _ComboPopupGlassBackdrop,
    ) -> None:
        super().__init__(combo)
        self._combo = combo
        self._popup = popup
        self._backdrop = backdrop

    def _sync_popup_width(self) -> None:
        view = self._combo.view()
        if view is None:
            return
        font = QFont(UI_FONT_NAME)
        font.setPixelSize(13)
        font.setWeight(QFont.Weight.DemiBold)
        fm = QFontMetrics(font)
        widest = 0
        for i in range(self._combo.count()):
            widest = max(widest, fm.horizontalAdvance(self._combo.itemText(i)))
        desired = max(self._combo.width(), min(620, widest + 64))
        view.setMinimumWidth(max(120, desired - 12))

    def eventFilter(self, obj, event):  # noqa: N802
        etype = event.type()
        if obj is self._combo and etype in (
            QEvent.Type.MouseButtonPress,
            QEvent.Type.KeyPress,
        ):
            self._sync_popup_width()
        elif obj is self._popup and etype in (QEvent.Type.Show, QEvent.Type.Resize):
            self._backdrop.setGeometry(self._popup.rect())
            self._backdrop.lower()
            if etype == QEvent.Type.Show:
                apply_macos_glass(self._popup, dark=True, corner_radius=14.0)
                self._backdrop.update()
        return super().eventFilter(obj, event)


def style_glass_combo(combo: QComboBox) -> None:
    """Upgrade a single QComboBox's dropdown list menu into a translucent Liquid Glass popup."""
    if getattr(combo, "_glass_combo_installed", False):
        return
    combo._glass_combo_installed = True  # type: ignore[attr-defined]

    try:
        combo.setItemDelegate(GlassComboItemDelegate(combo))
        view = combo.view()
        if view is None:
            return
        view.setMouseTracking(True)
        view.setFrameShape(QFrame.Shape.NoFrame)
        view.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        view.setAutoFillBackground(False)
        view.setStyleSheet(
            "QAbstractItemView { background: transparent; border: none; outline: none; padding: 2px; }"
        )
        vp = view.viewport()
        if vp is not None:
            vp.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
            vp.setAutoFillBackground(False)

        popup = view.window()
        if popup is not None and popup is not combo and popup is not combo.window():
            popup.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
            popup.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
            popup.setAutoFillBackground(False)
            if isinstance(popup, QFrame):
                popup.setFrameShape(QFrame.Shape.NoFrame)
            popup.setContentsMargins(6, 6, 6, 6)
            popup.setStyleSheet("background: transparent; border: none;")

            backdrop = _ComboPopupGlassBackdrop(popup)
            backdrop.setGeometry(popup.rect())
            backdrop.lower()

            flt = _GlassComboPopupFilter(combo, popup, backdrop)
            combo.installEventFilter(flt)
            popup.installEventFilter(flt)
            combo._glass_popup_filter = flt  # type: ignore[attr-defined]
            combo._glass_popup_backdrop = backdrop  # type: ignore[attr-defined]
    except Exception:
        pass


def install_glass_combos(root: QWidget) -> None:
    """Upgrade all QComboBoxes inside `root` to translucent Liquid Glass popup menus."""
    if isinstance(root, QComboBox):
        style_glass_combo(root)
    for combo in root.findChildren(QComboBox):
        style_glass_combo(combo)
