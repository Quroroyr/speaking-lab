"""Редактор заданий и настроек преподавателя."""
from __future__ import annotations

import base64
import json
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from threading import Event

from PySide6.QtCore import (
    QIODevice, QObject, QRunnable, QSaveFile, QSignalBlocker, Qt, QThreadPool, Signal, Slot,
)
from PySide6.QtGui import QCloseEvent, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDialog, QFileDialog, QFormLayout,
    QFrame, QGridLayout, QHBoxLayout, QInputDialog, QLabel, QLineEdit, QListWidget, QMainWindow,
    QMessageBox, QPlainTextEdit, QPushButton, QRadioButton, QScrollArea, QSpinBox,
    QSplitter, QTabWidget, QVBoxLayout, QWidget,
)

from . import config, mailer, telegram
from .guide import GuideTab
from .config import APP_NAME, DELIVERY_EMAIL, DELIVERY_TELEGRAM, TASK_TYPES, Settings, Task, TaskSet


SMTP_PRESETS = {
    "Яндекс": ("smtp.yandex.ru", 465),
    "Mail.ru": ("smtp.mail.ru", 465),
    "Gmail": ("smtp.gmail.com", 465),
}


def _label(text: str, role: str = "") -> QLabel:
    label = QLabel(text)
    label.setObjectName(role)
    label.setWordWrap(True)
    label.setTextFormat(Qt.PlainText)
    return label


def _button(text: str, action: Callable, role: str = "") -> QPushButton:
    button = QPushButton(text)
    button.setObjectName(role)
    button.setCursor(Qt.PointingHandCursor)
    button.clicked.connect(action)
    return button


def _password_field(text: str = "") -> QLineEdit:
    field = QLineEdit(text)
    field.setEchoMode(QLineEdit.Password)
    return field


def _spinbox(minimum: int, maximum: int, special: str = "") -> QSpinBox:
    field = QSpinBox()
    field.setRange(minimum, maximum)
    field.setSpecialValueText(special)
    return field


def _card() -> tuple[QFrame, QVBoxLayout]:
    frame = QFrame()
    frame.setObjectName("card")
    layout = QVBoxLayout(frame)
    layout.setContentsMargins(16, 14, 16, 14)
    layout.setSpacing(10)
    return frame, layout


def _confirm(parent: QWidget, text: str, action: str) -> bool:
    box = QMessageBox(QMessageBox.Question, APP_NAME, text, parent=parent)
    yes = box.addButton(action, QMessageBox.AcceptRole)
    cancel = box.addButton("Отмена", QMessageBox.RejectRole)
    box.setDefaultButton(cancel)
    box.setEscapeButton(cancel)
    box.exec()
    confirmed = box.clickedButton() is yes
    box.deleteLater()
    return confirmed


class _PasswordDialog(QDialog):
    def __init__(self, parent: QWidget | None, stored: str, change: bool = False) -> None:
        super().__init__(parent)
        self.stored = stored
        self.setting_password = change or not stored
        title = "Сменить пароль" if change else "Режим преподавателя"
        self.setWindowTitle(title)

        layout = QVBoxLayout(self)
        layout.addWidget(_label(title, "h2"))
        if not stored:
            layout.addWidget(_label("Задайте пароль для входа в режим преподавателя.", "muted"))

        form = QFormLayout()
        self.current = _password_field() if change and stored else None
        if self.current is not None:
            form.addRow("Текущий пароль", self.current)
        self.password = _password_field()
        form.addRow("Новый пароль" if self.setting_password else "Пароль", self.password)
        if self.setting_password:
            self.confirmation = _password_field()
            form.addRow("Повторите пароль", self.confirmation)
        layout.addLayout(form)

        self.error = _label("", "muted")
        self.error.hide()
        layout.addWidget(self.error)
        buttons = QHBoxLayout()
        buttons.addStretch()
        cancel = _button("Отмена", self.reject)
        cancel.setAutoDefault(False)
        buttons.addWidget(cancel)
        submit = _button("Сохранить" if self.setting_password else "Войти", self.accept, "primary")
        submit.setDefault(True)
        buttons.addWidget(submit)
        layout.addLayout(buttons)
        (self.current or self.password).setFocus()

    def accept(self) -> None:
        password = self.password.text()
        if self.current is not None and not config.check_password(self.current.text(), self.stored):
            field, error = self.current, "Текущий пароль введён неверно."
        elif self.setting_password and not password.strip():
            field, error = self.password, "Введите новый пароль."
        elif self.setting_password and password != self.confirmation.text():
            field, error = self.confirmation, "Пароли не совпадают."
        elif not self.setting_password and not config.check_password(password, self.stored):
            field, error = self.password, "Неверный пароль."
        else:
            super().accept()
            return
        self.error.setText(error)
        self.error.show()
        field.setFocus()
        field.selectAll()


def _request_password(parent: QWidget | None, stored: str, change: bool = False) -> str | None:
    dialog = _PasswordDialog(parent, stored, change=change)
    try:
        if dialog.exec() == QDialog.Accepted:
            return dialog.password.text()
        return None
    finally:
        dialog.deleteLater()


def ask_teacher_access(parent: QWidget | None = None) -> bool:
    """Запросить пароль преподавателя или создать его при первом входе."""
    try:
        settings = config.load_settings()
        password = _request_password(parent, settings.teacher_password)
        if password is None:
            return False
        if not settings.teacher_password:
            settings.teacher_password = config.hash_password(password)
            config.save_settings(settings)
    except (OSError, ValueError, TypeError) as exc:
        QMessageBox.critical(parent, APP_NAME, f"Не удалось открыть режим преподавателя.\n{exc}")
        return False
    return True


class _NetworkSignals(QObject):
    finished = Signal(object, object)

    def __init__(self) -> None:
        super().__init__()
        self.window_closed = Event()


class _NetworkJob(QRunnable):
    def __init__(self, operation: Callable[[Settings], object], settings: Settings) -> None:
        super().__init__()
        self.operation = operation
        self.settings = settings
        self.signals = _NetworkSignals()

    def run(self) -> None:
        result, error = None, None
        try:
            result = self.operation(self.settings)
        except (mailer.MailError, telegram.TgError) as exc:
            error = str(exc)
        except Exception:
            error = "Не удалось выполнить сетевую операцию."
        if not self.signals.window_closed.is_set():
            self.signals.finished.emit(result, error)


