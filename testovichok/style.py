"""Цвета и стили интерфейса Speaking Lab."""

BLUE = "#1976d2"         # основной фирменный синий
BLUE_HOVER = "#1565c0"
BLUE_DARK = "#0d47a1"    # шапка сайта, заголовки
GREEN = "#33cc33"        # зелёный из герба
GREEN_TEXT = "#23892a"   # зелёный для текста (на белом читается лучше #33cc33)
DANGER = "#c62828"
BG = "#f3f6fb"
BORDER = "#d5dceb"
TEXT = "#1b2436"
MUTED = "#61708a"

ACCENT = BLUE

from pathlib import Path as _Path
# стрелка списка; путь с прямыми слэшами — так его понимает QSS
CHEVRON = (_Path(__file__).resolve().parent / "assets" / "chevron.svg").as_posix()
CHEVRON_UP = (_Path(__file__).resolve().parent / "assets" / "chevron-up.svg").as_posix()
OK = GREEN_TEXT

APP_QSS = f"""
QWidget {{
    font-family: "Segoe UI", Arial, sans-serif;
    font-size: 11pt;
    color: {TEXT};
}}
QMainWindow, QDialog, QWidget#page {{
    background: {BG};
}}
QLabel#h1 {{ font-size: 20pt; font-weight: 600; color: {BLUE_DARK}; }}
QLabel#h2 {{ font-size: 14pt; font-weight: 600; color: {BLUE_DARK}; }}
QLabel#muted {{ color: {MUTED}; }}
QLabel#countdown {{ font-size: 64pt; font-weight: 700; color: {BLUE}; }}
QLabel#rec {{ font-size: 14pt; font-weight: 600; color: {DANGER}; }}

QFrame#brandbar {{
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 {BLUE_DARK}, stop:1 {BLUE});
    border: none;
    border-bottom: 4px solid {GREEN};
}}
QFrame#brandbar QLabel {{ color: #ffffff; background: transparent; }}
QLabel#brandname {{ font-size: 17pt; font-weight: 700; letter-spacing: 1px; }}
QLabel#brandsep {{ color: {GREEN}; font-size: 17pt; }}
QLabel#brandapp {{ font-size: 13pt; font-weight: 600; }}
QLabel#brandsub {{ font-size: 10pt; color: #cfe0f7; }}

QFrame#card {{
    background: #ffffff;
    border: 1px solid {BORDER};
    border-top: 3px solid {BLUE};
    border-radius: 8px;
}}
QTextBrowser#reading {{
    background: #ffffff;
    border: 1px solid {BORDER};
    border-left: 4px solid {GREEN};
    border-radius: 8px;
    padding: 14px;
    font-size: 16pt;
}}
QLineEdit, QPlainTextEdit, QTextEdit {{
    background: #ffffff;
    border: 1px solid #c3cddf;
    border-radius: 6px;
    padding: 6px 8px;
    selection-background-color: {BLUE};
}}
QSpinBox, QComboBox {{
    background: #ffffff;
    color: {TEXT};
    border: 1px solid #c3cddf;
    border-radius: 6px;
    padding: 5px 8px;
    min-height: 26px;
}}
QComboBox:hover, QSpinBox:hover {{ border-color: {BLUE}; }}
QComboBox:focus, QSpinBox:focus {{ border-color: {BLUE}; }}
QComboBox::drop-down {{ border: none; width: 28px; }}
QComboBox::down-arrow {{ image: url("{CHEVRON}"); width: 12px; height: 8px; }}
/* выпадающий список — всегда светлый, даже при тёмной теме Windows */
QComboBox QAbstractItemView {{
    background: #ffffff;
    color: {TEXT};
    border: 1px solid {BORDER};
    selection-background-color: #dcebfb;
    selection-color: {BLUE_DARK};
    outline: none;
    padding: 4px;
}}
QSpinBox {{ padding-right: 26px; }}
QSpinBox::up-button, QSpinBox::down-button {{
    subcontrol-origin: border; width: 24px; background: #f5f8fd;
    border-left: 1px solid #c3cddf;
}}
QSpinBox::up-button {{ subcontrol-position: top right; border-top-right-radius: 6px;
    border-bottom: 1px solid #e2e7f0; }}
QSpinBox::down-button {{ subcontrol-position: bottom right; border-bottom-right-radius: 6px; }}
QSpinBox::up-button:hover, QSpinBox::down-button:hover {{ background: #e8f1fc; }}
QSpinBox::up-arrow {{ image: url("{CHEVRON_UP}"); width: 10px; height: 7px; }}
QSpinBox::down-arrow {{ image: url("{CHEVRON}"); width: 10px; height: 7px; }}
QSpinBox::up-arrow:disabled, QSpinBox::down-arrow:disabled {{ image: none; }}
QComboBox QAbstractItemView::item {{ min-height: 30px; padding: 2px 8px; }}
QMessageBox, QInputDialog {{ background: #ffffff; }}
QToolTip {{ background: #ffffff; color: {TEXT}; border: 1px solid {BORDER}; }}
QLineEdit:focus, QPlainTextEdit:focus {{ border-color: {BLUE}; }}
QPushButton {{
    background: #ffffff;
    border: 1px solid #c3cddf;
    border-radius: 6px;
    padding: 8px 16px;
    color: {BLUE_DARK};
}}
QPushButton:hover {{ background: #e8f1fc; border-color: {BLUE}; }}
QPushButton:disabled {{ color: #a3aab8; background: #f1f3f7; border-color: #dde2ec; }}
QPushButton#primary {{
    background: {BLUE}; color: #ffffff; border: none; font-weight: 600;
}}
QPushButton#primary:hover {{ background: {BLUE_HOVER}; }}
QPushButton#primary:disabled {{ background: #9fc2ea; }}
QPushButton#danger {{
    background: {DANGER}; color: #ffffff; border: none; font-weight: 600;
}}
QPushButton#danger:hover {{ background: #a91f1f; }}
QListWidget {{
    background: #ffffff;
    border: 1px solid {BORDER};
    border-radius: 8px;
    padding: 4px;
}}
QListWidget::item {{ padding: 6px 4px; }}
QListWidget::item:selected {{ background: #dcebfb; color: {BLUE_DARK}; }}
QProgressBar {{
    border: 1px solid {BORDER}; border-radius: 5px; background: #ffffff;
    height: 10px; text-align: center;
}}
QProgressBar::chunk {{ background: {GREEN}; border-radius: 4px; }}
QTabWidget::pane {{ border: 1px solid {BORDER}; border-radius: 6px; background: {BG}; top: -1px; }}
QTabBar::tab {{
    background: #e6ecf6; color: {MUTED}; padding: 8px 18px; margin-right: 2px;
    border-top-left-radius: 6px; border-top-right-radius: 6px;
}}
QTabBar::tab:selected {{ background: #ffffff; color: {BLUE_DARK}; font-weight: 600;
    border-bottom: 3px solid {GREEN}; }}
"""


