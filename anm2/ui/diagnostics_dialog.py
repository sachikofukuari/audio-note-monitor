"""
Categorized System Health, Download Auth & Troubleshooting dialog (Apple Liquid Glass).
"""

from __future__ import annotations

import os
import subprocess
import sys
import threading
from pathlib import Path

from PyQt6.QtCore import QObject, Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from anm2.core.diagnostics import KNOWN_ISSUES_PLAYBOOK, collect_system_health
from anm2.core.paths import LOG_PATH
from anm2.core.prefs import load_prefs, save_prefs
from anm2.core.updater import UpdateStatus, check_and_maybe_update

from .animations import animate_stack_transition, install_button_animations
from .glass_widgets import GlassCard, SegmentedTabBar, install_glass_combos
from .macos_glass import apply_macos_glass, prepare_translucent_window
from .theme import get_theme


class _UpdaterBridge(QObject):
    done = pyqtSignal(object)


class DiagnosticsDialog(QDialog):
    """Modal Liquid Glass dialog categorized into Updates & Health, Download Auth, and Troubleshooting."""

    _COOKIE_BROWSERS = (
        ("None", ""),
        ("Google Chrome", "chrome"),
        ("Safari", "safari"),
        ("Firefox", "firefox"),
        ("Arc", "arc"),
        ("Brave", "brave"),
        ("Microsoft Edge", "edge"),
    )

    def __init__(self, parent=None, *, initial_status: UpdateStatus | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("System, Download Auth & Troubleshooting")
        self.resize(820, 620)
        self.setMinimumSize(700, 520)
        prepare_translucent_window(self)

        self._bridge = _UpdaterBridge(self)
        self._bridge.done.connect(self._on_update_finished)
        self._issue_cards: dict[str, GlassCard] = {}

        self._build_ui(initial_status)
        self.refresh_health(probe_heavy=False)

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        apply_macos_glass(self, dark=True)

    def _badge_style(self, status: str) -> tuple[str, str, str]:
        th = get_theme()
        return {
            "ok": (th.in_tune, "rgba(16, 185, 129, 34)", "rgba(52, 211, 153, 108)"),
            "warn": (th.warn_amber, "rgba(245, 158, 11, 34)", "rgba(251, 191, 36, 108)"),
            "error": (th.err_rose, "rgba(244, 63, 94, 38)", "rgba(251, 113, 133, 115)"),
            "info": (th.text_secondary, "rgba(255, 255, 255, 18)", "rgba(255, 255, 255, 48)"),
        }.get(status, (th.text_secondary, "rgba(255, 255, 255, 18)", "rgba(255, 255, 255, 48)"))

    def _build_ui(self, initial_status: UpdateStatus | None) -> None:
        th = get_theme()
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        shell = QWidget(self)
        shell.setObjectName("DialogShell")
        shell.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        outer.addWidget(shell)

        root = QVBoxLayout(shell)
        root.setContentsMargins(18, 16, 18, 16)
        root.setSpacing(12)

        hdr = QHBoxLayout()
        title_box = QVBoxLayout()
        title_box.setSpacing(2)
        title = QLabel("System & Settings")
        title.setObjectName("AppTitle")
        sub_os = "Windows" if sys.platform == "win32" else "macOS"
        sub = QLabel(f"Updates, YouTube credentials & {sub_os} diagnostics")
        sub.setObjectName("MutedLabel")
        title_box.addWidget(title)
        title_box.addWidget(sub)
        hdr.addLayout(title_box, 1)

        self.seg = SegmentedTabBar(["Updates & Health", "Download Auth", "Troubleshooting"])
        self.seg.currentChanged.connect(self._on_tab_changed)
        hdr.addWidget(self.seg)
        root.addLayout(hdr)

        self.stack = QStackedWidget()
        root.addWidget(self.stack, 1)

        # ── Page 0: Updates & Health ─────────────────────────────────────
        p0 = QWidget()
        p0_lay = QVBoxLayout(p0)
        p0_lay.setContentsMargins(0, 0, 0, 0)
        p0_lay.setSpacing(10)

        upd_card = GlassCard(radius=16)
        uc = QVBoxLayout(upd_card)
        uc.setContentsMargins(14, 12, 14, 12)
        uc.setSpacing(8)

        uc_top = QHBoxLayout()
        uc_top.setSpacing(10)
        self.auto_update_chk = QCheckBox(
            "Automatically keep yt-dlp && yt-dlp-ejs up to date on launch"
        )
        prefs = load_prefs()
        self.auto_update_chk.setChecked(bool(prefs.get("auto_update_enabled", True)))
        self.auto_update_chk.toggled.connect(self._on_auto_update_toggled)
        uc_top.addWidget(self.auto_update_chk, 1)

        self.update_now_btn = QPushButton("Check && Update Now")
        self.update_now_btn.setObjectName("PrimaryCTA")
        self.update_now_btn.clicked.connect(self._run_manual_update)
        uc_top.addWidget(self.update_now_btn)
        uc.addLayout(uc_top)

        self.update_status_lbl = QLabel(
            initial_status.summary if initial_status else "Ready — automatic update checks enabled."
        )
        self.update_status_lbl.setWordWrap(True)
        self.update_status_lbl.setStyleSheet(f"font-size: 12.5px; color: {th.text_secondary};")
        uc.addWidget(self.update_status_lbl)

        uc_btns = QHBoxLayout()
        self.refresh_btn = QPushButton("Re-Scan Environment")
        self.refresh_btn.clicked.connect(lambda: self.refresh_health(probe_heavy=True))
        uc_btns.addWidget(self.refresh_btn)

        reveal_lbl = "Reveal Logs in Explorer" if sys.platform == "win32" else "Reveal Logs in Finder"
        self.logs_btn = QPushButton(reveal_lbl)
        self.logs_btn.clicked.connect(self._reveal_logs)
        uc_btns.addWidget(self.logs_btn)
        uc_btns.addStretch()
        uc.addLayout(uc_btns)
        p0_lay.addWidget(upd_card)

        self._health_scroll = QScrollArea()
        self._health_scroll.setWidgetResizable(True)
        self._health_scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        self._health_scroll.setStyleSheet("QScrollArea, QWidget#HealthInner { background: transparent; }")
        self._health_inner = QWidget()
        self._health_inner.setObjectName("HealthInner")
        self._health_lay = QVBoxLayout(self._health_inner)
        self._health_lay.setContentsMargins(0, 0, 4, 0)
        self._health_lay.setSpacing(6)
        self._health_scroll.setWidget(self._health_inner)
        p0_lay.addWidget(self._health_scroll, 1)

        self.stack.addWidget(p0)

        # ── Page 1: Download Auth (YouTube / yt-dlp) ─────────────────────
        p1 = QWidget()
        p1_lay = QVBoxLayout(p1)
        p1_lay.setContentsMargins(0, 0, 0, 0)
        p1_lay.setSpacing(10)

        auth_card = GlassCard(radius=16)
        ac = QVBoxLayout(auth_card)
        ac.setContentsMargins(16, 14, 16, 14)
        ac.setSpacing(10)

        auth_hdr = QLabel("YOUTUBE & MEDIA AUTHENTICATION (OPTIONAL)")
        auth_hdr.setObjectName("SectionLabel")
        ac.addWidget(auth_hdr)

        auth_desc = QLabel(
            "Public videos usually work out of the box. Configure cookies or a PO Token below "
            "only if YouTube requests bot verification, age-gating, or returns HTTP 403."
        )
        auth_desc.setWordWrap(True)
        auth_desc.setObjectName("MutedLabel")
        ac.addWidget(auth_desc)

        ck_row = QHBoxLayout()
        ck_row.setSpacing(8)
        ck_lbl = QLabel("Browser:")
        ck_lbl.setFixedWidth(78)
        ck_row.addWidget(ck_lbl)

        self.cookies_browser_combo = QComboBox()
        for label, val in self._COOKIE_BROWSERS:
            self.cookies_browser_combo.addItem(label, val)
        self.cookies_browser_combo.setMinimumWidth(160)
        self.cookies_browser_combo.setToolTip(
            "Read browser cookies automatically (quit browser first on macOS, or use a cookies.txt file below)."
        )
        self.cookies_browser_combo.currentIndexChanged.connect(self._on_yt_auth_changed)
        ck_row.addWidget(self.cookies_browser_combo)
        ck_row.addStretch(1)
        ac.addLayout(ck_row)

        file_row = QHBoxLayout()
        file_row.setSpacing(8)
        file_lbl = QLabel("Cookies File:")
        file_lbl.setFixedWidth(78)
        file_row.addWidget(file_lbl)

        self.cookies_file_edit = QLineEdit()
        self.cookies_file_edit.setPlaceholderText("Netscape cookies.txt path (optional)")
        self.cookies_file_edit.editingFinished.connect(self._on_yt_auth_changed)
        file_row.addWidget(self.cookies_file_edit, 1)

        self.cookies_browse_btn = QPushButton("Browse…")
        self.cookies_browse_btn.setToolTip("Select an exported Netscape cookies.txt file")
        self.cookies_browse_btn.clicked.connect(self._browse_cookies_file)
        file_row.addWidget(self.cookies_browse_btn)
        ac.addLayout(file_row)

        po_row = QHBoxLayout()
        po_row.setSpacing(8)
        po_lbl = QLabel("PO Token:")
        po_lbl.setFixedWidth(78)
        po_row.addWidget(po_lbl)

        self.ytdlp_token_edit = QLineEdit()
        self.ytdlp_token_edit.setPlaceholderText("YouTube Proof-of-Origin token (optional)")
        self.ytdlp_token_edit.setToolTip("Proof-of-Origin token passed to youtube:po_token")
        self.ytdlp_token_edit.editingFinished.connect(self._on_yt_auth_changed)
        po_row.addWidget(self.ytdlp_token_edit, 1)
        ac.addLayout(po_row)

        self._load_yt_auth_prefs()
        p1_lay.addWidget(auth_card)

        tip_card = GlassCard(radius=14, tint="recessed")
        tc = QVBoxLayout(tip_card)
        tc.setContentsMargins(14, 12, 14, 12)
        tc.setSpacing(4)
        tip_hdr = QLabel("MACOS KEYCHAIN TIP")
        tip_hdr.setObjectName("SectionLabel")
        tc.addWidget(tip_hdr)
        tip_body = QLabel(
            "Modern macOS locks live Chrome/Safari cookie databases while the browser is running. "
            "For hassle-free authentication without closing your browser, export cookies once with "
            "a 'Get cookies.txt LOCALLY' extension and select that file above."
        )
        tip_body.setWordWrap(True)
        tip_body.setObjectName("MutedLabel")
        tc.addWidget(tip_body)
        p1_lay.addWidget(tip_card)
        p1_lay.addStretch(1)

        self.stack.addWidget(p1)

        # ── Page 2: Troubleshooting Playbook ─────────────────────────────
        p2 = QWidget()
        p2_lay = QVBoxLayout(p2)
        p2_lay.setContentsMargins(0, 0, 0, 0)
        p2_lay.setSpacing(10)

        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText(
            "Search solutions (e.g. 403, SABR, cookies, Bluetooth, -9986, ProcessTap, Demucs)…"
        )
        self.search_edit.textChanged.connect(self._filter_issues)
        p2_lay.addWidget(self.search_edit)

        self._issues_scroll = QScrollArea()
        self._issues_scroll.setWidgetResizable(True)
        self._issues_scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        self._issues_scroll.setStyleSheet("QScrollArea, QWidget#IssuesInner { background: transparent; }")
        self._issues_inner = QWidget()
        self._issues_inner.setObjectName("IssuesInner")
        self._issues_lay = QVBoxLayout(self._issues_inner)
        self._issues_lay.setContentsMargins(0, 0, 4, 0)
        self._issues_lay.setSpacing(10)
        self._populate_issues()
        self._issues_scroll.setWidget(self._issues_inner)
        p2_lay.addWidget(self._issues_scroll, 1)

        self.stack.addWidget(p2)

        foot = QHBoxLayout()
        foot.addStretch()
        close_btn = QPushButton("Done")
        close_btn.clicked.connect(self.accept)
        foot.addWidget(close_btn)
        root.addLayout(foot)
        install_glass_combos(self)
        install_button_animations(self)

    def _on_tab_changed(self, idx: int) -> None:
        animate_stack_transition(self.stack, idx)

    def _on_auto_update_toggled(self, checked: bool) -> None:
        prefs = load_prefs()
        prefs["auto_update_enabled"] = bool(checked)
        save_prefs(prefs)

    def _load_yt_auth_prefs(self) -> None:
        try:
            p = load_prefs()
            browser = str(p.get("cookies_browser") or "").strip().lower()
            self.cookies_browser_combo.blockSignals(True)
            for i in range(self.cookies_browser_combo.count()):
                if self.cookies_browser_combo.itemData(i) == browser:
                    self.cookies_browser_combo.setCurrentIndex(i)
                    break
            self.cookies_browser_combo.blockSignals(False)
            self.cookies_file_edit.setText(str(p.get("cookies_file") or ""))
            self.ytdlp_token_edit.setText(str(p.get("ytdlp_token") or ""))
        except Exception:
            pass

    def _on_yt_auth_changed(self, *_args) -> None:
        try:
            p = load_prefs()
            p["cookies_browser"] = str(self.cookies_browser_combo.currentData() or "")
            p["cookies_file"] = self.cookies_file_edit.text().strip()
            p["ytdlp_token"] = self.ytdlp_token_edit.text().strip()
            save_prefs(p)
        except Exception:
            pass

    def _browse_cookies_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Select Netscape cookies.txt File",
            str(Path.home()),
            "Cookies Files (*.txt);;All Files (*)",
        )
        if path:
            self.cookies_file_edit.setText(path)
            self._on_yt_auth_changed()

    def _run_manual_update(self) -> None:
        self.update_now_btn.setEnabled(False)
        self.update_now_btn.setText("Checking && Updating…")
        self.update_status_lbl.setText("Querying PyPI for latest yt-dlp and yt-dlp-ejs…")

        def worker() -> None:
            st = check_and_maybe_update(auto_install=True, force=True)
            self._bridge.done.emit(st)

        threading.Thread(target=worker, daemon=True, name="manual-updater").start()

    def _on_update_finished(self, st: UpdateStatus) -> None:
        self.update_now_btn.setEnabled(True)
        self.update_now_btn.setText("Check && Update Now")
        msg = st.summary
        if st.details:
            msg += f" — {st.details}"
        self.update_status_lbl.setText(msg)
        self.refresh_health(probe_heavy=False)
        p = self.parent()
        if p is not None and hasattr(p, "_apply_update_status"):
            try:
                p._apply_update_status(st)
            except Exception:
                pass

    def refresh_health(self, *, probe_heavy: bool = False) -> None:
        th = get_theme()
        while self._health_lay.count():
            it = self._health_lay.takeAt(0)
            if it and it.widget():
                it.widget().deleteLater()

        for item in collect_system_health(probe_heavy=probe_heavy):
            card = GlassCard(radius=12)
            row = QHBoxLayout(card)
            row.setContentsMargins(12, 9, 12, 9)
            row.setSpacing(10)

            fg, bg, bd = self._badge_style(item.status)
            badge = QLabel(item.status.upper())
            badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
            badge.setFixedWidth(56)
            badge.setStyleSheet(
                f"background: {bg}; color: {fg}; border: 1px solid {bd};"
                " border-radius: 8px; padding: 3px 6px; font-size: 11px; font-weight: 800;"
            )
            row.addWidget(badge)

            col = QVBoxLayout()
            col.setSpacing(2)
            top = QHBoxLayout()
            nm = QLabel(item.name)
            nm.setStyleSheet(f"font-size: 13px; font-weight: 700; color: {th.text_primary};")
            ver = QLabel(item.version)
            ver.setObjectName("MonoBadge")
            top.addWidget(nm)
            top.addStretch()
            top.addWidget(ver)
            col.addLayout(top)

            det = QLabel(item.detail)
            det.setWordWrap(True)
            det.setStyleSheet(f"font-size: 12px; color: {th.text_secondary};")
            col.addWidget(det)
            row.addLayout(col, 1)

            self._health_lay.addWidget(card)
        self._health_lay.addStretch()

    def _populate_issues(self) -> None:
        th = get_theme()
        box_bg = "rgba(8, 10, 16, 165)"
        for entry in KNOWN_ISSUES_PLAYBOOK:
            card = GlassCard(radius=14)
            lay = QVBoxLayout(card)
            lay.setContentsMargins(14, 12, 14, 12)
            lay.setSpacing(6)

            hdr = QHBoxLayout()
            t = QLabel(entry["title"])
            t.setWordWrap(True)
            t.setStyleSheet(f"font-size: 14px; font-weight: 700; color: {th.text_primary};")
            cat = QLabel(entry["category"])
            cat.setObjectName("MonoBadge")
            hdr.addWidget(t, 1)
            hdr.addWidget(cat)
            lay.addLayout(hdr)

            sym = QLabel(f"Symptoms: {entry['symptoms']}")
            sym.setWordWrap(True)
            sym.setStyleSheet(f"font-size: 12px; color: {th.text_secondary};")
            lay.addWidget(sym)

            why = QLabel(f"Why: {entry['why']}")
            why.setWordWrap(True)
            why.setStyleSheet(f"font-size: 12px; color: {th.text_muted};")
            lay.addWidget(why)

            steps = QLabel("\n".join(entry["steps"]))
            steps.setWordWrap(True)
            steps.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            steps.setStyleSheet(
                f"background: {box_bg}; border: 1px solid {th.border_subtle};"
                f" border-radius: 10px; padding: 8px 10px; font-size: 12.5px; color: {th.text_primary};"
            )
            lay.addWidget(steps)

            self._issues_lay.addWidget(card)
            self._issue_cards[entry["key"]] = card
        self._issues_lay.addStretch()

    def _filter_issues(self, text: str) -> None:
        q = (text or "").strip().lower()
        for entry in KNOWN_ISSUES_PLAYBOOK:
            card = self._issue_cards.get(entry["key"])
            if card is None:
                continue
            if not q:
                card.setVisible(True)
                continue
            blob = " ".join(
                [
                    entry["title"],
                    entry["category"],
                    entry["symptoms"],
                    entry["why"],
                    " ".join(entry["steps"]),
                ]
            ).lower()
            card.setVisible(q in blob)

    def focus_issue(self, issue_key: str | None) -> None:
        self.seg.setCurrentIndex(2, emit=False)
        self.stack.setCurrentIndex(2)
        self.search_edit.clear()
        if issue_key and issue_key in self._issue_cards:
            card = self._issue_cards[issue_key]
            self._issues_scroll.ensureWidgetVisible(card, 12, 18)

    def _reveal_logs(self) -> None:
        try:
            LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
            if sys.platform == "win32":
                if LOG_PATH.is_file():
                    subprocess.Popen(["explorer.exe", f"/select,{LOG_PATH}"])
                elif hasattr(os, "startfile"):
                    os.startfile(str(LOG_PATH.parent))  # type: ignore[attr-defined]
            elif sys.platform == "darwin":
                if LOG_PATH.is_file():
                    subprocess.Popen(["open", "-R", str(LOG_PATH)])
                else:
                    subprocess.Popen(["open", str(LOG_PATH.parent)])
            else:
                subprocess.Popen(["xdg-open", str(LOG_PATH.parent)])
        except Exception:
            pass
