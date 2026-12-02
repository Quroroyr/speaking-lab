"""Фирменная шапка Speaking Lab."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QVBoxLayout

from .config import APP_NAME

ICON_FILE = Path(__file__).resolve().parent / "assets" / "speaking_lab.ico"


def brand_bar(subtitle: str = "Английский язык · устная речь") -> QFrame:
    bar = QFrame()
    bar.setObjectName("brandbar")
    bar.setFixedHeight(68)
    lay = QHBoxLayout(bar)
    lay.setContentsMargins(20, 8, 24, 10)
    lay.setSpacing(14)

    icon = QLabel()
    icon.setPixmap(QPixmap(str(ICON_FILE)).scaled(40, 40, Qt.KeepAspectRatio, Qt.SmoothTransformation))
    lay.addWidget(icon)

    col = QVBoxLayout()
    col.setSpacing(0)
    app = QLabel(APP_NAME)
    app.setObjectName("brandapp")
    col.addWidget(app)
    sub = QLabel(subtitle)
    sub.setObjectName("brandsub")
    col.addWidget(sub)
    lay.addLayout(col)
    lay.addStretch(1)
    developer = QLabel("Developer: Malyshev Vasily")
    developer.setObjectName("brandsub")
    lay.addWidget(developer)
    github = QLabel('<a style="color:#e1efff" href="https://github.com/Quroroyr/speaking-lab">GitHub</a>')
    github.setObjectName("brandsub")
    github.setTextFormat(Qt.RichText)
    github.setTextInteractionFlags(Qt.LinksAccessibleByMouse | Qt.LinksAccessibleByKeyboard)
    github.setFocusPolicy(Qt.StrongFocus)
    github.setOpenExternalLinks(True)
    github.setToolTip("github.com/Quroroyr/speaking-lab")
    lay.addWidget(github)
    return bar
