"""
Main application window — Pastel Pink + Apple Liquid Glass design,
zero-stall deferred initialization, O(log N) live pitch history, Bluetooth HFP
protection, and background yt-dlp updater integration.
"""

from __future__ import annotations

import logging
import os
import threading
import time

import numpy as np
import pyqtgraph as pg
from PyQt6.QtCore import QEvent, QObject, QTimer, Qt, pyqtSignal
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import (
    QAbstractSpinBox,
    QApplication,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QSlider,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from anm2.core.audio_io import (
    SYSTEM_AUDIO_ID,
    is_bluetooth_device,
    list_input_devices,
    list_output_devices,
    pick_best_input_device,
    refresh_host_devices,
    resolve_device_in_list,
)
from anm2.core.crepe import preload_async
from anm2.core.diagnostics import classify_error
from anm2.core.engine import (
    AUDIO_STORE_SECONDS,
    PITCH_FMAX,
    PITCH_FMIN,
    AudioEngine,
)
from anm2.core.notes import (
    MIDI_MAX,
    MIDI_MIN,
    all_midi_notes,
    frequency_to_midi,
    is_c_note,
)
from anm2.core.prefs import load_prefs, save_prefs
from anm2.core.recorder import SessionPlayer
from anm2.core.system_audio import system_audio_available
from anm2.core.updater import UpdateStatus, check_and_maybe_update
from anm2.core.vocal import demucs_available

from .animations import (
    animate_stack_transition,
    animate_viewbox_range,
    animate_widget_height,
    install_button_animations,
    warm_stack_cache,
)
from .components import HzAxis, NoteAxis, PanAwareViewBox, style_pitch_plot
from .diagnostics_dialog import DiagnosticsDialog
from .macos_glass import apply_macos_glass, prepare_translucent_window
from .glass_widgets import (
    GlassCard,
    LevelMeter,
    SegmentedTabBar,
    StatusPill,
    TuningMeter,
    WarningBanner,
    install_glass_combos,
    make_glass_divider,
)
from .offline_tab import OfflineTrackingTab
from .theme import apply_theme, get_theme, is_dark_mode

logger = logging.getLogger(__name__)

HISTORY_VIEW_SECONDS = 12.0
HISTORY_STORE_SECONDS = AUDIO_STORE_SECONDS
PLOT_MAX_POINTS = 1400
DEFAULT_MIDI_CENTER = 60
DEFAULT_MIDI_SPAN = 24
UI_HZ = 60.0


class _WindowBridge(QObject):
    update_ready = pyqtSignal(object)
    crepe_ready = pyqtSignal(bool, str)


class MonitorWindow(QMainWindow):
    """Dark-Mode-Only Pink Apple Liquid Glass window for Live & Offline Pitch Tracking."""

    def __init__(self) -> None:
        super().__init__()
        prepare_translucent_window(self)
        self.setWindowTitle("Audio Note Monitor")
        self.setMinimumSize(940, 640)

        self._prefs = load_prefs()
        self._dark_mode = True
        self._prefs["dark_mode"] = True
        app = QApplication.instance()
        if app is not None:
            apply_theme(app, dark=True)
        self.resize(
            max(940, int(self._prefs.get("window_w", 1240))),
            max(640, int(self._prefs.get("window_h", 820))),
        )

        self.engine = AudioEngine()
        self.player = SessionPlayer(self.engine.recorder)
        self._bridge = _WindowBridge(self)
        self._bridge.update_ready.connect(self._apply_update_status)
        self._bridge.crepe_ready.connect(self._on_crepe_preloaded)

        self._last_update_status: UpdateStatus | None = None
        self._closing = False

        # Pre-allocated contiguous numpy pitch history (~40 Hz x 600s = 24,000 pts)
        self._hist_cap = int(HISTORY_STORE_SECONDS * 40)
        self._hist_t = np.empty(self._hist_cap, dtype=np.float64)
        self._hist_midi = np.empty(self._hist_cap, dtype=np.float64)
        self._hist_len = 0

        self._note_lines: list[pg.InfiniteLine] = []
        self._zoom_locked = bool(self._prefs.get("lock_zoom", False))
        self._spectrum_visible = bool(self._prefs.get("spectrum_visible", True))
        self._follow_live = True
        self._setting_x_range = False
        self._view_span_x = HISTORY_VIEW_SECONDS
        self._playhead_t = 0.0
        self._prefs_ready = False
        self._user_manual_y_zoom = False
        self._last_note_color = ""
        self._last_note_text = ""
        self._last_hz_text = ""
        self._last_cents_text = ""
        self._pitch_tag_text = ""
        self._frame = 0
        self._smooth_right: float | None = None
        self._last_ui_wall = time.perf_counter()
        self._last_hist_session_t = -1.0
        self._ui_hz = UI_HZ
        self._idle_ui_hz = 4.0
        self._output_volume = 0.80

        self._build_ui()
        self._draw_all_note_guides()

        self.timer = QTimer(self)
        self.timer.timeout.connect(self._tick)
        self._set_ui_timer_active(False)

        # Zero-stall post-show initialization: runs right after first paint
        QTimer.singleShot(0, self._post_show_init)

    # ── UI Construction ──────────────────────────────────────────────────

    def _build_ui(self) -> None:
        th = get_theme()
        shell = QWidget()
        shell.setObjectName("MainShell")
        self.setCentralWidget(shell)

        root = QVBoxLayout(shell)
        root.setContentsMargins(12, 10, 12, 12)
        root.setSpacing(10)

        # ── Global Navigation & Master Audio Command Bar ─────────────────
        hdr_card = GlassCard(radius=20, shadow=False)
        hdr = QHBoxLayout(hdr_card)
        hdr.setContentsMargins(10, 6, 10, 6)
        hdr.setSpacing(8)

        self.badge_icon = QLabel("♪")
        self.badge_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.badge_icon.setFixedSize(32, 32)
        self.badge_icon.setStyleSheet(
            """
            background: qlineargradient(x1:0, y1:0, x2:1, y2:1,
                stop:0 rgba(255, 255, 255, 42),
                stop:1 rgba(255, 134, 188, 38));
            color: #FF8EC0;
            border: 1px solid rgba(255, 255, 255, 92);
            border-radius: 10px;
            font-size: 16px;
            font-weight: 800;
            """
        )
        hdr.addWidget(self.badge_icon)

        self.seg_tabs = SegmentedTabBar(["Live Monitor", "Song Studio"])
        self.seg_tabs.currentChanged.connect(self._on_page_changed)
        hdr.addWidget(self.seg_tabs)

        hdr.addSpacing(12)
        hdr.addStretch(1)

        out_lbl = QLabel("OUTPUT")
        out_lbl.setObjectName("SectionLabel")
        hdr.addWidget(out_lbl)

        self.output_combo = QComboBox()
        self.output_combo.setMinimumWidth(165)
        self.output_combo.setMaximumWidth(560)
        self.output_combo.setMinimumContentsLength(28)
        self.output_combo.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
        )
        self.output_combo.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.output_combo.setToolTip("Master audio output device (Live playback & Song Studio)")
        self.output_combo.currentIndexChanged.connect(lambda *_: self._persist_prefs())
        hdr.addWidget(self.output_combo, 6)

        self.refresh_btn = QPushButton("↻")
        self.refresh_btn.setFixedSize(30, 30)
        self.refresh_btn.setStyleSheet(
            "QPushButton { padding: 0px; font-size: 15px; border-radius: 15px; }"
        )
        self.refresh_btn.setToolTip("Rescan audio input & output devices")
        self.refresh_btn.clicked.connect(self._populate_devices)
        hdr.addWidget(self.refresh_btn)

        hdr.addWidget(make_glass_divider(height=18))

        vol_lbl = QLabel("VOL")
        vol_lbl.setObjectName("SectionLabel")
        hdr.addWidget(vol_lbl)

        self.volume_slider = QSlider(Qt.Orientation.Horizontal)
        self.volume_slider.setRange(0, 100)
        self.volume_slider.setValue(80)
        self.volume_slider.setFixedWidth(72)
        self.volume_slider.setToolTip("Master playback volume")
        self.volume_slider.valueChanged.connect(self._on_output_volume)
        hdr.addWidget(self.volume_slider)

        self.volume_value = QLabel("80%")
        self.volume_value.setObjectName("MonoBadge")
        self.volume_value.setMinimumWidth(48)
        self.volume_value.setAlignment(Qt.AlignmentFlag.AlignCenter)
        hdr.addWidget(self.volume_value)

        hdr.addWidget(make_glass_divider(height=18))

        self.status_pill = StatusPill("Checking…")
        self.status_pill.setToolTip("Open Updates & Health, Download Auth & Troubleshooting")
        self.status_pill.clicked.connect(lambda: self.open_diagnostics())
        hdr.addWidget(self.status_pill)

        root.addWidget(hdr_card)

        # ── Content Stack ────────────────────────────────────────────────
        self.stack = QStackedWidget()
        self.stack.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)

        live_page = QWidget()
        live_page.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        live_layout = QVBoxLayout(live_page)
        live_layout.setContentsMargins(0, 2, 0, 0)
        live_layout.setSpacing(10)

        # ── Live Zone 1: Categorized Capture & Signal Filter Card ────────
        ctrl_card = GlassCard(radius=18)
        ctrl_vbox = QVBoxLayout(ctrl_card)
        ctrl_vbox.setContentsMargins(14, 10, 14, 10)
        ctrl_vbox.setSpacing(8)

        # Row 1: Input Source, AI Engine & Session Start/Stop
        capture_row = QHBoxLayout()
        capture_row.setSpacing(8)
        cap_tag = QLabel("INPUT")
        cap_tag.setObjectName("CategoryPill")
        capture_row.addWidget(cap_tag)

        self.device_combo = QComboBox()
        self.device_combo.setMinimumWidth(180)
        self.device_combo.setToolTip(
            "Input source for live tracking. Prefer System Audio or MacBook Mic to avoid Bluetooth Hands-Free mode."
        )
        self.device_combo.currentIndexChanged.connect(self._on_input_combo_changed)
        capture_row.addWidget(self.device_combo, 1)

        self.engine_badge = QLabel(self.engine.backend_summary())
        self.engine_badge.setObjectName("MonoBadge")
        self.engine_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        capture_row.addWidget(self.engine_badge)

        self.mix_btn = QPushButton("Full Mix: OFF")
        self.mix_btn.setCheckable(True)
        self.mix_btn.setChecked(False)
        self.mix_btn.setToolTip(
            "OFF (default): solo vocal or clean microphone.\nON: attenuate accompaniment before CREPE pitch tracking."
        )
        self.mix_btn.toggled.connect(self._on_toggle_full_mix)
        capture_row.addWidget(self.mix_btn)

        self.start_btn = QPushButton("Start")
        self.start_btn.setObjectName("PrimaryCTA")
        self.start_btn.setMinimumWidth(104)
        self.start_btn.clicked.connect(self._toggle)
        capture_row.addWidget(self.start_btn)
        ctrl_vbox.addLayout(capture_row)

        # Row 2: Dedicated Signal Conditioning / DSP Filters
        det_row = QHBoxLayout()
        det_row.setSpacing(10)

        flt_tag = QLabel("FILTERS")
        flt_tag.setObjectName("CategoryPill")
        det_row.addWidget(flt_tag)

        sens_lbl = QLabel("NOISE GATE")
        sens_lbl.setObjectName("SectionLabel")
        det_row.addWidget(sens_lbl)
        self.sens_slider = QSlider(Qt.Orientation.Horizontal)
        self.sens_slider.setRange(1, 100)
        self.sens_slider.setValue(20)
        self.sens_slider.setMinimumWidth(90)
        self.sens_slider.setToolTip("Input RMS gate threshold (lower = picks up softer vocals)")
        self.sens_slider.valueChanged.connect(self._on_sens)
        det_row.addWidget(self.sens_slider, 1)
        self.sens_value = QLabel("0.020")
        self.sens_value.setObjectName("MonoBadge")
        self.sens_value.setMinimumWidth(48)
        self.sens_value.setAlignment(Qt.AlignmentFlag.AlignCenter)
        det_row.addWidget(self.sens_value)

        det_row.addWidget(make_glass_divider(height=18))

        hp_lbl = QLabel("LOW CUT")
        hp_lbl.setObjectName("SectionLabel")
        det_row.addWidget(hp_lbl)
        self.hp_slider = QSlider(Qt.Orientation.Horizontal)
        self.hp_slider.setRange(40, 200)
        self.hp_slider.setValue(90)
        self.hp_slider.setMinimumWidth(90)
        self.hp_slider.setToolTip("High-pass filter cutoff to reject desk rumble & bass (Hz)")
        self.hp_slider.valueChanged.connect(self._on_hp)
        det_row.addWidget(self.hp_slider, 1)
        self.hp_value = QLabel("90 Hz")
        self.hp_value.setObjectName("MonoBadge")
        self.hp_value.setMinimumWidth(52)
        self.hp_value.setAlignment(Qt.AlignmentFlag.AlignCenter)
        det_row.addWidget(self.hp_value)

        ctrl_vbox.addLayout(det_row)
        live_layout.addWidget(ctrl_card)

        # Contextual Bluetooth Hands-Free Warning Banner
        self.bt_banner = WarningBanner()
        self.bt_banner.actionClicked.connect(self._switch_to_safe_input)
        live_layout.addWidget(self.bt_banner)

        # ── Live Zone 2: Pitch Telemetry Readout Cards ───────────────────
        readouts = QHBoxLayout()
        readouts.setSpacing(10)

        # Card 1: Detected Note & Cents Tuning (focal Liquid Glass lens)
        self.note_card = GlassCard(radius=18, tint="pink")
        note_layout = QVBoxLayout(self.note_card)
        note_layout.setContentsMargins(16, 10, 16, 10)
        note_layout.setSpacing(3)
        note_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        note_hdr = QLabel("DETECTED NOTE")
        note_hdr.setObjectName("SectionLabel")
        note_hdr.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.note_label = QLabel("—")
        self.note_label.setObjectName("HeroNote")
        self.note_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.tuning_meter = TuningMeter()
        self.cents_label = QLabel("Ready — press Start")
        self.cents_label.setObjectName("MutedLabel")
        self.cents_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        note_layout.addWidget(note_hdr)
        note_layout.addWidget(self.note_label)
        note_layout.addWidget(self.tuning_meter)
        note_layout.addWidget(self.cents_label)
        readouts.addWidget(self.note_card, 2)

        # Card 2: Frequency & Ideal Pitch Target
        self.hz_card = GlassCard(radius=18)
        hz_layout = QVBoxLayout(self.hz_card)
        hz_layout.setContentsMargins(16, 10, 16, 10)
        hz_layout.setSpacing(4)
        hz_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        hz_hdr = QLabel("PITCH FREQUENCY")
        hz_hdr.setObjectName("SectionLabel")
        hz_hdr.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.hz_label = QLabel("— Hz")
        self.hz_label.setObjectName("HeroHz")
        self.hz_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.ideal_label = QLabel("ideal: —")
        self.ideal_label.setObjectName("MutedLabel")
        self.ideal_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        hz_layout.addWidget(hz_hdr)
        hz_layout.addWidget(self.hz_label)
        hz_layout.addWidget(self.ideal_label)
        readouts.addWidget(self.hz_card, 2)

        # Card 3: Input Signal Level Meter
        self.level_card = GlassCard(radius=18)
        lvl_layout = QVBoxLayout(self.level_card)
        lvl_layout.setContentsMargins(14, 10, 14, 10)
        lvl_layout.setSpacing(6)
        lvl_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lvl_hdr = QLabel("SIGNAL LEVEL")
        lvl_hdr.setObjectName("SectionLabel")
        lvl_hdr.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.level_meter = LevelMeter()
        self.level_db_label = QLabel("silent")
        self.level_db_label.setObjectName("MonoBadge")
        self.level_db_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lvl_layout.addWidget(lvl_hdr)
        lvl_layout.addWidget(self.level_meter)
        lvl_layout.addWidget(self.level_db_label, 0, Qt.AlignmentFlag.AlignCenter)
        readouts.addWidget(self.level_card, 1)

        live_layout.addLayout(readouts)

        # ── Live Zone 3: Pitch Timeline & Collapsible Spectrum Workspace ─
        pg.setConfigOptions(antialias=True, background=None, foreground=th.text_secondary)

        notes_card = GlassCard(radius=18, tint="timeline")
        notes_card_lay = QVBoxLayout(notes_card)
        notes_card_lay.setContentsMargins(12, 8, 12, 10)
        notes_card_lay.setSpacing(6)

        # Integrated Timeline Transport & View Header Bar
        timeline_hdr = QHBoxLayout()
        timeline_hdr.setSpacing(8)
        tl_title = QLabel("PITCH TIMELINE")
        tl_title.setObjectName("SectionLabel")
        timeline_hdr.addWidget(tl_title)
        timeline_hdr.addWidget(make_glass_divider(height=16))

        self.play_btn = QPushButton("Play")
        self.play_btn.setToolTip("Play recorded session audio from the gold playhead (Spacebar)")
        self.play_btn.clicked.connect(self._toggle_playback)
        timeline_hdr.addWidget(self.play_btn)

        self.playhead_label = QLabel("0.0s")
        self.playhead_label.setObjectName("MonoBadge")
        timeline_hdr.addWidget(self.playhead_label)

        self.live_btn = QPushButton("Jump to Live")
        self.live_btn.setToolTip("Snap timeline back to live incoming pitch")
        self.live_btn.clicked.connect(self._jump_to_live)
        timeline_hdr.addWidget(self.live_btn)

        timeline_hdr.addStretch(1)

        self.lock_btn = QPushButton("Lock Zoom")
        self.lock_btn.setCheckable(True)
        self.lock_btn.toggled.connect(self._on_lock_zoom)
        timeline_hdr.addWidget(self.lock_btn)

        self.spec_btn = QPushButton("Spectrum: ON")
        self.spec_btn.setCheckable(True)
        self.spec_btn.setToolTip("Show or hide the live FFT harmonic spectrum drawer")
        self.spec_btn.toggled.connect(self._on_toggle_spectrum)
        timeline_hdr.addWidget(self.spec_btn)

        notes_card_lay.addLayout(timeline_hdr)

        right_note = NoteAxis(orientation="right")
        self._notes_vb = PanAwareViewBox(on_user_view_change=self._on_user_pan)
        self.plot_notes = pg.PlotWidget(
            axisItems={"right": right_note},
            viewBox=self._notes_vb,
            background=None,
        )
        pi = self.plot_notes.getPlotItem()
        pi.hideAxis("left")
        pi.showAxis("right")
        pi.getAxis("right").setLabel("Note")
        pi.getAxis("bottom").setLabel("Time", units="s")
        pi.showGrid(x=True, y=False, alpha=0.35)

        vb = self._notes_vb
        vb.setMouseEnabled(x=True, y=True)
        vb.setMenuEnabled(False)

        self.hz_axis = HzAxis(orientation="right")
        self.hz_axis.setLabel("Hz")
        self.hz_axis.linkToView(vb)
        try:
            pi.layout.addItem(self.hz_axis, 2, 3)
        except Exception:
            pi.layout.addItem(self.hz_axis, 2, 2)
        vb.sigResized.connect(lambda: self.hz_axis.linkToView(vb))
        style_pitch_plot(self.plot_notes, vb, self.hz_axis)

        self.plot_notes.setXRange(0.0, HISTORY_VIEW_SECONDS, padding=0)
        self.plot_notes.setYRange(
            DEFAULT_MIDI_CENTER - DEFAULT_MIDI_SPAN / 2,
            DEFAULT_MIDI_CENTER + DEFAULT_MIDI_SPAN / 2,
        )
        self.plot_notes.setLimits(yMin=MIDI_MIN - 0.5, yMax=MIDI_MAX + 0.5)

        self.curve_notes = self.plot_notes.plot(
            pen=pg.mkPen(color=th.accent_pink, width=2.6, style=Qt.PenStyle.SolidLine),
            name="pitch",
            connect="finite",
            antialias=True,
        )
        try:
            self.curve_notes.setClipToView(False)
            self.curve_notes.setDownsampling(auto=False)
        except Exception:
            pass

        self.pitch_hline = pg.InfiniteLine(
            pos=DEFAULT_MIDI_CENTER,
            angle=0,
            pen=pg.mkPen(color=th.accent_soft, width=1.8),
            movable=False,
        )
        self.pitch_hline.setZValue(20)
        self.plot_notes.addItem(self.pitch_hline)
        self.pitch_hline.hide()

        self.pitch_tag = pg.TextItem(
            text="",
            color=th.text_primary,
            anchor=(1.0, 0.5),
            fill=pg.mkBrush(*th.tag_fill_rgba),
            border=pg.mkPen(color=th.accent_soft, width=1),
        )
        self.pitch_tag.setZValue(25)
        self.plot_notes.addItem(self.pitch_tag)
        self.pitch_tag.hide()

        self.playhead_line = pg.InfiniteLine(
            pos=0,
            angle=90,
            movable=True,
            pen=pg.mkPen(color=th.playhead_gold, width=2.0),
            label="▶",
            labelOpts={"position": 0.92, "color": "#090B10", "fill": th.playhead_gold},
        )
        self.playhead_line.setZValue(30)
        self.playhead_line.sigPositionChanged.connect(self._on_playhead_moved)
        self.plot_notes.addItem(self.playhead_line)
        self.plot_notes.scene().sigMouseClicked.connect(self._on_plot_clicked)
        self.plot_notes.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding
        )
        notes_card_lay.addWidget(self.plot_notes)
        live_layout.addWidget(notes_card, 3)

        self.spec_card = GlassCard(radius=18, tint="timeline")
        spec_lay = QVBoxLayout(self.spec_card)
        spec_lay.setContentsMargins(12, 8, 12, 8)
        spec_lay.setSpacing(4)
        spec_hdr = QHBoxLayout()
        spec_lbl = QLabel("HARMONIC SPECTRUM (FFT)")
        spec_lbl.setObjectName("SectionLabel")
        spec_hdr.addWidget(spec_lbl)
        spec_hdr.addStretch(1)
        spec_lay.addLayout(spec_hdr)

        self.plot_spec = pg.PlotWidget(background=None)
        self.plot_spec.showGrid(x=True, y=True, alpha=0.30)
        self.plot_spec.setLabel("left", "dB")
        self.plot_spec.setLabel("bottom", "Frequency", units="Hz")
        style_pitch_plot(self.plot_spec, self.plot_spec.getPlotItem().getViewBox())
        self.plot_spec.setXRange(0, 2500)
        self.plot_spec.setYRange(-90, 0)
        self.curve_spec = self.plot_spec.plot(
            pen=pg.mkPen(color=th.accent_pink, width=1.6),
            fillLevel=-90,
            brush=pg.mkBrush(*th.spec_brush_rgba),
        )
        self.peak_line = pg.InfiniteLine(
            pos=0, angle=90, pen=pg.mkPen(color=th.accent_dim, width=1.8)
        )
        self.plot_spec.addItem(self.peak_line)
        self.plot_spec.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding
        )
        spec_lay.addWidget(self.plot_spec)
        live_layout.addWidget(self.spec_card, 2)

        self.offline_tab = OfflineTrackingTab(self, defer_io_scan=True)
        self.stack.addWidget(live_page)
        self.stack.addWidget(self.offline_tab)
        root.addWidget(self.stack, 1)

        app = QApplication.instance()
        if app is not None:
            app.installEventFilter(self)
        install_glass_combos(self)
        install_button_animations(self)

    # ── Post-Show Deferred Startup (Devices, CREPE Warm, Auto-Updater) ──

    def _post_show_init(self) -> None:
        if self._closing:
            return
        self._populate_devices()
        self._apply_prefs_to_ui()
        self._prefs_ready = True
        self._update_bluetooth_warning()

        # Restore active tab (0 = Live, 1 = Separate Audio & Library)
        last_page = int(self._prefs.get("last_page", 0) or 0)
        if last_page in (0, 1):
            self.seg_tabs.setCurrentIndex(last_page, emit=False)
            self.stack.setCurrentIndex(last_page)

        QTimer.singleShot(120, self._warm_transition_cache)

        # Warm torch + CREPE silently in background after UI is interactive
        preload_async(
            on_ready=lambda ok, label: self._bridge.crepe_ready.emit(ok, label),
            warm_model=True,
        )

        # Non-blocking background yt-dlp update check (offline safe)
        if os.environ.get("ANM2_SKIP_STARTUP_NETWORK") != "1":
            threading.Thread(
                target=self._run_startup_update_check,
                daemon=True,
                name="startup-updater",
            ).start()

    def _warm_transition_cache(self) -> None:
        if not self._closing and self.isVisible():
            warm_stack_cache(self.stack)

    def _run_startup_update_check(self) -> None:
        st = check_and_maybe_update(auto_install=True, force=False)
        self._bridge.update_ready.emit(st)

    def _apply_update_status(self, st: UpdateStatus) -> None:
        self._last_update_status = st
        self.status_pill.setStatus(st.state, st.summary)
        if st.details:
            self.status_pill.setToolTip(f"{st.summary}\n{st.details}\n\nClick for Diagnostics & Known Fixes")
        if hasattr(self, "offline_tab"):
            self.offline_tab._refresh_ytdlp_badge()

    def _on_crepe_preloaded(self, ok: bool, label: str) -> None:
        self.engine._use_crepe = ok
        self.engine_badge.setText(label)

    def open_diagnostics(self, *, issue_key: str | None = None) -> None:
        dlg = DiagnosticsDialog(self, initial_status=self._last_update_status)
        if issue_key:
            dlg.focus_issue(issue_key)
        dlg.exec()

    # ── Navigation & Shortcuts ───────────────────────────────────────────

    def _on_page_changed(self, idx: int) -> None:
        animate_stack_transition(self.stack, idx)
        self._persist_prefs()

    def eventFilter(self, obj, event):  # noqa: N802
        if (
            event.type() == QEvent.Type.KeyPress
            and hasattr(event, "key")
            and event.key() == Qt.Key.Key_Space
            and not event.isAutoRepeat()
            and self.isActiveWindow()
        ):
            focus = QApplication.focusWidget()
            if isinstance(focus, (QLineEdit, QAbstractSpinBox, QComboBox)):
                return super().eventFilter(obj, event)
            idx = self.stack.currentIndex()
            if idx == 1 and hasattr(self, "offline_tab"):
                self.offline_tab._space_play_pause()
                return True
            if idx == 0:
                self._toggle_playback()
                return True
        return super().eventFilter(obj, event)

    # ── Devices & Bluetooth HFP Guard ────────────────────────────────────

    def _populate_devices(self) -> None:
        try:
            if self.player.playing:
                self.player.stop()
                self.play_btn.setText("Play")
        except Exception:
            pass
        try:
            if hasattr(self, "offline_tab"):
                self.offline_tab._stop_play()
        except Exception:
            pass

        try:
            refresh_host_devices()
        except Exception:
            pass

        current_in = self.device_combo.currentData()
        current_in_name = self.device_combo.currentText()
        self.device_combo.blockSignals(True)
        self.device_combo.clear()
        try:
            devices = list_input_devices(
                include_system_audio=True,
                system_audio_available=system_audio_available(),
                refresh=False,
            )
        except Exception:
            devices = self.engine.list_input_devices(refresh=False)

        for dev_id, name in devices:
            self.device_combo.addItem(name, dev_id)

        prefer = pick_best_input_device(devices)
        want_in = current_in
        want_in_name = current_in_name
        if want_in is None and self._prefs:
            want_in = self._prefs.get("device_id")
            want_in_name = self._prefs.get("device_name") or want_in_name
        # Never restore Bluetooth automatically if a non-BT fallback exists unless user picks it live
        if want_in is None and not want_in_name:
            target = prefer
        else:
            target = resolve_device_in_list(devices, want_in, want_in_name or "")
            if not want_in_name and want_in is None:
                target = prefer

        matched = False
        for i in range(self.device_combo.count()):
            if self.device_combo.itemData(i) == target:
                self.device_combo.setCurrentIndex(i)
                matched = True
                break
        if not matched and prefer is not None:
            for i in range(self.device_combo.count()):
                if self.device_combo.itemData(i) == prefer:
                    self.device_combo.setCurrentIndex(i)
                    break
        self.device_combo.blockSignals(False)

        # Outputs
        current_out = self.output_combo.currentData()
        current_out_name = self.output_combo.currentText()
        self.output_combo.blockSignals(True)
        self.output_combo.clear()
        try:
            outs = list_output_devices(refresh=False)
        except Exception:
            outs = [(None, "System default output")]
        for dev_id, name in outs:
            self.output_combo.addItem(name, dev_id)

        want_out = current_out
        want_out_name = current_out_name
        if want_out is None and self._prefs:
            want_out = self._prefs.get("output_device_id")
            want_out_name = self._prefs.get("output_device_name") or want_out_name
        target_out = resolve_device_in_list(outs, want_out, want_out_name or "")
        matched_out = False
        for i in range(self.output_combo.count()):
            if self.output_combo.itemData(i) == target_out:
                self.output_combo.setCurrentIndex(i)
                matched_out = True
                break
        if not matched_out and self.output_combo.count() > 0:
            self.output_combo.setCurrentIndex(0)
        self.output_combo.blockSignals(False)

        if hasattr(self, "offline_tab"):
            try:
                self.offline_tab._populate_io_devices(refresh=False, outs_list=outs)
            except Exception:
                pass

        self._update_bluetooth_warning()

    def _on_input_combo_changed(self, *_args) -> None:
        self._update_bluetooth_warning()
        self._persist_prefs()

    def _update_bluetooth_warning(self) -> None:
        dev_id = self.device_combo.currentData()
        name = self.device_combo.currentText()
        if dev_id != SYSTEM_AUDIO_ID and is_bluetooth_device(name):
            # Offer one-click switch to the highest priority safe input
            items = [
                (self.device_combo.itemData(i), self.device_combo.itemText(i))
                for i in range(self.device_combo.count())
            ]
            best = pick_best_input_device(items)
            safe_label = "MacBook Microphone"
            for d_id, d_name in items:
                if d_id == best:
                    safe_label = "System Audio" if d_id == SYSTEM_AUDIO_ID else d_name.split("  [")[0]
                    break
            self.bt_banner.show_warning(
                f"Using Bluetooth input ({name.split('  [')[0]}) switches macOS into low-quality Hands-Free (HFP) mode.",
                action_text=f"Switch to {safe_label}",
            )
        else:
            self.bt_banner.hide()

    def _switch_to_safe_input(self) -> None:
        items = [
            (self.device_combo.itemData(i), self.device_combo.itemText(i))
            for i in range(self.device_combo.count())
        ]
        best = pick_best_input_device(items)
        was_running = self.engine.running
        if was_running:
            self._stop_monitoring()
        for i in range(self.device_combo.count()):
            if self.device_combo.itemData(i) == best:
                self.device_combo.setCurrentIndex(i)
                break
        self._update_bluetooth_warning()
        self._persist_prefs()
        if was_running:
            self._toggle()

    # ── Prefs Persistence & UI State ─────────────────────────────────────

    def _apply_prefs_to_ui(self) -> None:
        sens = int(self._prefs.get("sensitivity", 20))
        bass = int(self._prefs.get("bass_reject", 90))
        self.sens_slider.blockSignals(True)
        self.sens_slider.setValue(sens)
        self.sens_slider.blockSignals(False)
        self._on_sens(sens)

        self.hp_slider.blockSignals(True)
        self.hp_slider.setValue(bass)
        self.hp_slider.blockSignals(False)
        self._on_hp(bass)

        lock = bool(self._prefs.get("lock_zoom", False))
        self.lock_btn.blockSignals(True)
        self.lock_btn.setChecked(lock)
        self.lock_btn.blockSignals(False)
        self._on_lock_zoom(lock)

        vol = max(0, min(100, int(self._prefs.get("output_volume", 80))))
        self.volume_slider.blockSignals(True)
        self.volume_slider.setValue(vol)
        self.volume_slider.blockSignals(False)
        self._on_output_volume(vol)

        spec = bool(self._prefs.get("spectrum_visible", True))
        self.spec_btn.blockSignals(True)
        self.spec_btn.setChecked(not spec)
        self.spec_btn.blockSignals(False)
        self._on_toggle_spectrum(not spec)

        acapella = bool(self._prefs.get("acapella_mode", True))
        self.mix_btn.blockSignals(True)
        self.mix_btn.setChecked(not acapella)
        self.mix_btn.blockSignals(False)
        self._on_toggle_full_mix(not acapella)

    def _persist_prefs(self) -> None:
        if not self._prefs_ready:
            return
        self._prefs.update(
            {
                "device_id": self.device_combo.currentData(),
                "device_name": self.device_combo.currentText(),
                "output_device_id": self.output_combo.currentData(),
                "output_device_name": self.output_combo.currentText(),
                "output_volume": int(self.volume_slider.value()),
                "sensitivity": int(self.sens_slider.value()),
                "bass_reject": int(self.hp_slider.value()),
                "lock_zoom": bool(self.lock_btn.isChecked()),
                "spectrum_visible": bool(self._spectrum_visible),
                "acapella_mode": not bool(self.mix_btn.isChecked()),
                "last_page": int(self.stack.currentIndex()),
                "dark_mode": True,
                "window_w": int(self.width()),
                "window_h": int(self.height()),
            }
        )
        save_prefs(self._prefs)
        if hasattr(self, "offline_tab"):
            try:
                self.offline_tab.apply_device_prefs(self._prefs, persist=False)
            except Exception:
                pass

    def _set_dark_mode(self, dark: bool = True) -> None:  # noqa: ARG002
        self._dark_mode = True
        self._prefs["dark_mode"] = True
        app = QApplication.instance()
        if app is not None:
            apply_theme(app, dark=True)
        apply_macos_glass(self, dark=True)
        self._apply_live_theme()
        self._persist_prefs()

    def _apply_live_theme(self) -> None:
        th = get_theme()
        if hasattr(self, "badge_icon"):
            self.badge_icon.setStyleSheet(
                """
                background: qlineargradient(x1:0, y1:0, x2:1, y2:1,
                    stop:0 rgba(255, 255, 255, 42),
                    stop:1 rgba(255, 134, 188, 38));
                color: #FF8EC0;
                border: 1px solid rgba(255, 255, 255, 92);
                border-radius: 10px;
                font-size: 16px;
                font-weight: 800;
                """
            )
        if hasattr(self, "seg_tabs"):
            self.seg_tabs.refresh_theme()
        if hasattr(self, "status_pill"):
            self.status_pill.refresh_theme()
        if hasattr(self, "bt_banner"):
            self.bt_banner.refresh_theme()

        try:
            pg.setConfigOptions(antialias=True, background=None, foreground=th.text_secondary)
        except Exception:
            pass
        if hasattr(self, "plot_notes"):
            style_pitch_plot(self.plot_notes, self._notes_vb, self.hz_axis)
            self._draw_all_note_guides()
            self.curve_notes.setPen(
                pg.mkPen(color=th.accent_pink, width=2.6, style=Qt.PenStyle.SolidLine)
            )
            self.pitch_hline.setPen(pg.mkPen(color=th.accent_soft, width=1.8))
            self.pitch_tag.setColor(th.text_primary)
            self.pitch_tag.fill = pg.mkBrush(*th.tag_fill_rgba)
            self.pitch_tag.border = pg.mkPen(color=th.accent_soft, width=1)
            self.pitch_tag.update()
            self.playhead_line.setPen(pg.mkPen(color=th.playhead_gold, width=2.0))
            if getattr(self.playhead_line, "label", None) is not None:
                try:
                    self.playhead_line.label.setColor("#FFFFFF")
                    self.playhead_line.label.fill = pg.mkBrush(th.playhead_gold)
                except Exception:
                    pass
        if hasattr(self, "plot_spec"):
            style_pitch_plot(self.plot_spec, self.plot_spec.getPlotItem().getViewBox())
            self.curve_spec.setPen(pg.mkPen(color=th.accent_pink, width=1.6))
            self.curve_spec.setBrush(pg.mkBrush(*th.spec_brush_rgba))
            self.peak_line.setPen(pg.mkPen(color=th.accent_dim, width=1.8))

        if self._last_note_text in ("", "—"):
            self.note_label.setStyleSheet(
                f"color: {th.accent_pink}; font-size: 46px; font-weight: 800;"
            )
            self._last_note_color = th.accent_pink
        if hasattr(self, "tuning_meter"):
            self.tuning_meter.update()
        if hasattr(self, "level_meter"):
            self.level_meter.update()

        if hasattr(self, "offline_tab") and hasattr(self.offline_tab, "apply_theme_colors"):
            self.offline_tab.apply_theme_colors()

        cw = self.centralWidget()
        if cw is not None:
            for card in cw.findChildren(GlassCard):
                card.update()
            cw.update()

    def _on_output_volume(self, value: int) -> None:
        gain = max(0.0, min(1.0, float(value) / 100.0))
        self._output_volume = gain
        self.volume_value.setText(f"{int(value)}%")
        try:
            self.player.set_volume(gain)
        except Exception:
            pass
        if hasattr(self, "offline_tab"):
            try:
                self.offline_tab.set_output_volume(gain)
            except Exception:
                pass
        self._persist_prefs()

    def _on_sens(self, value: int) -> None:
        sens = value / 1000.0
        self.engine.sensitivity = sens
        self.sens_value.setText(f"{sens:.3f}")
        self._persist_prefs()

    def _on_hp(self, value: int) -> None:
        self.engine.highpass_hz = float(value)
        self.engine.fmin = max(PITCH_FMIN, float(value) * 0.85)
        self.engine.fmax = PITCH_FMAX
        self.hp_value.setText(f"{value} Hz")
        self._persist_prefs()

    def _on_lock_zoom(self, checked: bool) -> None:
        self._zoom_locked = bool(checked)
        self.lock_btn.setText("Unlock Zoom" if checked else "Lock Zoom")
        if checked:
            self._user_manual_y_zoom = True
        self._persist_prefs()

    def _on_toggle_spectrum(self, checked: bool) -> None:
        self._spectrum_visible = not checked
        animate_widget_height(
            self.spec_card,
            self._spectrum_visible,
            target_height=max(160, int(self.height() * 0.24)),
        )
        self.spec_btn.setText("Spectrum: OFF" if checked else "Spectrum: ON")
        self._persist_prefs()

    def _on_toggle_full_mix(self, checked: bool) -> None:
        full_mix = bool(checked)
        self.mix_btn.setText("Full Mix: ON" if full_mix else "Full Mix: OFF")
        self.engine.set_acapella_mode(not full_mix)
        if full_mix and not demucs_available() and self._prefs_ready:
            QMessageBox.warning(
                self,
                "Demucs Not Found",
                "Full Mix works best with the Demucs package installed. Using lightweight spectral center focus instead.",
            )
        self._persist_prefs()

    # ── Chart Guides, Scrubbing & History Slicing ────────────────────────

    def _draw_all_note_guides(self) -> None:
        th = get_theme()
        for line in self._note_lines:
            self.plot_notes.removeItem(line)
        self._note_lines.clear()
        for midi in all_midi_notes():
            if not is_c_note(midi):
                continue
            line = pg.InfiniteLine(
                pos=midi, angle=0, pen=pg.mkPen(color=QColor(*th.plot_guide_rgba), width=1.1)
            )
            line.setZValue(-10)
            self.plot_notes.addItem(line)
            self._note_lines.append(line)

    def _detect_refresh_hz(self) -> float:
        hz = UI_HZ
        try:
            screen = self.screen() or QApplication.primaryScreen()
            if screen is not None:
                r = float(screen.refreshRate())
                if r >= 30.0:
                    hz = r
        except Exception:
            pass
        return float(min(120.0, max(60.0, hz)))

    def _set_ui_timer_active(self, active: bool) -> None:
        if active:
            self._ui_hz = self._detect_refresh_hz()
            ms = max(8, int(round(1000.0 / self._ui_hz)))
            self.timer.setTimerType(Qt.TimerType.PreciseTimer)
        else:
            self._ui_hz = self._idle_ui_hz
            ms = max(200, int(round(1000.0 / self._idle_ui_hz)))
            self.timer.setTimerType(Qt.TimerType.CoarseTimer)
        self.timer.start(ms)

    def _append_history(self, t: float, midi: float) -> None:
        if self._hist_len >= self._hist_cap:
            keep = int(self._hist_cap * 0.75)
            start = self._hist_len - keep
            self._hist_t[:keep] = self._hist_t[start : self._hist_len]
            self._hist_midi[:keep] = self._hist_midi[start : self._hist_len]
            self._hist_len = keep
        self._hist_t[self._hist_len] = t
        self._hist_midi[self._hist_len] = midi
        self._hist_len += 1

    def _clear_history(self) -> None:
        self._hist_len = 0

    def _on_user_pan(self) -> None:
        if self._setting_x_range:
            return
        vb = self.plot_notes.getPlotItem().getViewBox()
        x0, x1 = vb.viewRange()[0]
        self._view_span_x = max(2.0, float(x1 - x0))
        self._user_manual_y_zoom = True
        t_now = self._session_time()
        self._follow_live = float(x1) >= t_now - 0.35
        self._update_pitch_curve(float(x0), float(x1))
        if not self._follow_live:
            mid = (float(x0) + float(x1)) / 2.0
            self._set_playhead(mid, seek_player=True)

    def _set_x_range(self, x0: float, x1: float) -> None:
        self._setting_x_range = True
        try:
            self.plot_notes.setXRange(x0, x1, padding=0)
        finally:
            self._setting_x_range = False

    def _set_y_range(self, y0: float, y1: float) -> None:
        self._setting_x_range = True
        try:
            self.plot_notes.setYRange(y0, y1, padding=0)
        finally:
            self._setting_x_range = False

    def _fit_y_to_visible(self, x0: float, x1: float, *, comfortable: bool = False) -> None:
        if self._hist_len == 0:
            if comfortable:
                self._set_y_range(DEFAULT_MIDI_CENTER - 12.0, DEFAULT_MIDI_CENTER + 12.0)
            return
        ts = self._hist_t[: self._hist_len]
        ms = self._hist_midi[: self._hist_len]
        i0 = int(np.searchsorted(ts, x0, side="left"))
        i1 = int(np.searchsorted(ts, x1, side="right"))
        if i1 <= i0:
            if comfortable:
                self._set_y_range(DEFAULT_MIDI_CENTER - 12.0, DEFAULT_MIDI_CENTER + 12.0)
            return
        seg = ms[i0:i1]
        vals = seg[np.isfinite(seg)]
        if len(vals) == 0:
            if comfortable:
                self._set_y_range(DEFAULT_MIDI_CENTER - 12.0, DEFAULT_MIDI_CENTER + 12.0)
            return
        pad = 4.0 if comfortable else 2.5
        ymin = float(np.min(vals)) - pad
        ymax = float(np.max(vals)) + pad
        min_span = 24.0 if comfortable else 12.0
        if ymax - ymin < min_span:
            mid = 0.5 * (ymin + ymax)
            ymin, ymax = mid - min_span * 0.5, mid + min_span * 0.5
        if comfortable:
            ymin -= 1.5
            ymax += 1.5
        ymin = max(MIDI_MIN - 0.5, ymin)
        ymax = min(MIDI_MAX + 0.5, ymax)
        if ymax <= ymin:
            ymax = ymin + min_span
        self._set_y_range(ymin, ymax)

    def _session_time(self) -> float:
        t = self.engine.session_time()
        if t <= 0.0 and self._hist_len > 0:
            return float(self._hist_t[self._hist_len - 1])
        return float(t)

    def _advance_smooth_time(self, session_t: float) -> float:
        now = time.perf_counter()
        dt = now - self._last_ui_wall
        self._last_ui_wall = now
        if dt < 0.0 or dt > 0.05:
            dt = 1.0 / max(30.0, self._ui_hz)
        if self._smooth_right is None:
            self._smooth_right = float(session_t)
            return self._smooth_right
        target = float(session_t)
        if target > self._smooth_right:
            self._smooth_right = target
        else:
            self._smooth_right = min(target + 0.04, self._smooth_right + dt)
        return self._smooth_right

    def _jump_to_live(self) -> None:
        self._follow_live = True
        if not self._zoom_locked:
            self._user_manual_y_zoom = False
        t_now = max(0.0, self._session_time())
        self._smooth_right = float(t_now)
        self._last_ui_wall = time.perf_counter()

        span = HISTORY_VIEW_SECONDS
        self._view_span_x = span
        x1 = max(span, t_now + 0.05)
        x0 = max(0.0, x1 - span)
        self._set_playhead(t_now, seek_player=True)
        self._update_pitch_curve(x0, x1)
        animate_viewbox_range(
            self._notes_vb,
            (x0, x1),
            duration_ms=180,
            set_x=self._set_x_range,
        )
        if not self._zoom_locked:
            self._fit_y_to_visible(x0, x1, comfortable=True)

    def _set_playhead(self, t: float, seek_player: bool = False) -> None:
        t = max(0.0, float(t))
        self._playhead_t = t
        self.playhead_line.blockSignals(True)
        self.playhead_line.setValue(t)
        self.playhead_line.blockSignals(False)
        self.playhead_label.setText(f"{t:.1f}s")
        if seek_player:
            a0, a1 = self.engine.audio_time_range()
            t_seek = min(max(t, a0), max(a0, a1 - 0.02)) if a1 > a0 else t
            self.player.seek(t_seek)

    def _update_pitch_curve(self, t_left: float, t_right: float) -> None:
        if self._hist_len < 2:
            return
        ts = self._hist_t[: self._hist_len]
        ms = self._hist_midi[: self._hist_len]
        pad = 0.75
        i0 = int(np.searchsorted(ts, t_left - pad, side="left"))
        i1 = int(np.searchsorted(ts, t_right + pad, side="right"))
        ts_v = ts[i0:i1]
        ms_v = ms[i0:i1]
        if len(ts_v) > PLOT_MAX_POINTS:
            step = int(np.ceil(len(ts_v) / PLOT_MAX_POINTS))
            ts_v, ms_v = ts_v[::step], ms_v[::step]
        if len(ts_v) > 1:
            self.curve_notes.setData(ts_v, ms_v, connect="finite")

    def _place_pitch_tag(self, midi: float, text: str) -> None:
        vb = self.plot_notes.getPlotItem().getViewBox()
        (x0, x1), (y0, y1) = vb.viewRange()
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
        if not self.pitch_tag.isVisible():
            self.pitch_tag.show()

    def _on_playhead_moved(self) -> None:
        t = max(0.0, float(self.playhead_line.value()))
        self._playhead_t = t
        self.playhead_label.setText(f"{t:.1f}s")
        self._follow_live = False
        self.player.seek(t)

    def _on_plot_clicked(self, event) -> None:
        if event.button() != Qt.MouseButton.LeftButton:
            return
        pos = event.scenePos()
        vb = self.plot_notes.getPlotItem().getViewBox()
        if not vb.sceneBoundingRect().contains(pos):
            return
        mouse = vb.mapSceneToView(pos)
        self._set_playhead(float(mouse.x()), seek_player=True)
        self._follow_live = False

    def _toggle_playback(self) -> None:
        if self.player.playing:
            self.player.stop()
            self.play_btn.setText("Play")
            if not self.engine.running:
                self._set_ui_timer_active(False)
            return
        try:
            a0, a1 = self.engine.audio_time_range()
            if a1 <= a0 + 0.01:
                QMessageBox.information(
                    self,
                    "Playback",
                    "No recorded audio yet.\n\nPress Start and track for a moment, then scrub the gold playhead and press Play.",
                )
                return
            t = float(self._playhead_t)
            if t >= a1 - 0.01:
                t = max(a0, a1 - 0.25)
            elif t < a0:
                t = a0
            self._set_playhead(t, seek_player=True)
            out_dev = self.output_combo.currentData()
            self.player.start(t, output_device=out_dev)
            self.play_btn.setText("Pause")
            self._follow_live = False
            self._set_ui_timer_active(True)
        except Exception as e:
            self._show_error_dialog("Playback Error", e)
            self.play_btn.setText("Play")

    def _show_error_dialog(self, title: str, exc: Exception) -> None:
        advice = classify_error(exc)
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle(title or advice.title)
        box.setText(advice.summary)
        if advice.steps:
            box.setInformativeText("Recommended fixes:\n• " + "\n• ".join(advice.steps))
        guide_btn = None
        if advice.issue_key:
            guide_btn = box.addButton(
                "Open Troubleshooting Guide", QMessageBox.ButtonRole.ActionRole
            )
        box.addButton(QMessageBox.StandardButton.Ok)
        box.exec()
        if guide_btn is not None and box.clickedButton() == guide_btn:
            self.open_diagnostics(issue_key=advice.issue_key)

    def _set_start_btn_running(self, running: bool) -> None:
        self.start_btn.setText("Stop" if running else "Start")
        self.start_btn.setProperty("running", "true" if running else "false")
        self.start_btn.style().unpolish(self.start_btn)
        self.start_btn.style().polish(self.start_btn)

    def _stop_monitoring(self) -> None:
        self.player.stop()
        self.play_btn.setText("Play")
        self.engine.stop(release_models=True)
        self._follow_live = False
        self._smooth_right = None
        self.pitch_hline.hide()
        self.pitch_tag.hide()
        self._pitch_tag_text = ""
        self.tuning_meter.set_cents(None)
        self.level_meter.reset()
        self.level_db_label.setText("silent")
        th = get_theme()
        self.note_label.setText("—")
        self.note_label.setStyleSheet(f"color: {th.accent_pink}; font-size: 46px; font-weight: 800;")
        self._last_note_color = th.accent_pink
        self._last_note_text = "—"
        self.cents_label.setText("Stopped — scrub gold playhead & press Play")
        self._last_cents_text = ""
        self.hz_label.setText("— Hz")
        self._last_hz_text = "— Hz"
        self.ideal_label.setText("ideal: —")
        self.peak_line.hide()
        self.note_card.set_active_glow(False)
        self._set_start_btn_running(False)
        self._set_ui_timer_active(False)
        self._persist_prefs()

    def _toggle(self) -> None:
        if self.engine.running or self.start_btn.property("running") == "true":
            self._stop_monitoring()
            return

        device = self.device_combo.currentData()
        name = self.device_combo.currentText()
        self.cents_label.setText("Starting audio capture…")
        QApplication.processEvents()

        try:
            self.engine.start(device=device, device_name=name)
            self.hp_slider.blockSignals(True)
            self.hp_slider.setValue(int(self.engine.highpass_hz))
            self.hp_slider.blockSignals(False)
            self.hp_value.setText(f"{int(self.engine.highpass_hz)} Hz")
        except Exception as e:
            self._stop_monitoring()
            self._show_error_dialog("Audio Input Error", e)
            return

        self._clear_history()
        self.curve_notes.setData([], [])
        self._follow_live = True
        self._smooth_right = 0.0
        self._last_ui_wall = time.perf_counter()
        self._last_hist_session_t = -1.0
        if not self._zoom_locked:
            self._user_manual_y_zoom = False
        self._set_playhead(0.0, seek_player=True)
        self.note_card.set_active_glow(True)
        self._set_start_btn_running(True)
        self._set_ui_timer_active(True)

        summary = self.engine.backend_summary()
        self.engine_badge.setText(summary)
        self.cents_label.setText(f"Listening ({summary})…")
        self._persist_prefs()

    # ── High-Frequency UI Poll Loop ──────────────────────────────────────

    def _tick(self) -> None:
        if self._closing:
            return
        self._frame += 1

        if self.player.playing:
            if self.play_btn.text() != "Pause":
                self.play_btn.setText("Pause")
            if self._frame % 2 == 0:
                self._set_playhead(self.player.position_time(), seek_player=False)
        elif self.play_btn.text() == "Pause":
            self.play_btn.setText("Play")
            if not self.engine.running:
                self._set_ui_timer_active(False)

        state = self.engine.get_state()
        running = bool(state["running"])

        if not running:
            if self.start_btn.property("running") == "true":
                self._stop_monitoring()
            if self._hist_len > 1 and self._frame % 2 == 0:
                vb = self.plot_notes.getPlotItem().getViewBox()
                t_left, t_right = vb.viewRange()[0]
                self._update_pitch_curve(float(t_left), float(t_right))
            return

        freq = state["frequency"]
        note = state["note"]
        level = float(state["level"])
        t = float(state.get("session_time") or self.engine.session_time())
        display_midi = None
        display_hz = None

        if t - self._last_hist_session_t >= 0.024 or self._last_hist_session_t < 0:
            self._last_hist_session_t = t
            if freq is not None:
                display_midi = frequency_to_midi(freq)
                display_hz = float(freq)
                self._append_history(t, display_midi)
            else:
                self._append_history(t, float("nan"))
        elif freq is not None:
            display_midi = frequency_to_midi(freq)
            display_hz = float(freq)

        th = get_theme()
        if display_midi is not None and np.isfinite(display_midi) and note["note"] != "—":
            if note["note"] != self._last_note_text:
                self.note_label.setText(note["note"])
                self._last_note_text = note["note"]
            cents = float(note["cents"])
            self.tuning_meter.set_cents(cents)
            sign = "+" if cents >= 0 else ""
            cents_txt = f"tuning: {sign}{cents:.0f} cents"
            if cents_txt != self._last_cents_text:
                self.cents_label.setText(cents_txt)
                self._last_cents_text = cents_txt

            if abs(cents) < 10.0:
                color = th.in_tune
            elif abs(cents) < 25.0:
                color = th.warn_amber
            else:
                color = th.err_rose
            if color != self._last_note_color:
                self.note_label.setStyleSheet(
                    f"color: {color}; font-size: 46px; font-weight: 800;"
                )
                self._last_note_color = color

            hz_txt = f"{display_hz:.1f} Hz"
            if hz_txt != self._last_hz_text:
                self.hz_label.setText(hz_txt)
                self._last_hz_text = hz_txt
            if note["ideal_hz"] and self._frame % 6 == 0:
                self.ideal_label.setText(
                    f"ideal {note['note']}: {note['ideal_hz']:.1f} Hz"
                )
            self.pitch_hline.setValue(float(display_midi))
            if not self.pitch_hline.isVisible():
                self.pitch_hline.show()
            self._place_pitch_tag(
                float(display_midi), f"{note['note']}  ({display_hz:.1f} Hz)"
            )
        else:
            self.tuning_meter.set_cents(None)
            if self._last_note_text != "—":
                self.note_label.setText("—")
                self._last_note_text = "—"
            if self._last_note_color != th.accent_pink:
                self.note_label.setStyleSheet(
                    f"color: {th.accent_pink}; font-size: 46px; font-weight: 800;"
                )
                self._last_note_color = th.accent_pink
            listen = f"Listening ({state.get('backend', 'CREPE')})…"
            if self._last_cents_text != listen:
                self.cents_label.setText(listen)
                self._last_cents_text = listen
            if self._last_hz_text != "— Hz":
                self.hz_label.setText("— Hz")
                self._last_hz_text = "— Hz"
            if self.pitch_hline.isVisible():
                self.pitch_hline.hide()
            if self.pitch_tag.isVisible():
                self.pitch_tag.hide()
                self._pitch_tag_text = ""

        # Smooth level meter @ ~20 Hz
        if self._frame % max(1, int(self._ui_hz / 20)) == 0:
            self.level_meter.set_level(level)
            if level > 1e-5:
                db = 20.0 * np.log10(level)
                self.level_db_label.setText(f"{db:.0f} dB")
            else:
                self.level_db_label.setText("silent")

        if self._hist_len > 1:
            if self._follow_live:
                span = self._view_span_x or HISTORY_VIEW_SECONDS
                if span > HISTORY_VIEW_SECONDS * 2.5 or span < 2.0:
                    span = HISTORY_VIEW_SECONDS
                    self._view_span_x = span
                t_right = max(span, self._advance_smooth_time(t) + 0.05)
                t_left = max(0.0, t_right - span)
                range_anim = getattr(self._notes_vb, "_range_anim", None)
                if not (range_anim is not None and range_anim.state() == range_anim.State.Running):
                    self._set_x_range(t_left, t_right)
                if not self.player.playing:
                    self._set_playhead(t, seek_player=False)
                if not self._zoom_locked and not self._user_manual_y_zoom:
                    every = max(8, int(self._ui_hz / 4))
                    if self._frame % every == 0:
                        self._fit_y_to_visible(t_left, t_right, comfortable=False)
            else:
                vb = self.plot_notes.getPlotItem().getViewBox()
                t_left, t_right = vb.viewRange()[0]

            curve_every = max(1, int(round(self._ui_hz / 45.0)))
            if self._frame % curve_every == 0:
                self._update_pitch_curve(float(t_left), float(t_right))

        if self._spectrum_visible:
            every = max(4, int(self._ui_hz / 10))
            if self._frame % every == 0:
                freqs = state["freqs"]
                mags = state["mags_db"]
                if freqs is not None and mags is not None and len(freqs) and len(mags):
                    mask = freqs <= 2500
                    ff, mm = freqs[mask], mags[mask]
                    if len(ff) > 300:
                        s = int(np.ceil(len(ff) / 300))
                        ff, mm = ff[::s], mm[::s]
                    self.curve_spec.setData(ff, mm)
                    if display_hz is not None:
                        self.peak_line.setValue(display_hz)
                        self.peak_line.show()
                    else:
                        self.peak_line.hide()

    def closeEvent(self, event) -> None:  # noqa: N802
        self._closing = True
        self.timer.stop()
        self.player.stop()
        self.engine.stop(release_models=True)
        if hasattr(self, "offline_tab"):
            try:
                self.offline_tab.shutdown()
            except Exception:
                pass
        app = QApplication.instance()
        if app is not None:
            try:
                app.removeEventFilter(self)
            except Exception:
                pass
        self._persist_prefs()
        super().closeEvent(event)