class TeacherWindow(QMainWindow):
    """Окно преподавателя. Сигнал closed испускается при закрытии."""

    closed = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle(f"{APP_NAME} — Режим преподавателя[*]")
        self.resize(1000, 670)
        self.tasks = config.load_tasks()
        self.settings = config.load_settings()
        self._tasks_dirty = False
        self._settings_dirty = False
        self._custom_timings: set[int] = set()
        self._network_signals: _NetworkSignals | None = None
        self._network_success: Callable | None = None
        self._network_feedback: QLabel | None = None

        from .brand import brand_bar

        central = QWidget()
        central.setObjectName("page")
        outer = QVBoxLayout(central)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        outer.addWidget(brand_bar("Режим преподавателя"))
        page = QWidget()
        page.setObjectName("page")
        outer.addWidget(page, 1)
        self.setCentralWidget(central)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(24, 20, 24, 16)
        layout.setSpacing(12)
        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_tasks_tab(), "Задания")
        self.tabs.addTab(self._build_settings_tab(), "Отправка и настройки")
        self.tabs.addTab(GuideTab(), "Гайд")
        layout.addWidget(self.tabs, 1)

        footer = QHBoxLayout()
        self.status = _label("", "muted")
        footer.addWidget(self.status, 1)
        self.build_button = _button("Создать exe для студентов", self._build_student_exe)
        footer.addWidget(self.build_button)
        self.save_button = _button("Сохранить", self._save, "primary")
        footer.addWidget(self.save_button)
        layout.addLayout(footer)
        QShortcut(QKeySequence.Save, self).activated.connect(self._save)

        self._load_task_set(self.tasks)
        self._update_modified()

    def _build_tasks_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        title_form = QFormLayout()
        self.test_title = QLineEdit()
        title_form.addRow("Название теста", self.test_title)
        layout.addLayout(title_form)

        splitter = QSplitter(Qt.Horizontal)
        splitter.setChildrenCollapsible(False)
        layout.addWidget(splitter, 1)

        left, left_layout = _card()
        left_layout.addWidget(_label("Список заданий", "h2"))
        self.task_list = QListWidget()
        self.task_list.setWordWrap(True)
        self.task_list.setResizeMode(QListWidget.ResizeMode.Adjust)
        self.task_list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        left_layout.addWidget(self.task_list, 1)
        actions = QGridLayout()
        self.add_button = _button("Добавить", self._add_task)
        self.duplicate_button = _button("Дублировать", self._duplicate_task)
        self.delete_button = _button("Удалить", self._delete_task, "danger")
        self.up_button = _button("Вверх", lambda: self._move_task(-1))
        self.down_button = _button("Вниз", lambda: self._move_task(1))
        actions.addWidget(self.add_button, 0, 0)
        actions.addWidget(self.duplicate_button, 0, 1)
        actions.addWidget(self.up_button, 1, 0)
        actions.addWidget(self.down_button, 1, 1)
        actions.addWidget(self.delete_button, 2, 0)
        left_layout.addLayout(actions)
        splitter.addWidget(left)

        self.task_editor, editor = _card()
        editor.addWidget(_label("Выбранное задание", "h2"))
        form = QFormLayout()
        self.task_title = QLineEdit()
        self.task_type = QComboBox()
        self.task_type.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.task_type.setMinimumContentsLength(13)
        for code, (label, _, _) in TASK_TYPES.items():
            self.task_type.addItem(label, code)
        self.task_instruction = QLineEdit()
        self.prep_seconds = _spinbox(0, 600)
        self.max_seconds = _spinbox(0, 3600, "Без лимита")
        form.addRow("Название", self.task_title)
        form.addRow("Тип", self.task_type)
        form.addRow("Инструкция", self.task_instruction)
        form.addRow("Подготовка, сек.", self.prep_seconds)
        form.addRow("Лимит записи, сек.", self.max_seconds)
        editor.addLayout(form)

        self.task_content = QPlainTextEdit()
        content_label = _label("Текст задания")
        content_label.setBuddy(self.task_content)
        editor.addWidget(content_label)
        editor.addWidget(self.task_content, 1)
        self.content_hint = _label("Каждое предложение с новой строки", "muted")
        editor.addWidget(self.content_hint)
        self.audio_file_row = QWidget()
        audio_layout = QHBoxLayout(self.audio_file_row)
        audio_layout.setContentsMargins(0, 0, 0, 0)
        audio_layout.addWidget(_button("Загрузить аудио…", self._choose_audio))
        self.audio_name = _label("", "muted")
        audio_layout.addWidget(self.audio_name, 1)
        editor.addWidget(self.audio_file_row)
        self.options_edit = QPlainTextEdit()
        self.options_edit.setPlaceholderText("Варианты ответа, по одному на строку")
        self.options_edit.setAccessibleName("Варианты ответа")
        self.options_edit.setMaximumHeight(110)
        self.options_edit.textChanged.connect(self._edit_options)
        editor.addWidget(self.options_edit)
        editor.addWidget(_button("Предпросмотр", self._preview), alignment=Qt.AlignRight)
        splitter.addWidget(self.task_editor)
        splitter.setStretchFactor(0, 1)
        splitter.setStretchFactor(1, 2)

        files = QHBoxLayout()
        files.addWidget(_button("Импорт JSON", self._import_tasks))
        files.addWidget(_button("Экспорт JSON", self._export_tasks))
        files.addStretch()
        layout.addLayout(files)

        self.test_title.textChanged.connect(self._set_test_title)
        self.task_list.currentRowChanged.connect(self._select_task)
        self.task_type.currentIndexChanged.connect(self._set_task_type)
        self.task_title.textChanged.connect(lambda value: self._edit_task("title", value))
        self.task_instruction.textChanged.connect(lambda value: self._edit_task("instruction", value))
        self.task_content.textChanged.connect(
            lambda: self._edit_task("content", self.task_content.toPlainText()))
        self.prep_seconds.valueChanged.connect(lambda value: self._edit_time("prep_seconds", value))
        self.max_seconds.valueChanged.connect(lambda value: self._edit_time("max_seconds", value))
        return page

    def _build_settings_tab(self) -> QScrollArea:
        area = QScrollArea()
        area.setWidgetResizable(True)
        page = QWidget()
        page.setObjectName("page")
        area.setWidget(page)
        layout = QVBoxLayout(page)
        layout.setSpacing(10)

        settings = self.settings
        delivery_card, delivery_layout = _card()
        delivery_layout.addWidget(_label("Куда отправлять записи", "h2"))
        delivery_options = QHBoxLayout()
        self.telegram_delivery = QRadioButton("Telegram (рекомендуется)")
        self.email_delivery = QRadioButton("Почта")
        delivery_options.addWidget(self.telegram_delivery)
        delivery_options.addWidget(self.email_delivery)
        self.apps_delivery = QRadioButton("Google Apps Script")
        delivery_options.addWidget(self.apps_delivery)
        delivery_options.addStretch()
        delivery_layout.addLayout(delivery_options)
        layout.addWidget(delivery_card)

        self.telegram_card = self._build_telegram_card()
        self.mail_card = self._build_mail_card()
        layout.addWidget(self.telegram_card)
        layout.addWidget(self.mail_card)
        self.apps_card, apps_layout = _card()
        apps_layout.addWidget(_label("Google Apps Script", "h2"))
        apps_layout.addWidget(_label("Работы отправляются на адрес, указанный в скрипте."))
        apps_form = QFormLayout()
        self.apps_url = QLineEdit(settings.apps_script_url)
        self.apps_url.setPlaceholderText("https://script.google.com/macros/s/…/exec")
        self.apps_token = _password_field(config.deobfuscate(settings.apps_script_token))
        apps_form.addRow("Ссылка веб-приложения", self.apps_url)
        apps_form.addRow("UPLOAD_TOKEN", self.apps_token)
        apps_layout.addLayout(apps_form)
        self.apps_test_button = _button("Отправить пробное письмо", self._test_apps_script)
        apps_layout.addWidget(self.apps_test_button)
        layout.addWidget(self.apps_card)
        use_apps = settings.delivery == config.DELIVERY_APPS_SCRIPT
        self.apps_delivery.setChecked(use_apps)
        self.apps_card.setVisible(use_apps)
        self.apps_delivery.toggled.connect(self.apps_card.setVisible)
        self.apps_delivery.toggled.connect(self._settings_changed)
        self.apps_url.textChanged.connect(self._settings_changed)
        self.apps_token.textChanged.connect(self._settings_changed)
        use_telegram = settings.delivery == DELIVERY_TELEGRAM
        self.telegram_delivery.setChecked(use_telegram)
        self.email_delivery.setChecked(not use_telegram and not use_apps)
        self.telegram_card.setVisible(use_telegram)
        self.mail_card.setVisible(not use_telegram and not use_apps)
        self.telegram_delivery.toggled.connect(self.telegram_card.setVisible)
        self.email_delivery.toggled.connect(self.mail_card.setVisible)
        self.telegram_delivery.toggled.connect(self._settings_changed)
        self.email_delivery.toggled.connect(self._settings_changed)

        recording_card, recording_layout = _card()
        recording_layout.addWidget(_label("Запись", "h2"))
        recording_form = QFormLayout()
        self.allow_rerecord = QCheckBox("Разрешить перезапись")
        self.allow_rerecord.setChecked(settings.allow_rerecord)
        self.max_attempts = _spinbox(0, 2_147_483_647, "Без ограничений")
        self.max_attempts.setValue(settings.max_attempts)
        self.max_attempts.setEnabled(settings.allow_rerecord)
        self.bitrate = QComboBox()
        for value in (48, 64, 96, 128):
            self.bitrate.addItem(f"{value} кбит/с", value)
        bitrate_index = self.bitrate.findData(settings.bitrate)
        self.bitrate.setCurrentIndex(bitrate_index if bitrate_index >= 0 else self.bitrate.findData(64))
        recording_form.addRow(self.allow_rerecord)
        self.test_attempt_limit = _spinbox(0, 999, "Без ограничений")
        self.test_attempt_limit.setValue(settings.test_attempt_limit)
        self.test_attempt_limit.setToolTip(
            "Попытка расходуется при начале теста. Лимит действует на одну студенческую сборку "
            "в одном профиле Windows.")
        recording_form.addRow("Попыток пройти тест", self.test_attempt_limit)
        recording_form.addRow("Макс. попыток на задание", self.max_attempts)
        recording_form.addRow("Битрейт MP3", self.bitrate)
        self.cleanup_after_send = QCheckBox("Удалять локальные ответы после успешной отправки")
        self.cleanup_after_send.setChecked(settings.cleanup_after_send)
        self.cleanup_after_send.setToolTip("Студент не сможет восстановить локальную копию отправленных ответов.")
        recording_form.addRow(self.cleanup_after_send)
        recording_layout.addLayout(recording_form)
        layout.addWidget(recording_card)
        layout.addWidget(_button("Сменить пароль преподавателя", self._change_password),
                         alignment=Qt.AlignLeft)
        layout.addStretch()

        self.allow_rerecord.toggled.connect(self.max_attempts.setEnabled)
        self.allow_rerecord.toggled.connect(self._settings_changed)
        self.max_attempts.valueChanged.connect(self._settings_changed)
        self.test_attempt_limit.valueChanged.connect(self._settings_changed)
        self.cleanup_after_send.toggled.connect(self._settings_changed)
        self.bitrate.currentIndexChanged.connect(self._settings_changed)
        return area

    def _build_telegram_card(self) -> QFrame:
        card, layout = _card()
        layout.addWidget(_label("Telegram", "h2"))
        layout.addWidget(_label(
            "1. Откройте @BotFather в Telegram, отправьте /newbot и получите ключ.\n"
            "2. Создайте группу и включите «Темы» в её настройках.\n"
            "3. Добавьте бота и назначьте его администратором с правом «Управление темами».\n"
            "4. Напишите в группе команду /start.\n"
            "5. Нажмите «Найти группу», впишите учебные группы и нажмите «Создать темы».\n"
            "6. После этого снимите с бота права администратора — писать в темы он сможет и так.\n"
            "Подробно — в файле TELEGRAM.md рядом с программой.", "muted"))

        self.tg_token = _password_field(self.settings.token_plain())
        token_row = QHBoxLayout()
        token_row.addWidget(self.tg_token, 1)
        self.show_token_button = _button("Показать", self._toggle_tg_token)
        self.show_token_button.setCheckable(True)
        token_row.addWidget(self.show_token_button)
        self.check_bot_button = _button("Проверить бота", self._check_bot)
        token_row.addWidget(self.check_bot_button)
        form = QFormLayout()
        form.addRow("Ключ бота", token_row)
        form.labelForField(token_row).setBuddy(self.tg_token)
        self.tg_bot_status = _label("", "muted")
        form.addRow("", self.tg_bot_status)
        layout.addLayout(form)

        self.tg_chat_id = self.settings.tg_chat_id
        self.tg_chat_title = self.settings.tg_chat_title
        self.tg_topics = dict(self.settings.tg_topics)
        self.find_chat_button = _button("Найти группу", self._find_tg_chat)
        layout.addWidget(self.find_chat_button, alignment=Qt.AlignLeft)
        self.tg_chat_status = _label("", "muted")
        layout.addWidget(self.tg_chat_status)
        self.tg_chat_feedback = _label("", "muted")
        layout.addWidget(self.tg_chat_feedback)
        self._show_tg_chat()

        self.tg_groups = QPlainTextEdit("\n".join(self.settings.groups))
        self.tg_groups.setPlaceholderText("По одной группе в строке")
        self.tg_groups.setFixedHeight(100)
        groups_label = _label("Учебные группы")
        groups_label.setBuddy(self.tg_groups)
        self.tg_topic_list = QListWidget()
        self.tg_topic_list.setAccessibleName("Созданные темы")
        self.tg_topic_list.setFixedHeight(100)
        self._show_tg_topics()
        groups = QGridLayout()
        groups.addWidget(groups_label, 0, 0)
        groups.addWidget(_label("Созданные темы"), 0, 1)
        groups.addWidget(self.tg_groups, 1, 0)
        groups.addWidget(self.tg_topic_list, 1, 1)
        groups.setColumnStretch(0, 1)
        groups.setColumnStretch(1, 1)
        layout.addLayout(groups)

        actions = QHBoxLayout()
        self.create_topics_button = _button("Создать темы", self._create_tg_topics)
        self.send_test_message_button = _button("Отправить пробное сообщение", self._send_tg_test)
        self.delete_topic_button = _button("Удалить тему…", self._delete_tg_topic)
        self.delete_topic_button.setEnabled(False)
        self.delete_topic_button.setToolTip("Выберите тему в списке «Созданные темы»")
        actions.addWidget(self.create_topics_button)
        actions.addWidget(self.send_test_message_button)
        actions.addStretch()
        actions.addWidget(self.delete_topic_button)
        layout.addLayout(actions)
        self.tg_topic_list.itemSelectionChanged.connect(self._update_delete_topic_button)
        self.tg_feedback = _label("", "muted")
        layout.addWidget(self.tg_feedback)

        self.tg_token.textChanged.connect(self._tg_token_changed)
        self.tg_groups.textChanged.connect(self.tg_feedback.clear)
        self.tg_groups.textChanged.connect(self._settings_changed)
        return card

    def _build_mail_card(self) -> QFrame:
        settings = self.settings
        mail_card, mail_layout = _card()
        mail_layout.addWidget(_label("Почта", "h2"))
        form = QFormLayout()
        self.teacher_email = QLineEdit(settings.teacher_email)
        self.smtp_host = QLineEdit(settings.smtp_host)
        self.smtp_port = _spinbox(1, 65535)
        self.smtp_port.setValue(settings.smtp_port)
        self.smtp_user = QLineEdit(settings.smtp_user)
        self.smtp_password = _password_field(config.deobfuscate(settings.smtp_password))
        self.smtp_preset = QComboBox()
        self.smtp_preset.addItems([*SMTP_PRESETS, "Другой"])
        self._sync_smtp_preset()

        server = QHBoxLayout()
        self.smtp_port.setAccessibleName("Порт SMTP")
        server.addWidget(self.smtp_host, 1)
        port_label = _label("Порт")
        port_label.setBuddy(self.smtp_port)
        server.addWidget(port_label)
        server.addWidget(self.smtp_port)
        password = QHBoxLayout()
        password.addWidget(self.smtp_password, 1)
        self.show_password_button = _button("Показать", self._toggle_smtp_password)
        self.show_password_button.setCheckable(True)
        password.addWidget(self.show_password_button)

        form.addRow("Почта преподавателя", self.teacher_email)
        form.addRow("Почтовый сервис", self.smtp_preset)
        form.addRow("SMTP-сервер", server)
        form.labelForField(server).setBuddy(self.smtp_host)
        form.addRow("Логин отправителя", self.smtp_user)
        form.addRow("Пароль приложения", password)
        form.labelForField(password).setBuddy(self.smtp_password)
        mail_layout.addLayout(form)
        mail_layout.addWidget(_label(
            "Для SMTP создайте отдельный пароль приложения в разделе безопасности почты.\n"
            "Яндекс ID → Безопасность → Пароли приложений.\n"
            "Mail.ru → Безопасность → Пароли для внешних приложений.", "muted"))

        subject_form = QFormLayout()
        self.subject_template = QLineEdit(settings.subject_template)
        subject_form.addRow("Шаблон темы письма", self.subject_template)
        subject_form.addRow("", _label("{name} — имя, {group} — группа, "
                                       "{date} — дата, {test} — название теста.", "muted"))
        mail_layout.addLayout(subject_form)

        mail_buttons = QHBoxLayout()
        self.test_connection_button = _button("Проверить вход", self._test_connection)
        self.test_email_button = _button("Отправить пробное письмо", self._send_test_email)
        mail_buttons.addWidget(self.test_connection_button)
        mail_buttons.addWidget(self.test_email_button)
        mail_buttons.addStretch()
        mail_layout.addLayout(mail_buttons)
        self.smtp_preset.activated.connect(self._apply_smtp_preset)
        self.smtp_host.textChanged.connect(self._sync_smtp_preset)
        self.smtp_port.valueChanged.connect(self._sync_smtp_preset)
        for field in (self.teacher_email, self.smtp_host, self.smtp_user,
                      self.smtp_password, self.subject_template):
            field.textChanged.connect(self._settings_changed)
        self.smtp_port.valueChanged.connect(self._settings_changed)
        return mail_card

    def _load_task_set(self, tasks: TaskSet) -> None:
        self.tasks = tasks
        self._custom_timings.clear()
        for task in tasks.tasks:
            defaults = TASK_TYPES.get(task.type)
            if defaults is None or (task.prep_seconds, task.max_seconds) != defaults[1:]:
                self._custom_timings.add(id(task))
        with QSignalBlocker(self.test_title):
            self.test_title.setText(tasks.title)
        self._refresh_task_list(0)

    def _refresh_task_list(self, row: int) -> None:
        with QSignalBlocker(self.task_list):
            self.task_list.clear()
            for index, task in enumerate(self.tasks.tasks):
                self.task_list.addItem(self._task_caption(index, task))
            self.task_list.setCurrentRow(row if self.tasks.tasks else -1)
        self._select_task(self.task_list.currentRow())

    @staticmethod
    def _task_caption(row: int, task: Task) -> str:
        title = task.title.strip() or "Без названия"
        return f"{row + 1}. {title} · {task.type_label}"

    def _selected_task(self) -> Task | None:
        row = self.task_list.currentRow()
        return self.tasks.tasks[row] if row >= 0 else None

    def _select_task(self, row: int) -> None:
        task = self._selected_task()
        self.task_editor.setEnabled(task is not None)
        self.duplicate_button.setEnabled(task is not None)
        self.delete_button.setEnabled(task is not None)
        self.up_button.setEnabled(row > 0)
        self.down_button.setEnabled(0 <= row < len(self.tasks.tasks) - 1)

        with (QSignalBlocker(self.task_title), QSignalBlocker(self.task_type),
              QSignalBlocker(self.task_instruction), QSignalBlocker(self.task_content),
              QSignalBlocker(self.prep_seconds), QSignalBlocker(self.max_seconds)):
            if self.task_type.count() > len(TASK_TYPES):
                self.task_type.removeItem(len(TASK_TYPES))
            type_index = self.task_type.findData(task.type) if task is not None else -1
            if task is not None and type_index < 0:
                self.task_type.addItem(task.type_label, task.type)
                type_index = self.task_type.count() - 1
            self.task_type.setCurrentIndex(type_index)
            self.task_title.setText(task.title if task is not None else "")
            self.task_instruction.setText(task.instruction if task is not None else "")
            self.task_content.setPlainText(task.content if task is not None else "")
            self.prep_seconds.setValue(min(task.prep_seconds, self.prep_seconds.maximum()) if task is not None else 0)
            self.max_seconds.setValue(min(task.max_seconds, self.max_seconds.maximum()) if task is not None else 0)
        with QSignalBlocker(self.options_edit):
            self.options_edit.setPlainText("\n".join(task.options) if task else "")
        self._show_type_fields(task)

    def _show_type_fields(self, task: Task | None) -> None:
        kind = task.type if task else ""
        self.content_hint.setVisible(kind == "sentences")
        self.audio_file_row.setVisible(kind in config.AUDIO_TASK_TYPES)
        self.audio_name.setText(task.audio_name if task and task.audio_name else "MP3 или WAV, до 15 МБ")
        self.audio_name.setTextFormat(Qt.PlainText)
        self.options_edit.setVisible(kind == "choice")
        self.prep_seconds.setEnabled(kind not in config.WRITTEN_TYPES)
        self.max_seconds.setEnabled(kind not in config.WRITTEN_TYPES)

    def _edit_options(self) -> None:
        task = self._selected_task()
        if task is not None:
            task.options = list(dict.fromkeys(line.strip() for line in
                self.options_edit.toPlainText().splitlines() if line.strip()))
            self._tasks_changed()

    def _choose_audio(self) -> None:
        task = self._selected_task()
        if task is None:
            return
        filename, _ = QFileDialog.getOpenFileName(self, "Аудио для задания", "", "Аудио (*.mp3 *.wav)")
        if not filename:
            return
        path = Path(filename)
        try:
            with path.open("rb") as source:
                data = source.read(config.AUDIO_LIMIT + 1)
            if not data or len(data) > config.AUDIO_LIMIT or path.suffix.lower() not in {".mp3", ".wav"}:
                raise ValueError("Выберите непустой MP3 или WAV размером до 15 МБ.")
        except (ValueError, OSError) as exc:
            QMessageBox.warning(self, APP_NAME, str(exc))
            return
        task.audio_data = base64.b64encode(data).decode("ascii")
        task.audio_name = path.name
        self._show_type_fields(task)
        self._tasks_changed()

    def _set_test_title(self, title: str) -> None:
        self.tasks.title = title
        self._tasks_changed()

    def _edit_task(self, field: str, value: str | int) -> None:
        task = self._selected_task()
        if task is None or getattr(task, field) == value:
            return
        setattr(task, field, value)
        if field in ("title", "type"):
            row = self.task_list.currentRow()
            self.task_list.item(row).setText(self._task_caption(row, task))
        self._tasks_changed()

    def _edit_time(self, field: str, value: int) -> None:
        task = self._selected_task()
        if task is not None:
            self._custom_timings.add(id(task))
            self._edit_task(field, value)

    def _set_task_type(self) -> None:
        task = self._selected_task()
        code = self.task_type.currentData()
        if task is None or code is None or code == task.type:
            return
        self._edit_task("type", code)
        if code in TASK_TYPES:
            if self.task_type.count() > len(TASK_TYPES):
                with QSignalBlocker(self.task_type):
                    self.task_type.removeItem(len(TASK_TYPES))
            if id(task) not in self._custom_timings:
                _, task.prep_seconds, task.max_seconds = TASK_TYPES[code]
                with QSignalBlocker(self.prep_seconds), QSignalBlocker(self.max_seconds):
                    self.prep_seconds.setValue(task.prep_seconds)
                    self.max_seconds.setValue(task.max_seconds)
        self._show_type_fields(task)

    def _add_task(self) -> None:
        task = Task()
        _, task.prep_seconds, task.max_seconds = TASK_TYPES[task.type]
        self.tasks.tasks.append(task)
        self._refresh_task_list(len(self.tasks.tasks) - 1)
        self._tasks_changed()
        self.task_title.setFocus()
        self.task_title.selectAll()

    def _duplicate_task(self) -> None:
        task = self._selected_task()
        if task is None:
            return
        row = self.task_list.currentRow() + 1
        copy = replace(task, id=Task().id)
        if id(task) in self._custom_timings:
            self._custom_timings.add(id(copy))
        self.tasks.tasks.insert(row, copy)
        self._refresh_task_list(row)
        self._tasks_changed()

    def _delete_task(self) -> None:
        task = self._selected_task()
        if task is None or not _confirm(self, "Удалить выбранное задание?", "Удалить"):
            return
        row = self.task_list.currentRow()
        self._custom_timings.discard(id(task))
        del self.tasks.tasks[row]
        self._refresh_task_list(min(row, len(self.tasks.tasks) - 1))
        self._tasks_changed()

    def _move_task(self, offset: int) -> None:
        row = self.task_list.currentRow()
        target = row + offset
        if row >= 0 and 0 <= target < len(self.tasks.tasks):
            self.tasks.tasks.insert(target, self.tasks.tasks.pop(row))
            self._refresh_task_list(target)
            self._tasks_changed()

    def _preview(self) -> None:
        task = self._selected_task()
        if task is None:
            return
        from .student import TaskPage

        dialog = QDialog(self)
        dialog.setWindowTitle("Предпросмотр задания")
        dialog.resize(720, 480)
        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(24, 20, 24, 20)
        preview = TaskPage(self.settings)
        preview.load(task, 0, 1)
        preview.set_preview()
        layout.addWidget(preview, 1)
        layout.addWidget(_button("Закрыть", dialog.accept), alignment=Qt.AlignRight)
        dialog.exec()
        preview.abort()
        dialog.deleteLater()

    def _import_tasks(self) -> None:
        filename, _ = QFileDialog.getOpenFileName(self, "Импорт заданий", "", "Наборы JSON (*.json)")
        if not filename:
            return
        try:
            data = json.loads(Path(filename).read_text(encoding="utf-8-sig"))
            if not isinstance(data, dict) or not isinstance(data.get("tasks"), list):
                raise ValueError("В файле должен быть список заданий «tasks».")
            if not isinstance(data.get("title", ""), str):
                raise ValueError("Название теста должно быть строкой.")
            for number, item in enumerate(data["tasks"], 1):
                if not isinstance(item, dict) or any(
                    not isinstance(item.get(field, ""), str)
                    for field in ("title", "type", "instruction", "content", "id")
                ):
                    raise ValueError(f"Неверный формат задания № {number}.")
            try:
                tasks = TaskSet.from_dict(data)
            except (TypeError, ValueError, OverflowError) as exc:
                raise ValueError("Проверьте время подготовки и лимиты записи в заданиях.") from exc
            for number, task in enumerate(tasks.tasks, 1):
                if task.prep_seconds > self.prep_seconds.maximum() or task.max_seconds > self.max_seconds.maximum():
                    raise ValueError(f"Неверный лимит времени в задании № {number}. "
                                     "Допустимо до 600 сек подготовки и до 3600 сек записи.")
        except json.JSONDecodeError as exc:
            error = f"Некорректный JSON. Строка {exc.lineno}, столбец {exc.colno}."
        except UnicodeError:
            error = "Откройте файл JSON в кодировке UTF-8."
        except OSError:
            error = "Не удалось прочитать файл. Проверьте, доступен ли он."
        except ValueError as exc:
            error = str(exc)
        else:
            if self._tasks_dirty and not _confirm(
                    self, "Заменить текущий набор и потерять несохранённые изменения?", "Заменить"):
                return
            self._load_task_set(tasks)
            self._tasks_changed()
            self.status.setText("Набор импортирован. Сохраните его, чтобы применить изменения.")
            return
        QMessageBox.warning(self, APP_NAME, f"Не удалось импортировать набор заданий.\n{error}")

    def _export_tasks(self) -> None:
        filename, _ = QFileDialog.getSaveFileName(self, "Экспорт заданий", "tasks.json", "Наборы JSON (*.json)")
        if not filename:
            return
        if not filename.lower().endswith(".json"):
            filename += ".json"
            if Path(filename).exists() and not _confirm(self, "Заменить существующий файл?", "Заменить"):
                return
        data = json.dumps(self.tasks.to_dict(), ensure_ascii=False, indent=2).encode("utf-8")
        file = QSaveFile(filename)
        if not file.open(QIODevice.WriteOnly) or file.write(data) != len(data) or not file.commit():
            QMessageBox.warning(self, APP_NAME, f"Не удалось экспортировать набор заданий.\n{file.errorString()}")
            return
        self.status.setText("Набор заданий экспортирован.")

    def _sync_smtp_preset(self) -> None:
        address = self.smtp_host.text().strip().lower(), self.smtp_port.value()
        preset = next((name for name, value in SMTP_PRESETS.items() if value == address), "Другой")
        self.smtp_preset.setCurrentText(preset)

    def _apply_smtp_preset(self) -> None:
        preset = SMTP_PRESETS.get(self.smtp_preset.currentText())
        if preset is not None:
            host, port = preset
            self.smtp_host.setText(host)
            self.smtp_port.setValue(port)

    def _toggle_smtp_password(self, visible: bool) -> None:
        self.smtp_password.setEchoMode(QLineEdit.Normal if visible else QLineEdit.Password)
        self.show_password_button.setText("Скрыть" if visible else "Показать")

    def _toggle_tg_token(self, visible: bool) -> None:
        self.tg_token.setEchoMode(QLineEdit.Normal if visible else QLineEdit.Password)
        self.show_token_button.setText("Скрыть" if visible else "Показать")

    def _tg_token_changed(self) -> None:
        self.tg_bot_status.clear()
        self.tg_chat_feedback.clear()
        self.tg_feedback.clear()
        self._show_tg_chat()
        self._settings_changed()

    def _show_tg_chat(self, details: dict | None = None) -> None:
        if not self.tg_chat_id:
            self.tg_chat_status.setText("Группа Telegram не выбрана.")
            return
        title = self.tg_chat_title or str(self.tg_chat_id)
        lines = [f"Группа Telegram — {title}"]
        if details is not None:
            checks = (
                ("is_forum", "Темы включены", "Включите «Темы» в настройках группы."),
                ("is_admin", "Бот — администратор", "Назначьте бота администратором группы."),
                ("can_manage_topics", "Может управлять темами", "Дайте боту право «Управление темами»."),
            )
            for key, label, hint in checks:
                lines.append(f"✅ {label}" if details[key] else f"⚠ {label} — {hint}")
        self.tg_chat_status.setText("\n".join(lines))

    def _show_tg_topics(self) -> None:
        self.tg_topic_list.clear()
        self.tg_topic_list.addItems(list(self.tg_topics))
        if hasattr(self, "delete_topic_button"):
            self._update_delete_topic_button()

    def _update_delete_topic_button(self) -> None:
        busy = self._network_signals is not None
        self.delete_topic_button.setEnabled(
            not busy and bool(self.tg_topic_list.selectedItems()))

    def _delete_tg_topic(self) -> None:
        items = self.tg_topic_list.selectedItems()
        if not items:
            return
        name = items[0].text()
        thread_id = self.tg_topics.get(name)
        choice = self._ask_topic_action(name)
        if choice == "forget":
            self._forget_tg_topic(name, "Тема убрана из программы, в Telegram она осталась.")
        elif choice == "telegram" and thread_id is not None:
            if not _confirm(self, f"Точно удалить тему «{name}» и все записи в ней из "
                                  "Telegram? Это нельзя отменить.", "Удалить навсегда"):
                return
            self._start_telegram_job(
                lambda settings: telegram.delete_topic(settings.token_plain(),
                                                       settings.tg_chat_id, thread_id),
                lambda existed: self._forget_tg_topic(
                    name, f"Тема «{name}» удалена в Telegram." if existed
                    else f"Темы «{name}» в Telegram уже не было — убрана из программы."),
                self.tg_feedback, require_chat=True,
            )

    def _ask_topic_action(self, name: str) -> str | None:
        """'telegram' — удалить в Telegram, 'forget' — только из программы, None — отмена."""
        box = QMessageBox(QMessageBox.Warning, APP_NAME,
                          f"Что сделать с темой «{name}»?", parent=self)
        box.setInformativeText(
            "«Удалить в Telegram» — бот удалит тему ВМЕСТЕ СО ВСЕМИ ЗАПИСЯМИ студентов в ней. "
            "Вернуть их будет нельзя.\n\n"
            "«Только из программы» — тема и записи останутся в Telegram, а группа пропадёт из "
            "списка у студентов.\n\n"
            "В обоих случаях потом пересоздайте exe для студентов.")
        delete_tg = box.addButton("Удалить в Telegram", QMessageBox.DestructiveRole)
        forget = box.addButton("Только из программы", QMessageBox.ActionRole)
        cancel = box.addButton("Отмена", QMessageBox.RejectRole)
        box.setDefaultButton(cancel)
        box.setEscapeButton(cancel)
        box.exec()
        choice = box.clickedButton()
        box.deleteLater()
        if choice is delete_tg:
            return "telegram"
        if choice is forget:
            return "forget"
        return None

    def _forget_tg_topic(self, name: str, message: str) -> None:
        """Убрать тему из настроек и группу — из списка учебных групп."""
        self.tg_topics.pop(name, None)
        groups = [g for g in self._groups_from_form() if g != name]
        self.tg_groups.setPlainText("\n".join(groups))
        self._show_tg_topics()
        self._settings_changed()
        self.tg_feedback.setText(message + " Нажмите «Сохранить».")

    def _groups_from_form(self) -> list[str]:
        names = self.tg_groups.toPlainText().splitlines()
        return list(dict.fromkeys(name for name in map(str.strip, names) if name))

    def _settings_from_form(self) -> Settings:
        delivery = DELIVERY_EMAIL
        if self.telegram_delivery.isChecked():
            delivery = DELIVERY_TELEGRAM
        elif self.apps_delivery.isChecked():
            delivery = config.DELIVERY_APPS_SCRIPT
        return replace(
            self.settings,
            delivery=delivery,
            apps_script_url=self.apps_url.text().strip(),
            apps_script_token=config.obfuscate(self.apps_token.text().strip()),
            tg_token=config.obfuscate(self.tg_token.text().strip()),
            tg_chat_id=self.tg_chat_id,
            tg_chat_title=self.tg_chat_title,
            groups=self._groups_from_form(),
            tg_topics=dict(self.tg_topics),
            teacher_email=self.teacher_email.text().strip(),
            smtp_host=self.smtp_host.text().strip(),
            smtp_port=self.smtp_port.value(),
            smtp_user=self.smtp_user.text().strip(),
            smtp_password=config.obfuscate(self.smtp_password.text()),
            subject_template=self.subject_template.text(),
            allow_rerecord=self.allow_rerecord.isChecked(),
            max_attempts=self.max_attempts.value(),
            test_attempt_limit=self.test_attempt_limit.value(),
            cleanup_after_send=self.cleanup_after_send.isChecked(),
            bitrate=self.bitrate.currentData(),
        )

    def _test_apps_script(self) -> None:
        self._start_mail_job(mailer.send_test_apps_script, "Google принял пробное письмо. Проверьте почту получателя.")

    def _test_connection(self) -> None:
        self._start_mail_job(mailer.test_connection, "Вход в ящик отправителя выполнен.")

    def _send_test_email(self) -> None:
        self._start_mail_job(mailer.send_test_email, "Пробное письмо отправлено преподавателю.")

    def _start_mail_job(self, operation: Callable[[Settings], None], success_message: str) -> None:
        self._start_network_job(
            operation, lambda _: QMessageBox.information(self, APP_NAME, success_message),
            "Выполняется проверка почты…",
        )

    def _check_bot(self) -> None:
        self._start_telegram_job(
            lambda settings: telegram.bot_info(settings.token_plain()),
            lambda bot: self.tg_bot_status.setText(f"Бот @{bot['username']} подключён"),
            self.tg_bot_status,
        )

    def _find_tg_chat(self) -> None:
        self._start_telegram_job(
            lambda settings: telegram.find_chats(settings.token_plain()),
            self._select_tg_chat, self.tg_chat_feedback,
        )

    def _select_tg_chat(self, chats: list[dict]) -> None:
        if not chats:
            self.tg_chat_feedback.setText("Напишите что-нибудь в группе, где есть бот, и нажмите ещё раз")
            return
        chat = chats[0]
        if len(chats) > 1:
            options = [f"{item['title'] or 'Без названия'} ({item['id']})" for item in chats]
            choice, accepted = QInputDialog.getItem(
                self, "Группа Telegram", "Выберите группу", options, 0, False)
            if not accepted:
                return
            chat = chats[options.index(choice)]
        chat_id = chat["id"]
        self._start_telegram_job(
            lambda settings: telegram.check_chat(settings.token_plain(), chat_id),
            lambda details: self._set_tg_chat(chat_id, chat["title"], details),
            self.tg_chat_feedback,
        )

    def _set_tg_chat(self, chat_id: int, fallback_title: str, details: dict) -> None:
        title = details["title"] or fallback_title
        changed = (chat_id, title) != (self.tg_chat_id, self.tg_chat_title)
        if chat_id != self.tg_chat_id:
            self.tg_topics.clear()
            self._show_tg_topics()
            self.tg_feedback.clear()
        self.tg_chat_id, self.tg_chat_title = chat_id, title
        self._show_tg_chat(details)
        if changed:
            self._settings_changed()

    def _create_tg_topics(self) -> None:
        if not self._groups_from_form():
            self.tg_feedback.setText("Введите хотя бы одну учебную группу.")
            return
        def create(settings: Settings) -> tuple[dict[str, int], str | None]:
            try:
                return telegram.create_topics(settings.token_plain(), settings.tg_chat_id,
                                              settings.groups, settings.tg_topics), None
            except telegram.TgError as exc:
                partial = getattr(exc, "partial", None)
                if partial is None:
                    raise
                return partial, str(exc)   # часть тем создана — их id сохраняем

        self._start_telegram_job(create, self._set_tg_topics, self.tg_feedback,
                                 require_chat=True)

    def _set_tg_topics(self, result: tuple[dict[str, int], str | None]) -> None:
        topics, error = result
        created = len(topics.keys() - self.tg_topics.keys())
        if topics != self.tg_topics:
            self.tg_topics = topics
            self._show_tg_topics()
            self._settings_changed()
        text = f"Создано тем: {created}"
        if error:
            text += f". Остальные не созданы: {error} Исправьте и нажмите ещё раз."
        self.tg_feedback.setText(text)

    def _send_tg_test(self) -> None:
        self._start_telegram_job(
            lambda settings: telegram.send_test(settings.token_plain(), settings.tg_chat_id, settings.tg_topics),
            lambda _: self.tg_feedback.setText("Пробное сообщение отправлено."),
            self.tg_feedback, require_chat=True,
        )

    def _start_telegram_job(self, operation: Callable[[Settings], object], on_success: Callable,
                            feedback: QLabel, require_chat: bool = False) -> None:
        if not self.tg_token.text().strip():
            feedback.setText("Введите ключ бота.")
            return
        if require_chat and not self.tg_chat_id:
            feedback.setText("Сначала нажмите «Найти группу».")
            return
        self._start_network_job(operation, on_success, "Выполняется запрос к Telegram…", feedback)

    def _start_network_job(self, operation: Callable[[Settings], object], on_success: Callable,
                           progress: str, feedback: QLabel | None = None) -> None:
        if self._network_signals is not None:
            return
        job = _NetworkJob(operation, self._settings_from_form())
        self._network_signals = job.signals
        self._network_success = on_success
        self._network_feedback = feedback
        self._network_signals.finished.connect(self._network_finished, Qt.QueuedConnection)
        if feedback is not None:
            feedback.clear()
        self._set_network_busy(True)
        self.status.setText(progress)
        QThreadPool.globalInstance().start(job)

    @Slot(object, object)
    def _network_finished(self, result: object, error: str | None) -> None:
        if self._network_signals is None or self.sender() is not self._network_signals:
            return
        on_success, feedback = self._network_success, self._network_feedback
        self._reset_network_job()
        if error is None:
            on_success(result)
        elif feedback is not None:
            feedback.setText(error)
        else:
            QMessageBox.warning(self, APP_NAME, error)

    def _set_network_busy(self, busy: bool) -> None:
        for button in (self.test_connection_button, self.test_email_button, self.check_bot_button,
                       self.find_chat_button, self.create_topics_button, self.send_test_message_button,
                       self.build_button, self.apps_test_button):
            button.setEnabled(not busy)
        self.delete_topic_button.setEnabled(not busy and bool(self.tg_topic_list.selectedItems()))
        self.tg_token.setReadOnly(busy)
        self.tg_groups.setReadOnly(busy)
        if busy:
            self.setCursor(Qt.WaitCursor)
        else:
            self.unsetCursor()

    def _reset_network_job(self) -> None:
        self._network_signals = None
        self._network_success = None
        self._network_feedback = None
        self._set_network_busy(False)
        self.status.clear()

    def _change_password(self) -> None:
        try:
            settings = config.load_settings()
            password = _request_password(self, settings.teacher_password, change=True)
            if password is None:
                return
            settings.teacher_password = config.hash_password(password)
            config.save_settings(settings)
        except (OSError, ValueError, TypeError) as exc:
            QMessageBox.critical(self, APP_NAME, f"Не удалось сменить пароль.\n{exc}")
            return
        self.settings.teacher_password = settings.teacher_password
        self.status.setText("Пароль преподавателя изменён.")

    def _tasks_changed(self) -> None:
        self._tasks_dirty = True
        self._update_modified()

    def _settings_changed(self) -> None:
        self._settings_dirty = True
        self._update_modified()

    def _update_modified(self) -> None:
        modified = self._tasks_dirty or self._settings_dirty
        self.setWindowModified(modified)
        self.save_button.setEnabled(modified)
        if self._network_signals is None:
            self.status.clear()

    def _save(self) -> bool:
        try:
            if self._tasks_dirty:
                config.save_tasks(self.tasks)
                self._tasks_dirty = False
            if self._settings_dirty:
                settings = self._settings_from_form()
                settings.teacher_password = config.load_settings().teacher_password
                config.save_settings(settings)
                self.settings = settings
                self._settings_dirty = False
        except (OSError, ValueError, TypeError) as exc:
            self._update_modified()
            QMessageBox.critical(self, APP_NAME, f"Не удалось сохранить изменения.\n{exc}")
            return False
        self._update_modified()
        self.status.setText("Изменения сохранены.")
        return True

    def _build_student_exe(self) -> None:
        """Собрать exe для студентов с заданиями и настройками отправки."""
        for task in self.tasks.tasks:
            error = task.validation_error()
            if error:
                QMessageBox.warning(self, APP_NAME, f"{task.title} — {error}")
                return
        if self.isWindowModified():
            if not _confirm(self, "Сначала нужно сохранить изменения. Сохранить?", "Сохранить"):
                return
            if not self._save():
                return
        if not self.tasks.tasks:
            QMessageBox.warning(self, APP_NAME, "В тесте нет ни одного задания.")
            return
        settings = config.load_settings()
        use_telegram = settings.delivery == DELIVERY_TELEGRAM
        missing_topics = use_telegram and any(group not in settings.tg_topics for group in settings.groups)
        if not settings.mail_ready:
            message = ("Отправка не настроена: записи студентов не будут отправляться, "
                       "студентам придётся пересылать файлы вручную.")
            if missing_topics:
                message += " После подключения группы сначала нажмите «Создать темы»."
            if not _confirm(self, message + " Всё равно создать?", "Создать"):
                return
        else:
            if missing_topics and not _confirm(
                    self, "Сначала нажмите «Создать темы». Если продолжить сейчас, записи групп "
                          "без тем пойдут в общий чат Telegram.\n\nВсё равно создать файл?", "Создать"):
                return
            if use_telegram:
                secret_warning = (
                    "Ключ бота будет встроен в файл для студентов. Опытный пользователь может его достать. "
                    "Если ключ утечёт — в @BotFather командой /revoke выпустите новый и пересоздайте файл."
                )
            elif settings.delivery == config.DELIVERY_APPS_SCRIPT:
                secret_warning = (
                    "Код доступа к приёмнику будет встроен в учебный файл. "
                    "Если потребуется его заменить, обновите UPLOAD_TOKEN и пересоздайте учебный файл."
                )
            else:
                secret_warning = (
                    "Пароль приложения ящика-отправителя будет встроен в файл для студентов. "
                    "Опытный пользователь может его достать, поэтому ящик должен быть "
                    "отдельным, только для программы, а записи лучше получать на другой адрес. "
                    "Если пароль утечёт — отзовите его в Яндекс ID и пересоздайте файл."
                )
            if not _confirm(self, secret_warning + "\n\nПродолжить?", "Создать"):
                return
        base = config.default_base_exe()
        if base is None:
            QMessageBox.warning(self, APP_NAME, f"Не найден исходный {APP_NAME}.exe. "
                                "Эта функция работает в собранной программе.")
            return
        desktop = Path.home() / "Desktop"
        name = config.safe_filename(f"{APP_NAME} — {self.tasks.title}", 80) + ".exe"
        filename, _ = QFileDialog.getSaveFileName(
            self, "Сохранить exe для студентов", str(desktop / name), "Программа (*.exe)")
        if not filename:
            return
        if not filename.lower().endswith(".exe"):
            filename += ".exe"
        dest = Path(filename)
        if dest.resolve() == base.resolve():
            QMessageBox.warning(self, APP_NAME, "Нельзя перезаписать саму программу. "
                                "Выберите другое имя файла.")
            return
        try:
            QApplication.setOverrideCursor(Qt.WaitCursor)
            config.build_student_exe(dest, self.tasks, settings, base)
        except OSError as exc:
            QMessageBox.critical(self, APP_NAME, f"Не удалось создать файл.\n{exc}")
            return
        finally:
            QApplication.restoreOverrideCursor()
        QMessageBox.information(
            self, APP_NAME,
            f"Готово: {dest.name}\n\nРазошлите этот файл студентам. Задания и настройки отправки "
            "уже внутри, больше ничего прикладывать не нужно.\n\nЕсли поменяете задания или "
            "настройки отправки — создайте файл заново.")
        self.status.setText(f"Создан {dest}")

    def closeEvent(self, event: QCloseEvent) -> None:
        if self.isWindowModified():
            box = QMessageBox(QMessageBox.Question, APP_NAME, "Сохранить изменения?", parent=self)
            save = box.addButton("Сохранить", QMessageBox.AcceptRole)
            discard = box.addButton("Не сохранять", QMessageBox.DestructiveRole)
            cancel = box.addButton("Отмена", QMessageBox.RejectRole)
            box.setDefaultButton(save)
            box.setEscapeButton(cancel)
            box.exec()
            choice = box.clickedButton()
            should_close = choice is discard or (choice is save and self._save())
            box.deleteLater()
            if not should_close:
                event.ignore()
                return
        if self._network_signals is not None:
            self._network_signals.window_closed.set()
            self._reset_network_job()
        event.accept()
        self.closed.emit()


if __name__ == "__main__":
    import sys

    from .style import apply_theme

    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    apply_theme(app)
    if ask_teacher_access():
        window = TeacherWindow()
        window.show()
        sys.exit(app.exec())
