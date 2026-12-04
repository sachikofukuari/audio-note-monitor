"""
Dedicated collapsible Saved Library drawer (Liquid Glass sidebar).
"""

from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from .glass_widgets import GlassCard


class LibraryDrawer(GlassCard):
    """Categorized Saved Library sidebar inside an Apple Liquid Glass container."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent, radius=18)
        self.setObjectName("LibraryDrawer")
        self.setMinimumWidth(220)
        self.setMaximumWidth(300)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 12, 12, 12)
        lay.setSpacing(8)

        hdr = QHBoxLayout()
        hdr.setSpacing(8)
        title = QLabel("Saved Library")
        title.setObjectName("TrackTitle")
        hdr.addWidget(title, 1)

        self.storage_badge = QLabel("0 · 0 B")
        self.storage_badge.setObjectName("MonoBadge")
        hdr.addWidget(self.storage_badge)
        lay.addLayout(hdr)

        hint = QLabel("Double-click any saved track to open instantly")
        hint.setObjectName("MutedLabel")
        hint.setWordWrap(True)
        lay.addWidget(hint)

        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("Filter saved tracks…")
        lay.addWidget(self.search_edit)

        self.list_widget = QListWidget()
        self.list_widget.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        if self.list_widget.viewport() is not None:
            self.list_widget.viewport().setAttribute(
                Qt.WidgetAttribute.WA_TranslucentBackground, True
            )
            self.list_widget.viewport().setAutoFillBackground(False)
        self.list_widget.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list_widget.setTextElideMode(Qt.TextElideMode.ElideRight)
        lay.addWidget(self.list_widget, 1)

        act_lbl = QLabel("TRACK ACTIONS")
        act_lbl.setObjectName("SectionLabel")
        lay.addWidget(act_lbl)

        row1 = QHBoxLayout()
        row1.setSpacing(6)
        self.open_btn = QPushButton("Open")
        self.remove_btn = QPushButton("Remove")
        row1.addWidget(self.open_btn, 1)
        row1.addWidget(self.remove_btn, 1)
        lay.addLayout(row1)

        mgmt_lbl = QLabel("CACHE & MIGRATION")
        mgmt_lbl.setObjectName("SectionLabel")
        lay.addWidget(mgmt_lbl)

        row2 = QHBoxLayout()
        row2.setSpacing(6)
        self.import_v1_btn = QPushButton("Import V1")
        self.import_v1_btn.setToolTip(
            "Copy and merge offline songs, acapellas, and pitch tracks from AudioNoteMonitor V1"
        )
        self.clear_btn = QPushButton("Clear All")
        self.clear_btn.setObjectName("DangerPill")
        self.clear_btn.setToolTip("Delete all cached downloads, acapellas, and history")
        row2.addWidget(self.import_v1_btn, 1)
        row2.addWidget(self.clear_btn)
        lay.addLayout(row2)
