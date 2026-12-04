"""
Separate Audio Tracking & Library tab — URL / local file processing,
Demucs acapella, offline CREPE pitch chart, and persistent Library history.
"""

from __future__ import annotations

import threading
import time
from pathlib import Path

import numpy as np
import pyqtgraph as pg
import sounddevice as sd
from PyQt6.QtCore import QEvent, QObject, QPoint, QPointF, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QFontMetrics, QMouseEvent, QNativeGestureEvent
from PyQt6.QtWidgets import (
    QApplication,
    QFileDialog,
    QFrame,
    QGestureEvent,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidgetItem,
    QMessageBox,
    QPinchGesture,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QSlider,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from anm2.core.diagnostics import classify_error
from anm2.core.library import (
    HistoryEntry,
    clear_storage,
    format_bytes,
    import_v1_history,
    load_entry_as_result,
    load_history,
    remove_history_entry,
    storage_size_bytes,
)
from anm2.core.notes import (
    MIDI_MAX,
    MIDI_MIN,
    frequency_to_note,
    midi_to_frequency,
)
from anm2.core.pipeline import (
    JobCancelled,
    OfflineJobResult,
    format_timestamp,
    load_audio_mono,
    parse_timestamp,
    retrack_existing_job,
    run_local_file_job,
    run_offline_job,
)
from anm2.core.prefs import load_prefs, save_prefs

from .animations import (
    animate_progress_bar,
    animate_splitter_drawer,
    animate_viewbox_range,
    install_button_animations,
)
from .components import HzAxis, NoteAxis, style_pitch_plot
from .glass_widgets import GlassCard, make_glass_divider
from .library_drawer import LibraryDrawer
from .theme import UI_FONT_NAME, get_theme

HISTORY_VIEW = 12.0
DEFAULT_MIDI_CENTER = 60
DEFAULT_MIDI_SPAN = 24
JUMP_VIEW_SECONDS = 12.0


def format_timestamp_ui(sec: float) -> str:
    return format_timestamp(float(sec))


class _PanVB(pg.ViewBox):
    """
    Zoom (mouse + trackpad):
      - scroll → vertical (pitch) zoom
      - ⌘ (Cmd) or Shift + scroll → horizontal (time) zoom
      - sideways two-finger scroll → time zoom
      - Trackpad pinch → zoom BOTH axes
    View X is clamped to [t_min, t_max].
    """

    _MIN_X_SPAN = 0.15
    _MIN_Y_SPAN = 2.0

    def __init__(self, *args, on_user=None, t_min=0.0, t_max=None, **kwargs):
        super().__init__(*args, **kwargs)
        self._on_user = on_user
        self.t_min = float(t_min)
        self.t_max = t_max
        self.setMouseEnabled(x=True, y=True)
        self.setMouseMode(self.PanMode)
        try:
            self.setAcceptedMouseButtons(Qt.MouseButton.AllButtons)
        except Exception:
            pass

    def set_time_limits(self, t_min: float, t_max: float) -> None:
        self.t_min = float(t_min)
        self.t_max = float(t_max)
        max_span = max(self._MIN_X_SPAN, self.t_max - self.t_min)
        self.setLimits(
            xMin=self.t_min,
            xMax=self.t_max,
            minXRange=self._MIN_X_SPAN,
            maxXRange=max_span,
        )

    def mouseDragEvent(self, ev, axis=None):  # noqa: N802
        super().mouseDragEvent(ev, axis)
        self._clamp_view()
        if self._on_user and ev.isAccepted():
            self._on_user()

    def _view_center(self, qev=None) -> QPointF:
        (x0, x1), (y0, y1) = self.viewRange()
        center = QPointF(0.5 * (x0 + x1), 0.5 * (y0 + y1))
        if qev is None:
            return center
        try:
            if hasattr(qev, "position"):
                p = qev.position()
                pt = QPoint(int(p.x()), int(p.y()))
                sc = self.mapToScene(pt)
                center = self.mapSceneToView(sc)
        except Exception:
            pass
        return center

    def _apply_zoom(
        self,
        *,
        factor: float,
        zoom_x: bool,
        zoom_y: bool,
        center: QPointF,
    ) -> None:
        factor = float(np.clip(factor, 0.55, 1.85))
        sx = factor if zoom_x else 1.0
        sy = factor if zoom_y else 1.0
        if sx == 1.0 and sy == 1.0:
            return
        self.scaleBy(x=sx, y=sy, center=center)
        self._clamp_view()

    def wheelEvent(self, ev, axis=None):  # noqa: N802
        try:
            qev = ev
            if hasattr(ev, "original_event"):
                try:
                    oe = ev.original_event()
                    if oe is not None:
                        qev = oe
                except Exception:
                    pass

            dx = dy = 0.0
            if hasattr(qev, "pixelDelta"):
                pd = qev.pixelDelta()
                dx, dy = float(pd.x()), float(pd.y())
            if abs(dx) < 0.5 and abs(dy) < 0.5 and hasattr(qev, "angleDelta"):
                ad = qev.angleDelta()
                dx, dy = float(ad.x()), float(ad.y())

            mods = (
                qev.modifiers()
                if hasattr(qev, "modifiers")
                else Qt.KeyboardModifier.NoModifier
            )
            mods = mods | QApplication.keyboardModifiers()

            has_ctrl = bool(mods & Qt.KeyboardModifier.ControlModifier)
            has_meta = bool(mods & Qt.KeyboardModifier.MetaModifier)
            has_shift = bool(mods & Qt.KeyboardModifier.ShiftModifier)
            is_pinch = has_ctrl and not has_meta and not has_shift

            delta = dy if abs(dy) >= abs(dx) else dx
            if abs(delta) < 0.01:
                if hasattr(ev, "accept"):
                    ev.accept()
                return

            steps = delta / 80.0 if abs(delta) > 30 else delta / 40.0
            center = self._view_center(qev)

            if is_pinch:
                factor = float(1.10 ** (-steps))
                self._apply_zoom(factor=factor, zoom_x=True, zoom_y=True, center=center)
            else:
                factor = float(1.10 ** (-steps))
                zoom_x = has_meta or has_shift or (abs(dx) > abs(dy) * 1.25 and abs(dx) > 1)
                zoom_y = not zoom_x
                self._apply_zoom(factor=factor, zoom_x=zoom_x, zoom_y=zoom_y, center=center)

            if hasattr(ev, "accept"):
                ev.accept()
        except Exception:
            try:
                super().wheelEvent(ev, axis)
            except Exception:
                pass
            self._clamp_view()
        if self._on_user:
            self._on_user()

    def sceneEvent(self, ev):  # noqa: N802
        try:
            if isinstance(ev, QNativeGestureEvent) or (
                hasattr(ev, "type") and ev.type() == QEvent.Type.NativeGesture
            ):
                return self._handle_native_gesture(ev)
        except Exception:
            pass
        return super().sceneEvent(ev)

    def _handle_native_gesture(self, ev) -> bool:
        try:
            gtype = ev.gestureType() if hasattr(ev, "gestureType") else None
            if gtype is not None and gtype != Qt.NativeGestureType.ZoomNativeGesture:
                return False
            val = float(ev.value()) if hasattr(ev, "value") else 0.0
            if abs(val) < 1e-6:
                if hasattr(ev, "accept"):
                    ev.accept()
                return True
            factor = float(1.0 / max(1e-3, 1.0 + val * 1.4))
            center = self._view_center()
            try:
                if hasattr(ev, "position"):
                    p = ev.position()
                    sc = self.mapToScene(QPoint(int(p.x()), int(p.y())))
                    center = self.mapSceneToView(sc)
            except Exception:
                pass
            self._apply_zoom(factor=factor, zoom_x=True, zoom_y=True, center=center)
            if hasattr(ev, "accept"):
                ev.accept()
            if self._on_user:
                self._on_user()
            return True
        except Exception:
            return False

    def _clamp_view(self) -> None:
        if self.t_max is None:
            return
        (x0, x1), _ = self.viewRange()
        max_span = max(self._MIN_X_SPAN, self.t_max - self.t_min)
        span = min(max_span, max(self._MIN_X_SPAN, x1 - x0))
        nx0, nx1 = x0, x1
        if nx0 < self.t_min:
            nx0 = self.t_min
            nx1 = nx0 + span
        if nx1 > self.t_max:
            nx1 = self.t_max
            nx0 = nx1 - span
        if nx0 < self.t_min:
            nx0 = self.t_min
            nx1 = min(self.t_max, nx0 + span)
        if abs(nx0 - x0) < 1e-6 and abs(nx1 - x1) < 1e-6:
            return
        self.setXRange(nx0, nx1, padding=0)


class _JobBridge(QObject):
    progress = pyqtSignal(dict)
    finished = pyqtSignal(object)


class OfflineTrackingTab(QWidget):
    """Self-contained Dark Pink Liquid Glass offline tracking & library workspace."""

    def __init__(self, parent=None, *, defer_io_scan: bool = False) -> None:
        super().__init__(parent)
        self.setObjectName("offlineTab")
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

        self._job: OfflineJobResult | None = None
        self._use_acapella = True
        self._t = np.zeros(0)
        self._midi = np.zeros(0)
        self._audio_full: np.ndarray | None = None
        self._audio_aca: np.ndarray | None = None
        self._sr = 44100
        self._sr_full = 44100
        self._sr_aca = 44100
        self._t_min = 0.0
        self._t_max = 1.0
        self._play_stream: sd.OutputStream | None = None
        self._play_pos = 0
        self._play_lock = threading.Lock()
        self._play_audio = np.zeros(0, dtype=np.float32)
        self._playing = False
        self._output_volume = 0.80
        self._setting_range = False
        self._user_y_zoom = False
        self._zoom_locked = False
        self._follow_playhead = False
        self._view_span = HISTORY_VIEW
        self._note_lines: list = []
        self._busy = False
        self._cancel_event: threading.Event | None = None
        self._last_readout_ms = 0.0
        self._pitch_tag_text = ""
        self._pitch_tag_midi: float | None = None
        self._curve_key = None
        self._history_entries: list[HistoryEntry] = []
        self._io_ready = False

        self._bridge = _JobBridge()
        self._bridge.progress.connect(self._on_progress)
        self._bridge.finished.connect(self._on_finished)

        self._play_timer = QTimer(self)
        self._play_timer.timeout.connect(self._poll_playhead)
        self._pan_timer = QTimer(self)
        self._pan_timer.setSingleShot(True)
        self._pan_timer.timeout.connect(self._on_pan_settled)

        self._build()

        if not defer_io_scan:
            self._populate_io_devices()
            self._io_ready = True

    @staticmethod
    def _fit_btn(btn: QPushButton, text: str | None = None) -> None:
        lbl = (text if text is not None else btn.text()).replace("&&", "&")
        bold_f = QFont(UI_FONT_NAME)
        bold_f.setPixelSize(13)
        bold_f.setWeight(QFont.Weight.Bold)
        fm = QFontMetrics(bold_f)
        btn.setMinimumWidth(fm.horizontalAdvance(lbl) + 24)

    def _build(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 2, 0, 0)
        root.setSpacing(10)

        app = QApplication.instance()
        if app is not None:
            app.installEventFilter(self)

        self.splitter = QSplitter(Qt.Orientation.Horizontal)
        self.splitter.setChildrenCollapsible(True)
        self.splitter.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)

        # ── Dedicated Left Collapsible Tracked Library Drawer ────────────
        self.library_drawer = LibraryDrawer(self)
        self.history_panel = self.library_drawer
        self.history_list = self.library_drawer.list_widget
        self.hist_search_edit = self.library_drawer.search_edit
        self.open_hist_btn = self.library_drawer.open_btn
        self.remove_hist_btn = self.library_drawer.remove_btn
        self.import_v1_btn = self.library_drawer.import_v1_btn
        self.clear_storage_btn = self.library_drawer.clear_btn
        self.storage_label = self.library_drawer.storage_badge

        self.hist_search_edit.textChanged.connect(self._apply_history_filter)
        self.history_list.itemDoubleClicked.connect(self._open_history_item)
        self.open_hist_btn.clicked.connect(self._open_selected_history)
        self.remove_hist_btn.clicked.connect(self._remove_selected_history)
        self.import_v1_btn.clicked.connect(self._import_v1_history)
        self.clear_storage_btn.clicked.connect(self._clear_storage)

        self.history_panel.hide()
        self.splitter.addWidget(self.history_panel)

        # ── Main Column ──────────────────────────────────────────────────
        main = QWidget()
        main.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        layout = QVBoxLayout(main)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)

        # Card 1: Categorized Import, Trim & AI Extraction Bar
        proc_card = GlassCard(radius=18)
        proc_lay = QVBoxLayout(proc_card)
        proc_lay.setContentsMargins(14, 10, 14, 10)
        proc_lay.setSpacing(8)

        # Row 1: Library Toggle + Audio Source + Primary Action
        url_row = QHBoxLayout()
        url_row.setSpacing(6)

        self.history_btn = QPushButton("Library ▸")
        self.history_btn.setCheckable(True)
        self.history_btn.setChecked(False)
        self.history_btn.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)
        self.history_btn.setToolTip("Toggle Saved Library & V1 History drawer")
        self.history_btn.toggled.connect(self._toggle_history_panel)
        self._fit_btn(self.history_btn)
        url_row.addWidget(self.history_btn)

        url_lbl = QLabel("SOURCE")
        url_lbl.setObjectName("CategoryPill")
        url_row.addWidget(url_lbl)

        self.url_edit = QLineEdit()
        self.url_edit.setPlaceholderText(
            "Paste YouTube / TikTok / SoundCloud URL, or open a local audio file…"
        )
        self.url_edit.setMinimumHeight(34)
        url_row.addWidget(self.url_edit, 1)

        self.local_file_btn = QPushButton("Open File…")
        self.local_file_btn.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)
        self.local_file_btn.setToolTip(
            "Run Demucs vocal separation + CREPE pitch tracking on a local MP3/WAV/M4A/FLAC file"
        )
        self.local_file_btn.clicked.connect(self._open_local_file)
        self._fit_btn(self.local_file_btn)
        url_row.addWidget(self.local_file_btn)

        self.go_btn = QPushButton("Download && Track")
        self.go_btn.setObjectName("PrimaryCTA")
        self.go_btn.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)
        self.go_btn.setMinimumHeight(34)
        self.go_btn.clicked.connect(self._start_job)
        self._fit_btn(self.go_btn)
        url_row.addWidget(self.go_btn)

        self.cancel_btn = QPushButton("Cancel")
        self.cancel_btn.setObjectName("DangerPill")
        self.cancel_btn.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)
        self.cancel_btn.setMinimumHeight(34)
        self.cancel_btn.setEnabled(False)
        self.cancel_btn.clicked.connect(self._cancel_job)
        self._fit_btn(self.cancel_btn)
        url_row.addWidget(self.cancel_btn)
        proc_lay.addLayout(url_row)

        # Row 2: Clip Trim, AI Pitch Sensitivity & Session Reset
        clip_sens_row = QHBoxLayout()
        clip_sens_row.setSpacing(6)

        opt_lbl = QLabel("OPTIONS")
        opt_lbl.setObjectName("CategoryPill")
        clip_sens_row.addWidget(opt_lbl)

        clip_lbl = QLabel("TRIM")
        clip_lbl.setObjectName("SectionLabel")
        clip_sens_row.addWidget(clip_lbl)
        self.start_edit = QLineEdit()
        self.start_edit.setPlaceholderText("0:00")
        self.start_edit.setFixedWidth(54)
        self.start_edit.setStyleSheet("QLineEdit { padding: 4px 6px; }")
        self.start_edit.setToolTip("Clip start time — blank = 0:00 (e.g. 1:15 or 75)")
        clip_sens_row.addWidget(self.start_edit)

        dash_lbl = QLabel("–")
        dash_lbl.setObjectName("MutedLabel")
        clip_sens_row.addWidget(dash_lbl)

        self.end_edit = QLineEdit()
        self.end_edit.setPlaceholderText("end")
        self.end_edit.setFixedWidth(52)
        self.end_edit.setStyleSheet("QLineEdit { padding: 4px 6px; }")
        self.end_edit.setToolTip("Clip end time — blank = full track")
        clip_sens_row.addWidget(self.end_edit)

        clip_sens_row.addWidget(make_glass_divider(height=18))

        sens_lbl = QLabel("SENSITIVITY")
        sens_lbl.setObjectName("SectionLabel")
        clip_sens_row.addWidget(sens_lbl)

        self.crepe_sens_slider = QSlider(Qt.Orientation.Horizontal)
        self.crepe_sens_slider.setRange(0, 100)
        self.crepe_sens_slider.setValue(55)
        self.crepe_sens_slider.setMinimumWidth(60)
        self.crepe_sens_slider.setToolTip(
            "CREPE vocal pitch sensitivity (0 = strict, 100 = catch softer notes). Click Re-Track to apply."
        )
        self.crepe_sens_slider.valueChanged.connect(self._on_crepe_sens_changed)
        clip_sens_row.addWidget(self.crepe_sens_slider, 1)

        self.crepe_sens_value = QLabel("55%")
        self.crepe_sens_value.setObjectName("MonoBadge")
        clip_sens_row.addWidget(self.crepe_sens_value)

        self.process_btn = QPushButton("Re-Track")
        self.process_btn.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)
        self.process_btn.setEnabled(False)
        self.process_btn.setToolTip(
            "Re-run CREPE pitch tracking at this sensitivity without re-downloading or re-running Demucs."
        )
        self.process_btn.clicked.connect(self._reprocess_crepe)
        self._fit_btn(self.process_btn)
        clip_sens_row.addWidget(self.process_btn)

        clip_sens_row.addWidget(make_glass_divider(height=18))

        self.new_session_btn = QPushButton("New Session")
        self.new_session_btn.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)
        self.new_session_btn.setToolTip("Reset current track & form (keeps Saved Library & cache)")
        self.new_session_btn.clicked.connect(self._new_session)
        self._fit_btn(self.new_session_btn)
        clip_sens_row.addWidget(self.new_session_btn)
        proc_lay.addLayout(clip_sens_row)

        # Row 3: Compact Pipeline Status & Slim Liquid Progress Ribbon
        prog_top = QHBoxLayout()
        self.stage_label = QLabel("Ready — paste a URL or open a local audio file to separate vocals & track notes.")
        self.stage_label.setObjectName("MutedLabel")
        self.stage_label.setWordWrap(True)
        prog_top.addWidget(self.stage_label, 1)
        self.eta_label = QLabel("")
        self.eta_label.setObjectName("MonoBadge")
        self.eta_label.hide()
        prog_top.addWidget(self.eta_label)
        proc_lay.addLayout(prog_top)

        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(6)
        proc_lay.addWidget(self.progress)

        layout.addWidget(proc_card)

        # Card 2: Vocal Pitch Analyzer (Transport Header + Centered Hero Note + Contour Canvas)
        th = get_theme()
        chart_card = GlassCard(radius=18, tint="timeline")
        chart_lay = QVBoxLayout(chart_card)
        chart_lay.setContentsMargins(14, 10, 14, 10)
        chart_lay.setSpacing(8)

        ctrl_row = QHBoxLayout()
        ctrl_row.setSpacing(6)

        self.title_label = QLabel("No clip loaded")
        self.title_label.setObjectName("TrackTitle")
        self.title_label.setMinimumWidth(80)
        self.title_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        ctrl_row.addWidget(self.title_label, 1)

        self.source_btn = QPushButton("Acapella")
        self.source_btn.setCheckable(True)
        self.source_btn.setChecked(True)
        self.source_btn.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)
        self.source_btn.setToolTip(
            "Switch playback & contour between isolated Vocal Stem (Acapella) and Full Mix"
        )
        self.source_btn.toggled.connect(self._on_source_toggle)
        self._fit_btn(self.source_btn)
        ctrl_row.addWidget(self.source_btn)

        self.play_btn = QPushButton("Play")
        self.play_btn.setObjectName("PrimaryCTA")
        self.play_btn.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)
        self.play_btn.clicked.connect(self._toggle_play)
        self.play_btn.setEnabled(False)
        self._fit_btn(self.play_btn)
        ctrl_row.addWidget(self.play_btn)

        self.pos_label = QLabel("0.00 s")
        self.pos_label.setObjectName("MonoBadge")
        ctrl_row.addWidget(self.pos_label)

        ctrl_row.addWidget(make_glass_divider(height=18))

        self.fit_btn = QPushButton("Fit All")
        self.fit_btn.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)
        self.fit_btn.clicked.connect(self._fit_all)
        self.fit_btn.setEnabled(False)
        self._fit_btn(self.fit_btn)
        ctrl_row.addWidget(self.fit_btn)

        self.lock_btn = QPushButton("Lock Zoom")
        self.lock_btn.setCheckable(True)
        self.lock_btn.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)
        self.lock_btn.toggled.connect(self._on_lock_zoom)
        self._fit_btn(self.lock_btn)
        ctrl_row.addWidget(self.lock_btn)

        self.live_btn = QPushButton("Follow")
        self.live_btn.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)
        self.live_btn.setToolTip("Center on the playhead and follow while playing")
        self.live_btn.setEnabled(False)
        self.live_btn.clicked.connect(self._jump_to_live)
        self._fit_btn(self.live_btn)
        ctrl_row.addWidget(self.live_btn)
        chart_lay.addLayout(ctrl_row)

        # Centered Hero Note & Pitch Readout Capsule
        read_row = QHBoxLayout()
        read_row.setContentsMargins(0, 0, 0, 2)
        read_row.addStretch(1)

        self.readout_pill = GlassCard(radius=18, tint="pink")
        pill_lay = QHBoxLayout(self.readout_pill)
        pill_lay.setContentsMargins(20, 6, 20, 6)
        pill_lay.setSpacing(12)

        pill_lay.addWidget(QLabel("NOTE", objectName="SectionLabel"))
        self.note_label = QLabel("—")
        self.note_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.note_label.setMinimumWidth(92)
        self.note_label.setStyleSheet(f"font-size: 38px; font-weight: 900; color: {th.accent_pink};")
        pill_lay.addWidget(self.note_label)

        pill_lay.addWidget(make_glass_divider(height=26))

        pill_lay.addWidget(QLabel("PITCH", objectName="SectionLabel"))
        self.hz_label = QLabel("— Hz")
        self.hz_label.setAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)
        self.hz_label.setMinimumWidth(112)
        self.hz_label.setStyleSheet(f"font-size: 22px; font-weight: 700; color: {th.text_primary};")
        pill_lay.addWidget(self.hz_label)

        self.cents_label = QLabel("cents: —")
        self.cents_label.setAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)
        self.cents_label.setMinimumWidth(74)
        self.cents_label.setStyleSheet(f"font-size: 15px; font-weight: 700; color: {th.accent_soft};")
        pill_lay.addWidget(self.cents_label)

        read_row.addWidget(self.readout_pill)
        read_row.addStretch(1)
        chart_lay.addLayout(read_row)

        pg.setConfigOptions(antialias=False, background=None, foreground=th.text_secondary)

        right_note = NoteAxis(orientation="right")
        self._vb = _PanVB(on_user=self._on_user_pan)
        self.plot = pg.PlotWidget(
            axisItems={"right": right_note},
            viewBox=self._vb,
            background=None,
        )
        pi = self.plot.getPlotItem()
        pi.hideAxis("left")
        pi.showAxis("right")
        pi.getAxis("right").setLabel("Note")
        pi.getAxis("bottom").setLabel("Time", units="s")
        pi.showGrid(x=True, y=False, alpha=0.35)

        self.hz_axis = HzAxis(orientation="right")
        self.hz_axis.setLabel("Hz")
        self.hz_axis.linkToView(self._vb)
        try:
            pi.layout.addItem(self.hz_axis, 2, 3)
        except Exception:
            pi.layout.addItem(self.hz_axis, 2, 2)
        self._vb.sigResized.connect(lambda: self.hz_axis.linkToView(self._vb))
        style_pitch_plot(self.plot, self._vb, self.hz_axis)

        try:
            pi.setDefaultPadding(0.0)
            pi.enableAutoRange(x=False, y=False)
            self._vb.enableAutoRange(x=False, y=False)
            self._vb.setDefaultPadding(0.0)
        except Exception:
            pass
        self._vb.setMouseEnabled(x=True, y=True)
        self._vb.setMenuEnabled(False)
        self.plot.setYRange(
            DEFAULT_MIDI_CENTER - DEFAULT_MIDI_SPAN / 2,
            DEFAULT_MIDI_CENTER + DEFAULT_MIDI_SPAN / 2,
            padding=0,
        )
        self.plot.setLimits(
            xMin=0.0,
            xMax=12.0,
            yMin=MIDI_MIN - 0.5,
            yMax=MIDI_MAX + 0.5,
            minXRange=0.15,
            maxXRange=12.0,
        )
        self.plot.setXRange(0.0, 12.0, padding=0)
        self._vb.set_time_limits(0.0, 12.0)

        self.curve = self.plot.plot(
            pen=pg.mkPen(color=th.accent_pink, width=2.2, style=Qt.PenStyle.SolidLine),
            connect="finite",
            antialias=False,
        )
        try:
            self.curve.setClipToView(True)
            self.curve.setDownsampling(auto=False)
        except Exception:
            pass

        self.playhead = pg.InfiniteLine(
            pos=0,
            angle=90,
            movable=True,
            pen=pg.mkPen(color=th.playhead_gold, width=1.8),
        )
        self._playhead_move_timer = QTimer(self)
        self._playhead_move_timer.setSingleShot(True)
        self._playhead_move_timer.timeout.connect(self._apply_playhead_readout)
        self.playhead.sigPositionChanged.connect(self._on_playhead_moved)
        self.plot.addItem(self.playhead)
        self.plot.scene().sigMouseClicked.connect(self._on_plot_clicked)

        self.pitch_hline = pg.InfiniteLine(
            pos=DEFAULT_MIDI_CENTER,
            angle=0,
            pen=pg.mkPen(color=th.accent_soft, width=1.8),
            movable=False,
        )
        self.pitch_hline.setZValue(20)
        self.pitch_hline.hide()
        self.plot.addItem(self.pitch_hline)

        self.pitch_tag = pg.TextItem(
            text="",
            color=th.text_primary,
            anchor=(1.0, 0.5),
            fill=pg.mkBrush(*th.tag_fill_rgba),
            border=pg.mkPen(color=th.accent_soft, width=1),
        )
        self.pitch_tag.setZValue(25)
        self.plot.addItem(self.pitch_tag)
        self.pitch_tag.hide()

        self._draw_guides()
        self.plot.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding
        )
        try:
            self.plot.setAttribute(Qt.WidgetAttribute.WA_AcceptTouchEvents, True)
            self.plot.viewport().setAttribute(Qt.WidgetAttribute.WA_AcceptTouchEvents, True)
            self.plot.grabGesture(Qt.GestureType.PinchGesture)
        except Exception:
            pass
        self.plot.viewport().installEventFilter(self)
        self.plot.installEventFilter(self)
        chart_lay.addWidget(self.plot, 1)
        layout.addWidget(chart_card, 1)

        self.splitter.addWidget(main)
        self.splitter.setStretchFactor(0, 0)
        self.splitter.setStretchFactor(1, 1)
        root.addWidget(self.splitter, 1)

        self._load_auth_and_sens_prefs()
        self._refresh_history_list()
        self._update_storage_label()
        install_button_animations(self)

    def _load_auth_and_sens_prefs(self) -> None:
        try:
            p = load_prefs()
            cs = int(p.get("crepe_sensitivity", 55))
            self.crepe_sens_slider.blockSignals(True)
            self.crepe_sens_slider.setValue(max(0, min(100, cs)))
            self.crepe_sens_slider.blockSignals(False)
            self.crepe_sens_value.setText(f"{self.crepe_sens_slider.value()}%")
        except Exception:
            pass

    def _refresh_ytdlp_badge(self) -> None:
        pass

    def _update_storage_label(self) -> None:
        try:
            n = len(self._history_entries)
            sz = format_bytes(storage_size_bytes())
            txt = f"Library ({n}) ▾" if self.history_btn.isChecked() else f"Library ({n}) ▸"
            self.history_btn.setText(txt)
            self._fit_btn(self.history_btn, txt)
            self.storage_label.setText(f"{n} · {sz}")
        except Exception:
            self.storage_label.setText("")

    def _populate_io_devices(self, *, refresh: bool = True, outs_list=None) -> None:  # noqa: ARG002
        self._io_ready = True

    def apply_device_prefs(self, prefs: dict, *, persist: bool = False) -> None:  # noqa: ARG002
        pass

    def selected_output_device(self):
        try:
            w = self.window()
            if w is not None and hasattr(w, "output_combo"):
                return w.output_combo.currentData()
        except Exception:
            pass
        try:
            return load_prefs().get("output_device_id")
        except Exception:
            return None

    def set_output_volume(self, gain: float) -> None:
        self._output_volume = float(np.clip(gain, 0.0, 1.0))

    def _toggle_history_panel(self, checked: bool) -> None:
        n = len(self._history_entries)
        txt = f"Library ({n}) ▾" if checked else f"Library ({n}) ▸"
        self.history_btn.setText(txt)
        self._fit_btn(self.history_btn, txt)
        first_load = checked and self.history_list.count() == 0 and not self._history_entries
        if first_load:
            self._refresh_history_list()
        animate_splitter_drawer(self.splitter, self.history_panel, checked, target_width=235)
        if checked and not first_load:
            QTimer.singleShot(180, self._refresh_history_list)

    def _close_history_panel(self) -> None:
        if self.history_btn.isChecked():
            self.history_btn.setChecked(False)

    def _click_is_inside_history_ui(self, global_pos) -> bool:
        try:
            if not isinstance(global_pos, QPoint):
                global_pos = global_pos.toPoint() if hasattr(global_pos, "toPoint") else global_pos
            for w in (self.history_panel, self.history_btn):
                if w is None or not w.isVisible():
                    continue
                local = w.mapFromGlobal(global_pos)
                if w.rect().contains(local):
                    return True
        except Exception:
            pass
        return False

    def _refresh_history_list(self) -> None:
        self._history_entries = load_history()
        self._apply_history_filter(self.hist_search_edit.text() if hasattr(self, "hist_search_edit") else "")
        self._update_storage_label()

    def _apply_history_filter(self, query: str = "") -> None:
        q = (query or "").strip().lower()
        self.history_list.clear()
        for entry in self._history_entries:
            label = entry.display_label()
            if q and q not in label.lower() and q not in (entry.url or "").lower():
                continue
            item = QListWidgetItem(label)
            item.setData(Qt.ItemDataRole.UserRole, entry.entry_id)
            tip = entry.url or ""
            if entry.duration:
                tip = f"{tip}\n{entry.duration:.1f}s"
            if entry.acapella:
                tip += "\nacapella ✓"
            item.setToolTip(tip.strip())
            self.history_list.addItem(item)

    def _entry_by_id(self, entry_id: str) -> HistoryEntry | None:
        for e in self._history_entries:
            if e.entry_id == entry_id:
                return e
        return None

    def _open_selected_history(self) -> None:
        item = self.history_list.currentItem()
        if item is not None:
            self._open_history_item(item)

    def _open_history_item(self, item: QListWidgetItem) -> None:
        if self._busy:
            QMessageBox.information(self, "Busy", "Wait for the current job to finish.")
            return
        eid = item.data(Qt.ItemDataRole.UserRole)
        entry = self._entry_by_id(str(eid))
        if entry is None:
            QMessageBox.warning(self, "Library", "Entry not found.")
            self._refresh_history_list()
            return
        try:
            result = load_entry_as_result(entry)
        except Exception as e:
            QMessageBox.warning(
                self,
                "Library",
                f"Could not open this entry:\n{e}\n\nFiles may have been deleted — remove it or re-track.",
            )
            return
        self.url_edit.setText(entry.url or "")
        if entry.clip_start is not None:
            self.start_edit.setText(format_timestamp_ui(entry.clip_start))
        else:
            self.start_edit.clear()
        if entry.clip_end is not None:
            self.end_edit.setText(format_timestamp_ui(entry.clip_end))
        else:
            self.end_edit.clear()
        self._apply_job_result(result, from_history=True)

    def _remove_selected_history(self) -> None:
        item = self.history_list.currentItem()
        if item is None:
            return
        eid = str(item.data(Qt.ItemDataRole.UserRole))
        reply = QMessageBox.question(
            self,
            "Remove Library Entry",
            "Remove from history only (keep files), or delete files too?\n\n"
            "Yes = delete files + history\nNo = history only\nCancel = abort",
            QMessageBox.StandardButton.Yes
            | QMessageBox.StandardButton.No
            | QMessageBox.StandardButton.Cancel,
        )
        if reply == QMessageBox.StandardButton.Cancel:
            return
        remove_history_entry(eid, delete_files=(reply == QMessageBox.StandardButton.Yes))
        self._refresh_history_list()

    def _import_v1_history(self) -> None:
        try:
            stats = import_v1_history()
            self._refresh_history_list()
            added = stats["entries_added"]
            files = stats["files_copied"]
            already = stats["already_present"]
            if added == 0 and files == 0:
                QMessageBox.information(
                    self,
                    "Import V1 History",
                    f"Everything from V1 is already in your Library ({already} entries checked).",
                )
            else:
                QMessageBox.information(
                    self,
                    "Import Complete",
                    f"Added {added} tracked song(s) and copied {files} file(s) from AudioNoteMonitor V1.\n"
                    f"({already} already in V2 Library.)",
                )
        except Exception as e:
            self._show_error_dialog("Import Error", e)

    def _new_session(self) -> None:
        if self._busy:
            QMessageBox.information(
                self, "Busy", "Cancel the current job before starting a new session."
            )
            return
        self._stop_play()
        self._job = None
        self._t = np.zeros(0)
        self._midi = np.zeros(0)
        self._audio_full = None
        self._audio_aca = None
        self._sr = 44100
        self._sr_full = 44100
        self._sr_aca = 44100
        self._t_min = 0.0
        self._t_max = 1.0
        with self._play_lock:
            self._play_pos = 0
        self._use_acapella = True
        self.url_edit.clear()
        self.start_edit.clear()
        self.end_edit.clear()
        self.curve.setData([], [])
        self.pitch_hline.hide()
        self.pitch_tag.hide()
        self._pitch_tag_text = ""
        self._pitch_tag_midi = None
        self.playhead.setValue(0)
        self.note_label.setText("—")
        self.hz_label.setText("— Hz")
        self.cents_label.setText("cents: —")
        self.pos_label.setText("0.00 s")
        self.title_label.setText("No clip loaded")
        self.stage_label.setText("New session — paste a link or open a local file.")
        animate_progress_bar(self.progress, 0)
        self.eta_label.hide()
        self.play_btn.setEnabled(False)
        self.fit_btn.setEnabled(False)
        self.live_btn.setEnabled(False)
        self.process_btn.setEnabled(False)
        self.source_btn.blockSignals(True)
        self.source_btn.setChecked(True)
        self.source_btn.setText("Acapella")
        self.source_btn.setEnabled(True)
        self.source_btn.blockSignals(False)
        self._follow_playhead = False
        self.setFocus(Qt.FocusReason.OtherFocusReason)

    def _clear_storage(self) -> None:
        if self._busy:
            QMessageBox.information(self, "Busy", "Cancel the job first.")
            return
        n = len(self._history_entries)
        sz = format_bytes(storage_size_bytes())
        reply = QMessageBox.question(
            self,
            "Clear Storage",
            f"Delete all offline cache and Library entries?\n\n"
            f"{n} entries · {sz}\n\nThis cannot be undone.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        self._new_session()
        freed = clear_storage()
        self.stage_label.setText(f"Storage cleared ({format_bytes(freed)} freed).")
        self._refresh_history_list()

    def _draw_guides(self) -> None:
        th = get_theme()
        for line in self._note_lines:
            self.plot.removeItem(line)
        self._note_lines.clear()
        for midi in range(36, 97, 12):
            line = pg.InfiniteLine(
                pos=midi, angle=0, pen=pg.mkPen(color=QColor(*th.plot_guide_rgba), width=1.0)
            )
            line.setZValue(-10)
            self.plot.addItem(line)
            self._note_lines.append(line)

    def apply_theme_colors(self) -> None:
        """Refresh plot and custom label colors cleanly."""
        th = get_theme()
        self.note_label.setStyleSheet(f"font-size: 38px; font-weight: 900; color: {th.accent_pink};")
        self.hz_label.setStyleSheet(f"font-size: 22px; font-weight: 700; color: {th.text_primary};")
        self.cents_label.setStyleSheet(f"font-size: 15px; font-weight: 700; color: {th.accent_soft};")
        style_pitch_plot(self.plot, self._vb, self.hz_axis)
        self.curve.setPen(pg.mkPen(color=th.accent_pink, width=2.2, style=Qt.PenStyle.SolidLine))
        self.playhead.setPen(pg.mkPen(color=th.playhead_gold, width=1.8))
        self.pitch_hline.setPen(pg.mkPen(color=th.accent_soft, width=1.8))
        self.pitch_tag.setColor(th.text_primary)
        self.pitch_tag.fill = pg.mkBrush(*th.tag_fill_rgba)
        self.pitch_tag.border = pg.mkPen(color=th.accent_soft, width=1)
        self._draw_guides()
        self.update()

    def _on_user_pan(self) -> None:
        if self._setting_range:
            return
        x0, x1 = self._vb.viewRange()[0]
        self._view_span = max(2.0, float(x1 - x0))
        self._user_y_zoom = True
        self._follow_playhead = False
        self._pan_timer.start(40)

    def _on_pan_settled(self) -> None:
        if self._pitch_tag_midi is not None and self._pitch_tag_text:
            self._place_pitch_tag(self._pitch_tag_midi, self._pitch_tag_text)

    def _on_lock_zoom(self, checked: bool) -> None:
        self._zoom_locked = bool(checked)
        txt = "Unlock Zoom" if checked else "Lock Zoom"
        self.lock_btn.setText(txt)
        self._fit_btn(self.lock_btn, txt)
        if checked:
            self._user_y_zoom = True

    def _jump_to_live(self) -> None:
        if len(self._t) < 2 and self._t_max <= self._t_min:
            return
        self._follow_playhead = True
        if not self._zoom_locked:
            self._user_y_zoom = False
        t = max(self._t_min, min(self._t_max, float(self.playhead.value())))
        span = float(self._view_span) if self._view_span >= 2.0 else JUMP_VIEW_SECONDS
        span = min(span, max(2.0, self._t_max - self._t_min))
        x0 = max(self._t_min, t - span * 0.35)
        x1 = min(self._t_max, x0 + span)
        if x1 - x0 < span * 0.9:
            x0 = max(self._t_min, x1 - span)
        self._set_x(x0, x1, refresh_curve=True)
        if not self._zoom_locked:
            self._fit_y_to_visible(x0, x1)
        self._update_readout_at(t, force=True)

    def _place_pitch_tag(self, midi: float, text: str) -> None:
        (x0, x1), (y0, y1) = self._vb.viewRange()
        span_x = max(1e-6, x1 - x0)
        span_y = max(1e-6, y1 - y0)

        x = x1 - 0.02 * span_x
        margin_y = 0.04 * span_y
        y = float(np.clip(midi, y0 + margin_y, y1 - margin_y))

        frac = (y - y0) / span_y
        ay = 0.0 if frac > 0.88 else (1.0 if frac < 0.12 else 0.5)
        self.pitch_tag.setAnchor((1.0, ay))
        self.pitch_tag.setPos(x, y)

        if text != self._pitch_tag_text:
            self.pitch_tag.setText(text)
            self._pitch_tag_text = text
        self._pitch_tag_midi = float(midi)
        if not self.pitch_tag.isVisible():
            self.pitch_tag.show()

    def _set_x(self, x0: float, x1: float, *, refresh_curve: bool = True) -> None:
        self._setting_range = True
        try:
            x0 = max(self._t_min, float(x0))
            x1 = min(self._t_max, float(x1))
            if x1 <= x0:
                x1 = min(self._t_max, x0 + 0.5)
            self.plot.setXRange(x0, x1, padding=0)
            if refresh_curve:
                self._ensure_curve_data()
        finally:
            self._setting_range = False

    def _set_y(self, y0: float, y1: float) -> None:
        self._setting_range = True
        try:
            self.plot.setYRange(y0, y1, padding=0)
        finally:
            self._setting_range = False

    def _space_play_pause(self) -> None:
        if self._busy:
            return
        focus = QApplication.focusWidget()
        if isinstance(focus, QLineEdit):
            return
        if self.play_btn.isEnabled():
            self._toggle_play()

    def eventFilter(self, obj, event):  # noqa: N802
        try:
            et = event.type()
            if (
                self.history_btn.isChecked()
                and et in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonDblClick)
                and isinstance(event, QMouseEvent)
                and event.button() == Qt.MouseButton.LeftButton
            ):
                try:
                    gp = event.globalPosition().toPoint()
                except Exception:
                    gp = event.globalPos()
                if self.isVisible() and not self._click_is_inside_history_ui(gp):
                    QTimer.singleShot(0, self._close_history_panel)

            if et == QEvent.Type.NativeGesture and isinstance(event, QNativeGestureEvent):
                if self._vb._handle_native_gesture(event):
                    return True
            if et == QEvent.Type.Gesture and (isinstance(event, QGestureEvent) or hasattr(event, "gesture")):
                pinch = event.gesture(Qt.GestureType.PinchGesture)
                if pinch is not None:
                    return self._handle_pinch_gesture(pinch, event)
        except Exception:
            pass
        return super().eventFilter(obj, event)

    def _handle_pinch_gesture(self, pinch, event) -> bool:
        try:
            if not isinstance(pinch, QPinchGesture):
                return False
            st = pinch.state()
            if st in (
                Qt.GestureState.GestureStarted,
                Qt.GestureState.GestureFinished,
                Qt.GestureState.GestureCanceled,
            ):
                return True
            rel = float(pinch.scaleFactor())
            if abs(rel - 1.0) < 1e-4:
                return True
            factor = float(np.clip(1.0 / max(rel, 1e-3), 0.55, 1.85))
            center = self._vb._view_center()
            self._vb._apply_zoom(factor=factor, zoom_x=True, zoom_y=True, center=center)
            if self._vb._on_user:
                self._vb._on_user()
            if hasattr(event, "accept"):
                event.accept()
            return True
        except Exception:
            return False

    def keyPressEvent(self, event) -> None:  # noqa: N802
        if event.key() == Qt.Key.Key_Space and not self._busy:
            focus = self.focusWidget()
            if isinstance(focus, QLineEdit):
                super().keyPressEvent(event)
                return
            if self.play_btn.isEnabled():
                self._toggle_play()
                event.accept()
                return
        super().keyPressEvent(event)

    def _crepe_sensitivity_01(self) -> float:
        try:
            return float(self.crepe_sens_slider.value()) / 100.0
        except Exception:
            return 0.55

    def _on_crepe_sens_changed(self, value: int) -> None:
        self.crepe_sens_value.setText(f"{int(value)}%")
        try:
            p = load_prefs()
            p["crepe_sensitivity"] = int(value)
            save_prefs(p)
        except Exception:
            pass

    def _parse_clip_inputs(self) -> tuple[float | None, float | None] | None:
        try:
            start_s = parse_timestamp(self.start_edit.text())
            end_s = parse_timestamp(self.end_edit.text())
        except ValueError as e:
            QMessageBox.warning(self, "Clip Time", str(e))
            return None
        if start_s is not None and end_s is not None and end_s <= start_s:
            QMessageBox.warning(self, "Clip Time", "End time must be after start time.")
            return None
        return start_s, end_s

    def _begin_busy_state(self, stage_msg: str) -> threading.Event:
        self._stop_play()
        self._busy = True
        self._cancel_event = threading.Event()
        self.go_btn.setEnabled(False)
        self.local_file_btn.setEnabled(False)
        self.process_btn.setEnabled(False)
        self.cancel_btn.setEnabled(True)
        self.play_btn.setEnabled(False)
        self.fit_btn.setEnabled(False)
        self.live_btn.setEnabled(False)
        self.progress.setValue(0)
        self.stage_label.setText(stage_msg)
        self.eta_label.hide()
        return self._cancel_event

    def _start_job(self) -> None:
        url = self.url_edit.text().strip()
        if not url:
            QMessageBox.information(
                self, "Source Needed", "Paste a media URL or click 'Open File…' to choose an audio file."
            )
            return
        if self._busy:
            return
        clip = self._parse_clip_inputs()
        if clip is None:
            return
        start_s, end_s = clip

        cancel_ev = self._begin_busy_state("Starting download & analysis…")
        sens = self._crepe_sensitivity_01()

        def worker() -> None:
            try:
                result = run_offline_job(
                    url,
                    progress=lambda d: self._bridge.progress.emit(d),
                    start_s=start_s,
                    end_s=end_s,
                    cancel=cancel_ev,
                    sensitivity=sens,
                )
                self._bridge.finished.emit(result)
            except Exception as e:
                self._bridge.finished.emit(e)

        threading.Thread(target=worker, daemon=True, name="offline-job").start()

    def _open_local_file(self) -> None:
        if self._busy:
            return
        clip = self._parse_clip_inputs()
        if clip is None:
            return
        start_s, end_s = clip

        path, _ = QFileDialog.getOpenFileName(
            self,
            "Choose Local Audio File",
            str(Path.home() / "Music"),
            "Audio Files (*.mp3 *.wav *.m4a *.flac *.ogg *.aac *.opus);;All Files (*)",
        )
        if not path:
            return

        self.url_edit.setText(path)
        cancel_ev = self._begin_busy_state(f"Processing {Path(path).name}…")
        sens = self._crepe_sensitivity_01()

        def worker() -> None:
            try:
                result = run_local_file_job(
                    path,
                    progress=lambda d: self._bridge.progress.emit(d),
                    start_s=start_s,
                    end_s=end_s,
                    cancel=cancel_ev,
                    sensitivity=sens,
                )
                self._bridge.finished.emit(result)
            except Exception as e:
                self._bridge.finished.emit(e)

        threading.Thread(target=worker, daemon=True, name="offline-local-job").start()

    def _reprocess_crepe(self) -> None:
        if self._busy:
            return
        if self._job is None:
            QMessageBox.information(
                self, "Nothing Loaded", "Load or download a track first, then click Re-Track."
            )
            return
        full_path = Path(self._job.full_mix_path)
        if not full_path.is_file():
            QMessageBox.warning(
                self, "Missing Audio", "Full mix file is missing from cache. Run Download & Track again."
            )
            return

        sens = self._crepe_sensitivity_01()
        old_voiced = int(np.isfinite(self._midi).sum()) if len(self._midi) else 0
        cancel_ev = self._begin_busy_state(f"Re-tracking CREPE at {100 * sens:.0f}% sensitivity…")

        job_snap = OfflineJobResult(
            title=self._job.title,
            source_url=self._job.source_url,
            full_mix_path=Path(self._job.full_mix_path),
            acapella_path=Path(self._job.acapella_path) if self._job.acapella_path else None,
            sample_rate=int(self._job.sample_rate),
            full_t=np.asarray(self._job.full_t, dtype=np.float64).copy(),
            full_midi=np.asarray(self._job.full_midi, dtype=np.float64).copy(),
            acapella_t=None if self._job.acapella_t is None else np.asarray(self._job.acapella_t, dtype=np.float64).copy(),
            acapella_midi=None if self._job.acapella_midi is None else np.asarray(self._job.acapella_midi, dtype=np.float64).copy(),
            meta=dict(self._job.meta or {}),
        )

        def worker() -> None:
            try:
                result = retrack_existing_job(
                    job_snap,
                    progress=lambda d: self._bridge.progress.emit(d),
                    cancel=cancel_ev,
                    sensitivity=float(sens),
                )
                if result.meta is None:
                    result.meta = {}
                result.meta["crepe_sensitivity"] = float(sens)
                result.meta["retracked"] = True
                result.meta["prev_voiced"] = old_voiced
                self._bridge.finished.emit(result)
            except Exception as e:
                self._bridge.finished.emit(e)

        threading.Thread(target=worker, daemon=True, name="offline-retrack").start()

    def _cancel_job(self) -> None:
        if not self._busy:
            return
        if self._cancel_event is not None:
            self._cancel_event.set()
        self.cancel_btn.setEnabled(False)
        self.stage_label.setText("Cancelling after current step…")
        self.eta_label.hide()

    def _on_progress(self, d: dict) -> None:
        pct = int(round(float(d.get("percent") or 0)))
        animate_progress_bar(self.progress, pct)
        msg = str(d.get("message") or "")
        stage = str(d.get("stage") or "")
        self.stage_label.setText(f"[{stage}] {msg}" if stage else msg)
        eta = d.get("eta_s")
        if eta is not None and eta > 0.5:
            self.eta_label.setText(
                f"ETA ~ {eta / 60:.1f} min" if eta >= 60 else f"ETA ~ {eta:.0f} s"
            )
            self.eta_label.show()
        else:
            self.eta_label.hide()

    def _show_error_dialog(self, title: str, exc: Exception) -> None:
        advice = classify_error(exc)
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle(title or advice.title)
        box.setText(advice.summary)
        if advice.steps:
            box.setInformativeText("Recommended fixes:\n• " + "\n• ".join(advice.steps))
        guide_btn = None
        if advice.issue_key and hasattr(self.window(), "open_diagnostics"):
            guide_btn = box.addButton(
                "Open Troubleshooting Guide", QMessageBox.ButtonRole.ActionRole
            )
        box.addButton(QMessageBox.StandardButton.Ok)
        box.exec()
        if guide_btn is not None and box.clickedButton() == guide_btn:
            self.window().open_diagnostics(issue_key=advice.issue_key)

    def _on_finished(self, result) -> None:
        self._busy = False
        self._cancel_event = None
        self.go_btn.setEnabled(True)
        self.local_file_btn.setEnabled(True)
        self.cancel_btn.setEnabled(False)
        self.eta_label.hide()

        has_existing = self._job is not None and Path(self._job.full_mix_path).is_file()
        self.process_btn.setEnabled(isinstance(result, OfflineJobResult) or has_existing)

        if isinstance(result, JobCancelled):
            self.stage_label.setText("Cancelled.")
            animate_progress_bar(self.progress, 0)
            return
        if isinstance(result, Exception):
            self.stage_label.setText(f"Error: {result}")
            animate_progress_bar(self.progress, 0)
            self._show_error_dialog("Offline Tracking Failed", result)
            return

        assert isinstance(result, OfflineJobResult)
        self._apply_job_result(result, from_history=False)
        self.process_btn.setEnabled(True)
        self._refresh_history_list()
        if (result.meta or {}).get("retracked"):
            voiced = int(np.isfinite(self._midi).sum()) if len(self._midi) else 0
            prev = (result.meta or {}).get("prev_voiced")
            sens = float((result.meta or {}).get("crepe_sensitivity") or 0.55)
            prev_s = f" (was {prev})" if prev is not None else ""
            self.stage_label.setText(
                f"Re-track done — CREPE {100 * sens:.0f}% · {voiced} voiced pts{prev_s}"
            )
            animate_progress_bar(self.progress, 100)

    def _apply_job_result(
        self, result: OfflineJobResult, *, from_history: bool = False
    ) -> None:
        from anm2.core.pipeline import resample_mono, save_wav

        self._stop_play()
        self._job = result
        self._sr = int(result.sample_rate)
        self._sr_full = self._sr
        self._sr_aca = self._sr

        if result.audio_full is not None and len(result.audio_full) > 0:
            self._audio_full = np.asarray(result.audio_full, dtype=np.float32)
        else:
            try:
                self._audio_full, sr_f = load_audio_mono(result.full_mix_path)
                self._sr_full = int(sr_f)
                self._sr = self._sr_full
            except Exception:
                self._audio_full = None

        if result.audio_acapella is not None and len(result.audio_acapella) > 0:
            self._audio_aca = np.asarray(result.audio_acapella, dtype=np.float32)
            self._sr_aca = self._sr_full
        else:
            self._audio_aca = None
            if result.acapella_path and Path(result.acapella_path).is_file():
                try:
                    aca, sr_a = load_audio_mono(result.acapella_path)
                    sr_a = int(sr_a)
                    if self._audio_full is not None and sr_a != self._sr_full:
                        aca = resample_mono(aca, sr_a, self._sr_full)
                        try:
                            save_wav(Path(result.acapella_path), aca, self._sr_full)
                        except Exception:
                            pass
                        sr_a = self._sr_full
                    self._audio_aca = aca
                    self._sr_aca = sr_a
                except Exception:
                    self._audio_aca = None

        self.title_label.setText(result.title)
        has_aca = (
            self._audio_aca is not None
            and result.acapella_t is not None
            and result.acapella_midi is not None
            and len(result.acapella_t) > 0
        )
        self.source_btn.blockSignals(True)
        self.source_btn.setEnabled(bool(has_aca and self._audio_full is not None))
        if has_aca:
            self.source_btn.setChecked(True)
            self._use_acapella = True
            self.source_btn.setText("Acapella")
            self._fit_btn(self.source_btn, "Acapella")
        else:
            self.source_btn.setChecked(False)
            self._use_acapella = False
            self.source_btn.setText("Full Mix")
            self._fit_btn(self.source_btn, "Full Mix")
            if self._audio_full is None:
                self.source_btn.setEnabled(False)
        self.source_btn.blockSignals(False)

        self._apply_source_arrays()
        self._sr = self._current_sr()
        audio = self._current_audio()
        audio_dur = (
            (len(audio) / float(self._sr)) if audio is not None and len(audio) > 0 else None
        )
        if audio_dur is not None and audio_dur > 0.05:
            self._t_min = 0.0
            self._t_max = float(audio_dur)
        elif len(self._t) > 1:
            self._t_min = float(self._t[0])
            self._t_max = float(self._t[-1])
        else:
            self._t_min = 0.0
            self._t_max = 1.0
        try:
            meta_dur = float((result.meta or {}).get("duration") or 0)
            if audio_dur is not None and audio_dur > 0.05:
                self._t_max = float(audio_dur)
            elif meta_dur > 0.05:
                self._t_max = meta_dur
        except Exception:
            pass

        self._apply_time_limits()
        self.play_btn.setEnabled(self._current_audio() is not None)
        has_pts = len(self._t) > 1 or self._t_max > self._t_min
        self.fit_btn.setEnabled(has_pts)
        self.live_btn.setEnabled(has_pts)
        self.process_btn.setEnabled(Path(result.full_mix_path).is_file())
        self._fit_all()
        self.setFocus(Qt.FocusReason.OtherFocusReason)

        dur = self._t_max - self._t_min
        prefix = "History" if from_history else "Ready"
        voiced = int(np.isfinite(self._midi).sum()) if len(self._midi) else 0
        aca_note = " · acapella" if has_aca else " · full mix only"
        track_note = f" · {voiced} pitch pts" if voiced else " · no pitch (Re-Track)"
        sens = (result.meta or {}).get("crepe_sensitivity")
        sens_note = (
            f" · CREPE {100 * float(sens):.0f}%"
            if sens is not None
            else f" · CREPE {self.crepe_sens_slider.value()}%"
        )
        self.stage_label.setText(
            f"{prefix} — {result.title} · {dur:.1f}s{aca_note}{track_note}{sens_note}"
        )
        animate_progress_bar(self.progress, 100)
        self._update_storage_label()

    def _on_source_toggle(self, checked: bool) -> None:
        self._use_acapella = bool(checked)
        txt = "Acapella" if checked else "Full Mix"
        self.source_btn.setText(txt)
        self._fit_btn(self.source_btn, txt)
        self._stop_play()
        self._sr = self._current_sr()
        self._apply_source_arrays()
        audio = self._current_audio()
        if audio is not None and len(audio) > 0:
            self._t_min = 0.0
            self._t_max = len(audio) / float(self._sr)
            self._apply_time_limits()
        self._ensure_curve_data(force=True)
        if not self._zoom_locked:
            self._fit_y_to_data()
        self.play_btn.setEnabled(self._current_audio() is not None)
        n = int(np.isfinite(self._midi).sum()) if len(self._midi) else 0
        src = "acapella" if self._use_acapella else "full mix"
        self.stage_label.setText(f"Showing CREPE of {src} · {n} voiced pts")

    def _current_sr(self) -> int:
        if self._use_acapella and self._audio_aca is not None:
            return int(self._sr_aca or self._sr)
        return int(self._sr_full or self._sr)

    def _ensure_curve_data(self, *, force: bool = False) -> None:
        if len(self._t) < 2:
            if force:
                self.curve.setData([], [])
                self._curve_key = None
            return
        key = (id(self._t), id(self._midi), len(self._t))
        if not force and key == self._curve_key:
            return
        self._curve_key = key
        self.curve.setData(self._t, self._midi, connect="finite")

    @staticmethod
    def _gate_midi_by_audio_energy(
        t: np.ndarray,
        midi: np.ndarray,
        audio: np.ndarray | None,
        sr: int,
        *,
        rel_floor: float = 0.07,
    ) -> np.ndarray:
        """Vectorized O(N) energy gate using cumulative sum of squares."""
        m = np.asarray(midi, dtype=np.float64).copy()
        if audio is None or len(audio) < 64 or len(t) == 0:
            return m
        arr = np.asarray(audio, dtype=np.float32).reshape(-1)
        peak = float(np.max(np.abs(arr))) if len(arr) else 0.0
        if peak < 1e-8:
            return np.full_like(m, np.nan)
        thr = peak * float(rel_floor)
        half = max(32, int(0.02 * sr))

        cs2 = np.empty(len(arr) + 1, dtype=np.float64)
        cs2[0] = 0.0
        np.cumsum(np.square(arr, dtype=np.float64), out=cs2[1:])

        centers = np.clip(
            np.rint(np.asarray(t, dtype=np.float64) * float(sr)).astype(np.int64),
            0,
            len(arr) - 1,
        )
        a0 = np.maximum(0, centers - half)
        a1 = np.minimum(len(arr), centers + half)
        valid = a1 > a0
        rms = np.zeros(len(t), dtype=np.float64)
        rms[valid] = np.sqrt(np.maximum(0.0, (cs2[a1[valid]] - cs2[a0[valid]]) / (a1[valid] - a0[valid])))
        m[rms < thr] = np.nan
        return m

    def _display_energy_floor(self, *, acapella: bool) -> float:
        s = self._crepe_sensitivity_01()
        return float(0.12 - 0.09 * s) if acapella else float(0.07 - 0.05 * s)

    def _apply_source_arrays(self) -> None:
        job = self._job
        if job is None:
            self._t = np.zeros(0)
            self._midi = np.zeros(0)
            self._curve_key = None
            self.curve.setData([], [])
            return
        use_aca = (
            self._use_acapella
            and job.acapella_t is not None
            and job.acapella_midi is not None
            and len(job.acapella_t) > 0
        )
        if use_aca:
            t = np.asarray(job.acapella_t, dtype=np.float64).reshape(-1)
            m = np.asarray(job.acapella_midi, dtype=np.float64).reshape(-1)
            gate_audio = self._audio_aca
            gate_sr = int(self._sr_aca or self._sr)
        else:
            t = np.asarray(job.full_t, dtype=np.float64).reshape(-1)
            m = np.asarray(job.full_midi, dtype=np.float64).reshape(-1)
            gate_audio = self._audio_full
            gate_sr = int(self._sr_full or self._sr)
            if self._use_acapella and self._audio_aca is not None:
                self.source_btn.setText("Full Mix (no aca)")
                self._fit_btn(self.source_btn, "Full Mix (no aca)")
        n = min(len(t), len(m))
        t, m = t[:n].copy(), m[:n].copy()
        if n > 1 and np.any(np.diff(t) < 0):
            order = np.argsort(t)
            t, m = t[order], m[order]

        if (job.meta or {}).get("crepe_sensitivity") is None:
            m = self._gate_midi_by_audio_energy(
                t, m, gate_audio, gate_sr, rel_floor=self._display_energy_floor(acapella=use_aca)
            )

        self._t = t
        self._midi = m
        self._curve_key = None
        self._ensure_curve_data(force=True)

    def _current_audio(self) -> np.ndarray | None:
        if self._use_acapella and self._audio_aca is not None:
            return self._audio_aca
        return self._audio_full

    def _fit_y_to_visible(self, x0: float, x1: float) -> None:
        if self._zoom_locked or len(self._midi) == 0 or len(self._t) < 1:
            return
        i0 = max(0, min(int(np.searchsorted(self._t, x0, side="left")), len(self._midi) - 1))
        i1 = max(i0 + 1, min(len(self._midi), int(np.searchsorted(self._t, x1, side="right"))))
        vals = self._midi[i0:i1]
        vals = vals[np.isfinite(vals)]
        if len(vals) == 0:
            return
        y0 = float(np.min(vals)) - 3
        y1 = float(np.max(vals)) + 3
        if y1 - y0 < 12:
            mid = 0.5 * (y0 + y1)
            y0, y1 = mid - 6, mid + 6
        self._set_y(max(MIDI_MIN - 0.5, y0), min(MIDI_MAX + 0.5, y1))

    def _fit_y_to_data(self) -> None:
        if self._zoom_locked or len(self._midi) == 0:
            return
        vals = self._midi[np.isfinite(self._midi)]
        if len(vals) == 0:
            return
        y0 = float(np.min(vals)) - 3
        y1 = float(np.max(vals)) + 3
        if y1 - y0 < 12:
            mid = 0.5 * (y0 + y1)
            y0, y1 = mid - 6, mid + 6
        self._set_y(max(MIDI_MIN - 0.5, y0), min(MIDI_MAX + 0.5, y1))

    def _apply_time_limits(self) -> None:
        if self._t_max <= self._t_min:
            self._t_max = self._t_min + 1.0
        span = max(0.15, self._t_max - self._t_min)
        self._vb.set_time_limits(self._t_min, self._t_max)
        self.plot.setLimits(
            xMin=self._t_min,
            xMax=self._t_max,
            yMin=MIDI_MIN - 0.5,
            yMax=MIDI_MAX + 0.5,
            minXRange=0.15,
            maxXRange=span,
        )

    def _fit_all(self) -> None:
        t0, t1 = self._t_min, self._t_max
        if t1 <= t0 and len(self._t) >= 2:
            t0, t1 = float(self._t[0]), float(self._t[-1])
        if t1 <= t0:
            t1 = t0 + 1.0
        self._t_min = t0
        self._t_max = t1
        self._follow_playhead = False
        self._apply_time_limits()
        self._view_span = t1 - t0
        target_y: tuple[float, float] | None = None
        if not self._zoom_locked:
            self._user_y_zoom = False
            if len(self._midi) > 0:
                vals = self._midi[np.isfinite(self._midi)]
                if len(vals) > 0:
                    y0 = float(np.min(vals)) - 3
                    y1 = float(np.max(vals)) + 3
                    if y1 - y0 < 12:
                        mid = 0.5 * (y0 + y1)
                        y0, y1 = mid - 6, mid + 6
                    target_y = (max(MIDI_MIN - 0.5, y0), min(MIDI_MAX + 0.5, y1))
        animate_viewbox_range(
            self._vb,
            (t0, t1),
            target_y,
            duration_ms=200,
            set_x=lambda a, b: self._set_x(a, b, refresh_curve=True),
            set_y=self._set_y,
        )
        self.playhead.blockSignals(True)
        self.playhead.setValue(t0)
        self.playhead.blockSignals(False)
        self._update_readout_at(t0, force=True)

    def _on_plot_clicked(self, event) -> None:
        try:
            if event.button() != Qt.MouseButton.LeftButton:
                return
            if hasattr(event, "double") and event.double():
                return
            pos = event.scenePos()
            if not self._vb.sceneBoundingRect().contains(pos):
                return
            mouse = self._vb.mapSceneToView(pos)
            t = float(np.clip(mouse.x(), self._t_min, self._t_max))
            self.playhead.blockSignals(True)
            self.playhead.setValue(t)
            self.playhead.blockSignals(False)
            self.pos_label.setText(f"{t:.2f} s")
            self._update_readout_at(t, force=True)
            with self._play_lock:
                self._play_pos = int(t * self._sr)
            if hasattr(event, "accept"):
                event.accept()
        except Exception:
            pass

    def _on_playhead_moved(self) -> None:
        t = max(self._t_min, min(self._t_max, float(self.playhead.value())))
        if self._playing:
            with self._play_lock:
                self._play_pos = int(t * self._sr)
        self.pos_label.setText(f"{t:.2f} s")
        self._playhead_move_timer.start(40)

    def _apply_playhead_readout(self) -> None:
        t = max(self._t_min, min(self._t_max, float(self.playhead.value())))
        self._update_readout_at(t, force=True)

    def _update_readout_at(self, t: float, *, force: bool = False) -> None:
        if len(self._t) == 0:
            return
        now = time.perf_counter() * 1000.0
        if not force and (now - self._last_readout_ms) < 60.0:
            return
        self._last_readout_ms = now

        i = max(0, min(int(np.searchsorted(self._t, t, side="left")), len(self._t) - 1))
        if i > 0 and abs(self._t[i - 1] - t) < abs(self._t[i] - t):
            i -= 1
        m = self._midi[i]
        if np.isfinite(m):
            note = frequency_to_note(midi_to_frequency(m))
            note_s = note["note"]
            hz = midi_to_frequency(m)
            hz_s = f"{hz:.1f} Hz"
            cents = note["cents"]
            sign = "+" if cents >= 0 else ""
            if self.note_label.text() != note_s:
                self.note_label.setText(note_s)
            if self.hz_label.text() != hz_s:
                self.hz_label.setText(hz_s)
            self.cents_label.setText(f"({sign}{cents:.0f}¢)")
            self.pitch_hline.setValue(float(m))
            if not self.pitch_hline.isVisible():
                self.pitch_hline.show()
            tag = f"{note_s}  ({hz:.1f} Hz)"
            if (
                tag != self._pitch_tag_text
                or self._pitch_tag_midi is None
                or abs(float(m) - self._pitch_tag_midi) > 0.05
            ):
                self._place_pitch_tag(float(m), tag)
        else:
            if self.note_label.text() != "—":
                self.note_label.setText("—")
            if self.hz_label.text() != "— Hz":
                self.hz_label.setText("— Hz")
            self.cents_label.setText("cents: —")
            if self.pitch_hline.isVisible():
                self.pitch_hline.hide()
            if self.pitch_tag.isVisible():
                self.pitch_tag.hide()
                self._pitch_tag_text = ""
                self._pitch_tag_midi = None

    def _toggle_play(self) -> None:
        if self._playing:
            self._stop_play()
            return
        audio = self._current_audio()
        if audio is None or len(audio) == 0:
            return

        self._stop_play()
        native_sr = int(self._current_sr())
        self._sr = native_sr
        t = max(0.0, float(self.playhead.value()))
        audio_native = np.ascontiguousarray(audio, dtype=np.float32).reshape(-1)

        with self._play_lock:
            self._play_pos = int(t * native_sr)
            self._play_audio = audio_native
            self._playing = True
        self.play_btn.setText("Pause")

        def callback(outdata, frames, time_info, status):  # noqa: ARG001
            with self._play_lock:
                if not self._playing:
                    outdata.fill(0)
                    return
                pos = self._play_pos
                buf = self._play_audio
                end = min(len(buf), pos + frames)
                n = end - pos
                if n <= 0:
                    outdata.fill(0)
                    self._playing = False
                    return
                chunk = buf[pos:end]
                gain = float(self._output_volume)
                if gain < 0.999:
                    chunk = chunk * gain
                ch = outdata.shape[1] if outdata.ndim > 1 else 1
                if ch >= 2:
                    outdata[:n, 0] = chunk
                    outdata[:n, 1] = chunk
                    if n < frames:
                        outdata[n:, :] = 0
                else:
                    outdata[:n, 0] = chunk
                    if n < frames:
                        outdata[n:, 0] = 0
                self._play_pos = end
                if end >= len(buf):
                    self._playing = False

        try:
            from anm2.core.audio_io import open_output_stream

            out_dev = self.selected_output_device()
            self._play_stream, stream_sr, _ch = open_output_stream(
                callback,
                sample_rate=native_sr,
                device=out_dev,
                channels_prefer=2,
            )
            if int(stream_sr) != native_sr and len(audio_native) > 1:
                from anm2.core.pipeline import resample_mono

                resampled = resample_mono(audio_native, native_sr, int(stream_sr))
                with self._play_lock:
                    t_now = self._play_pos / float(max(1, native_sr))
                    self._play_audio = resampled
                    self._play_pos = int(t_now * stream_sr)
                self._sr = int(stream_sr)
            self._play_timer.start(80)
        except Exception as e:
            self._stop_play()
            self._show_error_dialog("Playback Error", e)

    def _stop_play(self) -> None:
        with self._play_lock:
            self._playing = False
        self._play_timer.stop()
        stream = self._play_stream
        self._play_stream = None
        if stream is not None:
            try:
                stream.abort()
            except Exception:
                try:
                    stream.stop()
                except Exception:
                    pass
            try:
                stream.close()
            except Exception:
                pass
        with self._play_lock:
            self._play_audio = np.zeros(0, dtype=np.float32)
        self.play_btn.setText("Play")

    def _poll_playhead(self) -> None:
        with self._play_lock:
            playing = self._playing
            pos = self._play_pos
        if not playing:
            self._stop_play()
            return
        t = pos / float(max(1, self._sr))
        self.playhead.blockSignals(True)
        self.playhead.setValue(t)
        self.playhead.blockSignals(False)
        self.pos_label.setText(f"{t:.2f} s")
        self._update_readout_at(t, force=False)
        x0, x1 = self._vb.viewRange()[0]
        span = max(4.0, x1 - x0)
        if self._follow_playhead or (t > x1 - 0.4):
            if self._follow_playhead:
                nx0 = max(self._t_min, t - span * 0.35)
                nx1 = min(self._t_max, nx0 + span)
                if nx1 - nx0 < span * 0.9:
                    nx0 = max(self._t_min, nx1 - span)
            else:
                nx0 = max(self._t_min, t - span * 0.25)
                nx1 = min(self._t_max, t + span * 0.75)
            self._set_x(nx0, nx1, refresh_curve=False)

    def shutdown(self) -> None:
        self._stop_play()
        app = QApplication.instance()
        if app is not None:
            try:
                app.removeEventFilter(self)
            except Exception:
                pass
