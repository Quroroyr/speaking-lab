"""Точка входа. Без аргументов — окно студента, с --teacher — сразу режим преподавателя."""
from __future__ import annotations

import sys
import traceback
from pathlib import Path

from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication, QMenu, QMessageBox, QSystemTrayIcon, QWidget

from . import attempts, config
from .style import apply_theme



ICON_FILE = Path(__file__).resolve().parent / "assets" / "speaking_lab.ico"


def _show_tray(window: QWidget, icon: QIcon) -> QSystemTrayIcon | None:
    if not QSystemTrayIcon.isSystemTrayAvailable():
        return None

    def open_window() -> None:
        if window.isMinimized():
            window.showNormal()
        else:
            window.show()
        window.raise_()
        window.activateWindow()

    tray = QSystemTrayIcon(icon, window)
    tray.setToolTip(config.APP_NAME)
    menu = QMenu(window)
    menu.addAction("Открыть Speaking Lab", open_window)
    menu.addAction("Выход", window.close)
    tray.setContextMenu(menu)
    tray.activated.connect(lambda reason: open_window()
                           if reason == QSystemTrayIcon.ActivationReason.Trigger else None)
    tray.show()
    return tray


def _excepthook(etype, value, tb) -> None:
    text = "".join(traceback.format_exception(etype, value, tb))
    try:
        (config.data_dir() / "error.log").open("a", encoding="utf-8").write(text + "\n")
    except Exception:
        pass
    QMessageBox.critical(None, config.APP_NAME,
                         f"Произошла ошибка:\n{value}\n\nПодробности в data\\error.log")


def _selfcheck(out: str) -> int:
    """--selfcheck <файл>: записать, что видит программа (для диагностики сборки)."""
    import json
    s, ts = config.load_settings(), config.load_tasks()
    info = {"student_build": config.is_student_build(), "tasks": len(ts.tasks),
            "title": ts.title, "mail_ready": s.mail_ready, "teacher_email": s.teacher_email,
            "has_teacher_hash": bool(s.teacher_password)}
    info["app_icon"] = ICON_FILE.is_file()
    with open(out, "w", encoding="utf-8") as f:
        json.dump(info, f, ensure_ascii=False)
    return 0


def _selfcheck_guide(out: str) -> int:
    import json
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QLabel
    from .guide import GuideScreenshot
    from .teacher import TeacherWindow

    app = QApplication([])
    apply_theme(app)
    window = TeacherWindow()
    window.resize(950, 720)
    window.tabs.setCurrentIndex(2)
    window.show()
    app.processEvents()
    guide = window.tabs.currentWidget()
    screenshots = guide.findChildren(GuideScreenshot)
    counts = [len(screenshot.fields) for screenshot in screenshots]
    opened = []
    for screenshot in screenshots:
        button, _ = screenshot.fields[0]
        guide.ensureWidgetVisible(button)
        app.processEvents()
        if button.width() <= 0 or button.height() <= 0:
            raise RuntimeError("Зона подсказки не отображается.")
        QTest.mouseClick(button, Qt.LeftButton)
        if screenshot.help_title.text() != button.accessibleName():
            raise RuntimeError("Подсказка не соответствует выбранному полю.")
        opened.append(screenshot.help_title.text())
    subtitles = [label.text() for label in window.findChildren(QLabel, "brandsub")]
    window.close()
    with open(out, "w", encoding="utf-8") as f:
        json.dump({"tab": window.tabs.tabText(2), "fields": counts, "opened": opened,
                   "header_labels": subtitles}, f, ensure_ascii=False)
    return 0


def main() -> int:
    if len(sys.argv) >= 3 and sys.argv[1] == "--selfcheck-guide":
        return _selfcheck_guide(sys.argv[2])
    if len(sys.argv) >= 3 and sys.argv[1] == "--selfcheck":
        return _selfcheck(sys.argv[2])
    sys.excepthook = _excepthook
    app = QApplication(sys.argv)
    app.setApplicationName(config.APP_NAME)
    icon = QIcon(str(ICON_FILE))
    app.setWindowIcon(icon)
    apply_theme(app)

    if "--teacher" in sys.argv and not config.is_student_build():
        from . import teacher
        if not teacher.ask_teacher_access():
            return 0
        win = teacher.TeacherWindow()
    else:
        from .student import StudentWindow
        pending_only = None
        try:
            exhausted = attempts.remaining() == 0
        except attempts.AttemptError as exc:
            QMessageBox.warning(None, config.APP_NAME, str(exc))
            return 1
        if exhausted:
            from . import mailer
            settings = config.load_settings()
            build_id, _ = attempts.policy()
            pending_only = mailer.pending_sessions(settings, build_id) if settings.mail_ready else []
            if not pending_only:
                QMessageBox.information(None, config.APP_NAME, attempts.EXHAUSTED)
                return 0
        win = StudentWindow(pending_only=pending_only)
    win.show()
    tray = _show_tray(win, icon)
    try:
        return app.exec()
    finally:
        if tray is not None:
            tray.hide()


if __name__ == "__main__":
    sys.exit(main())
