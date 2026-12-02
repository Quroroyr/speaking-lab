"""Оффскрин-проверка: .venv\Scripts\python tests\test_teacher.py."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import get_ident
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6.QtCore import QEventLoop, QThreadPool, QTimer, Qt
from PySide6.QtWidgets import QApplication, QDialog, QFileDialog, QInputDialog, QLineEdit, QMessageBox, QTextBrowser

from testovichok import config, mailer, telegram
from testovichok.style import APP_QSS
from testovichok.teacher import TeacherWindow, _PasswordDialog, ask_teacher_access


def check_tasks(window: TeacherWindow, folder: Path) -> None:
    assert not window.isWindowModified()
    window.add_button.click()
    window.test_title.setText("Устный тест")
    window.task_title.setText("Read out loud")
    window.task_instruction.setText("Прочитайте по порядку.")
    window.task_content.setPlainText("One sentence.\n\nAnother <sentence>.")
    window.task_type.setCurrentIndex(window.task_type.findData("topic"))
    assert (window.prep_seconds.value(), window.max_seconds.value()) == (60, 180)
    window.prep_seconds.setValue(12)
    window.max_seconds.setValue(0)
    assert window.max_seconds.text() == "Без лимита"
    window.task_type.setCurrentIndex(window.task_type.findData("sentences"))
    assert not window.content_hint.isHidden()
    assert (window.prep_seconds.value(), window.max_seconds.value()) == (12, 0)
    assert window.isWindowModified()

    previewed = []

    def inspect_preview(dialog: QDialog) -> int:
        reading = dialog.findChild(QTextBrowser, "reading")
        assert reading is not None
        assert reading.toPlainText() == "One sentence.\nAnother <sentence>."
        first = reading.document().firstBlock()
        assert first.textList().count() == 2
        previewed.append(True)
        return QDialog.Accepted

    with patch.object(QDialog, "exec", inspect_preview):
        window._preview()
    assert previewed

    original_id = window.tasks.tasks[0].id
    window.duplicate_button.click()
    copy_id = window.tasks.tasks[1].id
    assert copy_id != original_id
    window.up_button.click()
    assert [task.id for task in window.tasks.tasks] == [copy_id, original_id]
    window.down_button.click()
    assert [task.id for task in window.tasks.tasks] == [original_id, copy_id]
    window.save_button.click()
    assert not window.isWindowModified()
    tasks = config.load_tasks()
    assert tasks.title == "Устный тест"
    assert tasks.tasks[0] == config.Task(
        id=original_id, title="Read out loud", type="sentences", instruction="Прочитайте по порядку.",
        content="One sentence.\n\nAnother <sentence>.", prep_seconds=12, max_seconds=0,
    )

    exported = folder / "draft.json"
    with patch.object(QFileDialog, "getSaveFileName", return_value=(str(exported), "")):
        window._export_tasks()
    assert json.loads(exported.read_text(encoding="utf-8")) == tasks.to_dict()
    exported.write_text(json.dumps({"title": "Импорт", "tasks": []}), encoding="utf-8")
    with patch.object(QFileDialog, "getOpenFileName", return_value=(str(exported), "")):
        window._import_tasks()
        exported.write_text('{"tasks": [{} , 42]}', encoding="utf-8")
        with patch.object(QMessageBox, "warning") as warning:
            window._import_tasks()
            assert "задания № 2" in warning.call_args.args[2]
        exported.write_text('{"tasks": [{"prep_seconds": 10000000000}]}', encoding="utf-8")
        with patch.object(QMessageBox, "warning") as warning:
            window._import_tasks()
            assert "до 600 сек" in warning.call_args.args[2]
    assert window.isWindowModified()
    assert not window.task_editor.isEnabled()
    assert window.tasks.title == "Импорт"
    assert config.load_tasks() == tasks
    window.save_button.click()
    assert config.load_tasks() == config.TaskSet(title="Импорт")


def check_settings(window: TeacherWindow) -> None:
    window.tabs.setCurrentIndex(1)
    window.email_delivery.click()
    assert window.mail_card.isVisible() and window.telegram_card.isHidden()
    window.teacher_email.setText("teacher@example.test")
    window.smtp_port.setValue(587)
    assert window.smtp_preset.currentText() == "Другой"
    window.smtp_preset.setCurrentText("Gmail")
    window.smtp_preset.activated.emit(window.smtp_preset.currentIndex())
    assert window.smtp_host.text() == "smtp.gmail.com"
    assert window.smtp_port.value() == 465
    window.smtp_user.setText("sender@example.test")
    window.smtp_password.setText("example-password")
    window.subject_template.setText("{test} · {name} · {group} · {date}")
    window.max_attempts.setValue(0)
    window.allow_rerecord.setChecked(False)
    assert not window.max_attempts.isEnabled()
    window.bitrate.setCurrentIndex(window.bitrate.findData(96))

    calls = []
    loop = QEventLoop()
    watchdog = QTimer()
    watchdog.setSingleShot(True)
    watchdog.timeout.connect(loop.quit)

    def mail_check(settings: config.Settings) -> None:
        calls.append((get_ident(), settings))

    with (patch.object(mailer, "test_connection", mail_check),
          patch.object(QMessageBox, "information", side_effect=lambda *_: loop.quit()),
          patch.object(QMessageBox, "warning") as warning):
        window.test_connection_button.click()
        assert not window.test_connection_button.isEnabled()
        assert not window.test_email_button.isEnabled()
        assert window.cursor().shape() == Qt.WaitCursor
        watchdog.start(5000)
        loop.exec()
        watchdog.stop()
        warning.assert_not_called()
    assert window.test_connection_button.isEnabled()
    assert window.test_email_button.isEnabled()
    (thread_id, snapshot), = calls
    assert thread_id != get_ident()
    assert snapshot.teacher_email == "teacher@example.test"
    assert snapshot.password_plain() == "example-password"
    assert not config.load_settings().smtp_password

    window.save_button.click()
    saved = config.load_settings()
    assert saved == snapshot
    assert saved.delivery == config.DELIVERY_EMAIL
    assert saved.smtp_password.startswith("obf:")
    assert (saved.allow_rerecord, saved.max_attempts, saved.bitrate) == (False, 0, 96)


def check_telegram(app: QApplication, window: TeacherWindow) -> None:
    key = "123456:example-token"
    chat_id = -1001234567890
    other_id = -1001234567891
    groups = ["ИВТ-21", "ИВТ-22"]
    topics = {"ИВТ-21": 101, "ИВТ-22": 102}
    chats = []
    main_thread = get_ident()
    sent = []

    def wait_for_job() -> None:
        assert QThreadPool.globalInstance().waitForDone(5000)
        app.processEvents()

    def bot_info(token: str) -> dict:
        assert get_ident() != main_thread and token == key
        return {"username": "speaking_lab_bot", "first_name": "Speaking Lab"}

    def find_chats(token: str) -> list[dict]:
        assert get_ident() != main_thread and token == key
        return list(chats)

    def check_chat(token: str, selected: int) -> dict:
        assert get_ident() != main_thread and token == key and selected in (chat_id, other_id)
        ready = selected == chat_id
        return {"title": "Speaking Lab" if ready else "Другая группа", "is_forum": ready,
                "is_admin": ready, "can_manage_topics": ready}

    def create_topics(token: str, selected: int, names: list[str], existing: dict) -> dict:
        assert get_ident() != main_thread
        assert (token, selected, names, existing) == (key, chat_id, groups, {})
        return topics.copy()

    def send_test(token: str, selected: int, existing: dict) -> None:
        assert get_ident() != main_thread
        assert (token, selected, existing) == (key, chat_id, topics)
        sent.append(selected)
        if len(sent) == 2:
            raise telegram.TgError("Проверьте права бота.")

    originals = telegram.bot_info, telegram.find_chats, telegram.check_chat, telegram.create_topics, telegram.send_test
    telegram.bot_info, telegram.find_chats, telegram.check_chat = bot_info, find_chats, check_chat
    telegram.create_topics, telegram.send_test = create_topics, send_test
    try:
        window.telegram_delivery.click()
        assert window.telegram_card.isVisible() and window.mail_card.isHidden()
        assert window.isWindowModified()
        window.tg_token.setText(key)
        assert window.tg_token.echoMode() == QLineEdit.Password
        window.show_token_button.click()
        assert window.tg_token.echoMode() == QLineEdit.Normal
        window.show_token_button.click()
        window.check_bot_button.click()
        assert not window.find_chat_button.isEnabled()
        assert not window.create_topics_button.isEnabled()
        assert not window.send_test_message_button.isEnabled()
        assert window.cursor().shape() == Qt.WaitCursor
        wait_for_job()
        assert window.tg_bot_status.text() == "Бот @speaking_lab_bot подключён"

        window.find_chat_button.click()
        wait_for_job()
        assert "Напишите что-нибудь в группе" in window.tg_chat_feedback.text()
        chats.append({"id": chat_id, "title": "Группа", "type": "supergroup", "is_forum": True})
        window.find_chat_button.click()
        wait_for_job()
        wait_for_job()
        assert window.tg_chat_status.text().count("✅") == 3

        window.tg_groups.setPlainText("ИВТ-21\nИВТ-22\nИВТ-21\n  ")
        window.create_topics_button.click()
        wait_for_job()
        assert window.tg_feedback.text() == "Создано тем: 2"
        assert [window.tg_topic_list.item(i).text() for i in range(window.tg_topic_list.count())] == groups

        window.send_test_message_button.click()
        wait_for_job()
        assert window.tg_feedback.text() == "Пробное сообщение отправлено."
        window.send_test_message_button.click()
        wait_for_job()
        assert sent == [chat_id, chat_id]
        assert window.tg_feedback.text() == "Проверьте права бота."

        assert not config.load_settings().tg_token
        window.save_button.click()
        saved = config.load_settings()
        assert saved.delivery == config.DELIVERY_TELEGRAM
        assert saved.groups == groups and saved.tg_topics == topics
        assert (saved.tg_chat_id, saved.tg_chat_title) == (chat_id, "Speaking Lab")
        assert saved.tg_token.startswith("obf:") and saved.token_plain() == key
        assert saved.password_plain() == "example-password"

        reopened = TeacherWindow()
        assert reopened.telegram_delivery.isChecked() and reopened.tg_token.text() == key
        assert reopened.tg_topic_list.count() == 2

        # удаление темы: «удалить в Telegram» и «только из программы»
        deleted = []
        telegram.delete_topic = lambda token, chat, thread: deleted.append(thread) or True
        first, second = list(topics)
        assert not reopened.delete_topic_button.isEnabled()
        reopened.tg_topic_list.setCurrentRow(0)
        assert reopened.delete_topic_button.isEnabled()
        with patch.object(TeacherWindow, "_ask_topic_action", lambda self, name: "telegram"), \
                patch(f"{TeacherWindow.__module__}._confirm", lambda *a: True):
            reopened.delete_topic_button.click()
            wait_for_job()
        assert deleted == [topics[first]], deleted
        assert first not in reopened._settings_from_form().tg_topics
        assert first not in reopened._settings_from_form().groups
        reopened.tg_topic_list.setCurrentRow(0)
        with patch.object(TeacherWindow, "_ask_topic_action", lambda self, name: "forget"):
            reopened.delete_topic_button.click()
        assert deleted == [topics[first]]          # в Telegram второй раз не ходили
        assert reopened._settings_from_form().tg_topics == {}
        assert second not in reopened._settings_from_form().groups
        reopened.save_button.click()
        assert config.load_settings().tg_topics == {} and config.load_settings().groups == []
        reopened.deleteLater()
        reopened = TeacherWindow()
        chats.append({"id": other_id, "title": "Группа", "type": "supergroup", "is_forum": False})

        def choose_group(parent, title, label, options, current, editable):
            assert get_ident() == main_thread
            assert options == [f"Группа ({chat_id})", f"Группа ({other_id})"]
            return options[1], True

        with patch.object(QInputDialog, "getItem", choose_group):
            reopened.find_chat_button.click()
            wait_for_job()
            wait_for_job()
        assert reopened.isWindowModified()
        assert reopened.tg_chat_status.text().count("⚠") == 3
        assert reopened.tg_topic_list.count() == 0
        assert reopened._settings_from_form().tg_chat_id == other_id
        assert reopened._settings_from_form().tg_topics == {}
        reopened.deleteLater()
    finally:
        (telegram.bot_info, telegram.find_chats, telegram.check_chat,
         telegram.create_topics, telegram.send_test) = originals


def check_closing(app: QApplication, window: TeacherWindow) -> None:
    def choose(role: QMessageBox.ButtonRole) -> None:
        dialog = app.activeModalWidget()
        if isinstance(dialog, QMessageBox):
            for button in dialog.buttons():
                if dialog.buttonRole(button) == role:
                    button.click()
                    return
            dialog.reject()

    closed = []
    window.closed.connect(lambda: closed.append(True))
    window.test_title.setText("Закрытие с сохранением")
    QTimer.singleShot(0, lambda: choose(QMessageBox.RejectRole))
    assert not window.close()
    assert not closed
    assert config.load_tasks().title == "Импорт"
    QTimer.singleShot(0, lambda: choose(QMessageBox.AcceptRole))
    assert window.close()
    assert closed == [True]
    assert config.load_tasks().title == "Закрытие с сохранением"


def main() -> None:
    app = QApplication([])
    app.setStyleSheet(APP_QSS)
    with TemporaryDirectory() as temp, patch.object(config, "data_dir", return_value=Path(temp)):
        config.save_tasks(config.TaskSet())

        def set_password(dialog: _PasswordDialog) -> int:
            dialog.password.setText("example-teacher")
            dialog.confirmation.setText("example-teacher")
            dialog.accept()
            return dialog.result()

        with patch.object(_PasswordDialog, "exec", set_password):
            assert ask_teacher_access()
        assert config.check_password("example-teacher", config.load_settings().teacher_password)

        window = TeacherWindow()
        window.resize(1366, 768)
        window.show()
        app.processEvents()
        assert window.width() <= 1366 and window.height() <= 768
        check_tasks(window, Path(temp))
        check_settings(window)
        check_telegram(app, window)
        check_closing(app, window)
    print("Teacher smoke test passed")


if __name__ == "__main__":
    main()