def apply_theme(app) -> None:
    """Светлое оформление независимо от тёмной темы Windows.

    Стиль windows11 берёт цвета из системы (тёмные списки, диалоги), поэтому — Fusion
    со своей светлой палитрой, а поверх неё APP_QSS.
    """
    from PySide6.QtGui import QColor, QPalette

    app.setStyle("Fusion")
    pal = QPalette()
    roles = {
        QPalette.Window: BG, QPalette.WindowText: TEXT,
        QPalette.Base: "#ffffff", QPalette.AlternateBase: "#f5f8fd",
        QPalette.Text: TEXT, QPalette.Button: "#ffffff", QPalette.ButtonText: BLUE_DARK,
        QPalette.ToolTipBase: "#ffffff", QPalette.ToolTipText: TEXT,
        QPalette.PlaceholderText: "#8a94a8", QPalette.Highlight: BLUE,
        QPalette.HighlightedText: "#ffffff", QPalette.Link: BLUE, QPalette.BrightText: "#ffffff",
    }
    for role, color in roles.items():
        for group in (QPalette.Active, QPalette.Inactive):
            pal.setColor(group, role, QColor(color))
    for role in (QPalette.WindowText, QPalette.Text, QPalette.ButtonText):
        pal.setColor(QPalette.Disabled, role, QColor("#a3aab8"))
    app.setPalette(pal)
    try:  # Qt 6.8+: не подстраиваться под системную тёмную тему
        from PySide6.QtCore import Qt
        app.styleHints().setColorScheme(Qt.ColorScheme.Light)
    except Exception:
        pass
    app.setStyleSheet(APP_QSS)
