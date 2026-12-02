"""Интерактивный гайд преподавателя на локальных снимках интерфейса."""
from __future__ import annotations

import json
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QFrame, QLabel, QPushButton, QScrollArea, QSizePolicy, QVBoxLayout, QWidget

GUIDE_DIR = Path(__file__).resolve().parent / "assets" / "guide"

FIELD_STYLE = """
QPushButton { background: transparent; border: 1px solid transparent; padding: 0; }
QPushButton:hover, QPushButton:focus, QPushButton:checked {
    background: rgba(26, 102, 190, 36);
    border: 1px solid #1a66be;
}
"""


def _label(text: str, role: str = "") -> QLabel:
    label = QLabel(text)
    label.setObjectName(role)
    label.setTextFormat(Qt.PlainText)
    label.setWordWrap(True)
    return label


class GuideScreenshot(QWidget):
    def __init__(self, screen: dict, scroll: QScrollArea) -> None:
        super().__init__()
        self._scroll = scroll
        self._pixmap = QPixmap(str(GUIDE_DIR / screen["image"]))
        if self._pixmap.isNull():
            raise OSError("Снимок интерфейса не удалось открыть.")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self._picture = QLabel()
        self._picture.setScaledContents(True)
        self._picture.setPixmap(self._pixmap)
        self._picture.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self._picture.setMaximumWidth(self._pixmap.width())
        layout.addWidget(self._picture)
        card = QFrame()
        card.setObjectName("card")
        card_layout = QVBoxLayout(card)
        self.help_title = _label("Подсказка по полю", "h2")
        self.help_text = _label("Нажмите на поле или кнопку на снимке.")
        card_layout.addWidget(self.help_title)
        card_layout.addWidget(self.help_text)
        layout.addWidget(card)
        self.fields = []
        for field in screen["fields"]:
            button = QPushButton(self._picture)
            button.setAccessibleName(field["title"])
            button.setToolTip(field["title"])
            button.setCheckable(True)
            button.setAutoExclusive(True)
            button.setCursor(Qt.PointingHandCursor)
            button.setStyleSheet(FIELD_STYLE)
            button.clicked.connect(lambda _checked, item=field: self._show_help(item))
            self.fields.append((button, field["rect"]))

    def _show_help(self, field: dict) -> None:
        self.help_title.setText(field["title"])
        self.help_text.setText(field["help"])
        self.layout().activate()
        self._scroll.ensureWidgetVisible(self.help_text, 12, 15)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        width = min(event.size().width(), self._pixmap.width())
        height = round(width * self._pixmap.height() / self._pixmap.width())
        self._picture.setFixedHeight(height)
        for button, (x, y, w, h) in self.fields:
            button.setGeometry(round(x * width), round(y * height),
                               round(w * width), round(h * height))


class GuideTab(QScrollArea):
    def __init__(self) -> None:
        super().__init__()
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        page = QWidget()
        self.setWidget(page)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(16, 14, 16, 18)
        layout.setSpacing(12)
        layout.addWidget(_label("Как создать и выдать тест в Speaking Lab", "h1"))
        try:
            guide = json.loads((GUIDE_DIR / "guide.json").read_text(encoding="utf-8"))
            steps = [(step["title"], step["html"]) for step in guide["steps"]]
            types = [(kind["name"], kind["description"]) for kind in guide["types"]]
            editor, delivery = (GuideScreenshot(screen, self) for screen in guide["screens"])
        except (OSError, ValueError, KeyError, TypeError) as exc:
            layout.addWidget(_label(f"Не удалось загрузить гайд. {exc}"))
            layout.addStretch()
            return
        layout.addWidget(editor)
        for index, (title, instructions) in enumerate(steps):
            layout.addWidget(_label(title, "h2"))
            body = QLabel()
            body.setTextFormat(Qt.RichText)
            body.setWordWrap(True)
            body.setText(instructions)
            layout.addWidget(body)
            if index == 2:
                layout.addWidget(delivery)
        layout.addWidget(_label("Типы заданий", "h2"))
        for name, description in types:
            layout.addWidget(_label(name, "h2"))
            layout.addWidget(_label(description))
        layout.addStretch()
