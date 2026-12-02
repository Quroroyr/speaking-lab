"""Окно студента: вход → задания (подготовка, запись, прослушивание) → отправка."""
from __future__ import annotations

import base64
import html
import json
import os
import threading
import uuid
from datetime import datetime
from pathlib import Path

import numpy as np
from PySide6.QtCore import QByteArray, QBuffer, QIODevice, QObject, QSignalBlocker, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QCloseEvent, QKeySequence, QShortcut
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QFrame, QHBoxLayout, QLabel, QLineEdit, QMainWindow, QMessageBox,
    QProgressBar, QPushButton, QSizePolicy, QStackedWidget, QTextBrowser, QVBoxLayout, QWidget,
    QListWidget, QListWidgetItem, QPlainTextEdit,
)

from . import attempts, audio, config, mailer
from .brand import brand_bar
from .config import APP_NAME, Settings, Task, TaskSet
from .style import GREEN_TEXT, DANGER, TEXT


# ---------------------------------------------------------------- помощники

def _label(text: str = "", name: str | None = None, wrap: bool = True) -> QLabel:
    lb = QLabel(text)
    if name:
        lb.setObjectName(name)
    lb.setWordWrap(wrap)
    return lb


def _button(text: str, name: str | None = None) -> QPushButton:
    b = QPushButton(text)
    if name:
        b.setObjectName(name)
    b.setCursor(Qt.PointingHandCursor)
    b.setMinimumHeight(40)
    b.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
    return b


def task_html(task: Task) -> str:
    """Текст задания так, как его видит студент."""
    content = task.content.strip()
    if task.type == "sentences":
        lines = [ln.strip() for ln in content.splitlines() if ln.strip()]
        items = "".join(f"<li style='margin-bottom:10px'>{html.escape(ln)}</li>" for ln in lines)
        return f"<ol style='margin-left:-10px'>{items}</ol>"
    paras = [p.strip() for p in content.split("\n\n") if p.strip()]
    body = "".join(
        f"<p style='line-height:150%'>{html.escape(p).replace(chr(10), '<br>')}</p>"
        for p in paras)
    return body or ("" if task.type in config.AUDIO_TASK_TYPES else "<p><i>Текст задания пуст.</i></p>")


def normalize_student_name(value: str) -> str | None:
    """Проверить формат ФИО, сохраняя регистр и написание имени."""
    parts = value.split()
    if not 2 <= len(parts) <= 5 or len(" ".join(parts)) > 120:
        return None
    for part in parts:
        segments = part.replace("’", "'").replace("‐", "-").split("-")
        pieces = [piece for segment in segments for piece in segment.split("'")]
        if not all(piece.isalpha() for piece in pieces):
            return None
    if sum(char.isalpha() for char in parts[0]) < 2:
        return None
    return " ".join(parts)


def open_folder(path: Path) -> None:
    try:
        os.startfile(str(path))  # type: ignore[attr-defined]
    except Exception:
        pass


class _Bridge(QObject):
    """Сигналы из фоновых потоков в интерфейс."""
    sent = Signal(bool, str)
    pending_done = Signal(int, list)


# ---------------------------------------------------------------- страница входа

class MicrophonePicker(QWidget):
    refreshed = Signal()

    def __init__(self) -> None:
        super().__init__()
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        label = _label("Микрофон")
        self.devices = QComboBox()
        self.devices.setAccessibleName("Микрофон")
        self.devices.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.devices.setMinimumContentsLength(14)
        label.setBuddy(self.devices)
        layout.addWidget(label)
        layout.addWidget(self.devices, 1)
        refresh = _button("Обновить")
        refresh.clicked.connect(self.refresh)
        layout.addWidget(refresh)
        check = _button("Проверить")
        check.clicked.connect(self.check)
        layout.addWidget(check)

    def refresh(self) -> None:
        selected = self.device()
        self.devices.clear()
        self.devices.addItem("По умолчанию (Windows)", None)
        for index, label in audio.microphone_choices():
            self.devices.addItem(label, index)
        self.select(selected)
        self.refreshed.emit()

    def select(self, index: int | None) -> None:
        self.devices.setCurrentIndex(max(0, self.devices.findData(index)))

    def device(self) -> int | None:
        return self.devices.currentData()

    def available(self) -> bool:
        return self.devices.count() > 1 or audio.has_microphone()

    def check(self) -> None:
        recorder = audio.Recorder()
        recorder.device = self.device()
        try:
            recorder.start()
            recorder.stop()
        except (audio.AudioError, OSError) as exc:
            QMessageBox.warning(self, APP_NAME, str(exc))
            return
        QMessageBox.information(self, APP_NAME, "Программа смогла открыть микрофон.")


class LoginPage(QWidget):
    start = Signal(str, str)
    teacher = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("page")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(24, 24, 24, 16)
        outer.addStretch(1)

        card = QFrame()
        card.setObjectName("card")
        card.setMinimumWidth(460)
        card.setMaximumWidth(520)
        lay = QVBoxLayout(card)
        lay.setContentsMargins(32, 28, 32, 28)
        lay.setSpacing(10)

        lay.addWidget(_label(APP_NAME, "h1"))
        self.test_title = _label("", "muted")
        lay.addWidget(self.test_title)
        lay.addSpacing(10)

        lay.addWidget(_label("Фамилия и имя"))
        self.name = QLineEdit()
        self.name.setPlaceholderText("Иванов Иван")
        lay.addWidget(self.name)
        lay.addWidget(_label("Группа"))
        # список групп задаёт преподаватель; если списка нет — студент вводит сам
        self.group = QComboBox()
        self.group.setMinimumHeight(36)
        lay.addWidget(self.group)
        self.microphone = MicrophonePicker()
        self.microphone.refreshed.connect(self._refresh_requirements)
        self.needs_microphone = False
        self.task_count = 0
        lay.addWidget(self.microphone)

        self.info = _label("", "muted")
        lay.addWidget(self.info)
        lay.addSpacing(6)
        self.go = _button("Начать тест", "primary")
        self.go.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        lay.addWidget(self.go)

        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(card)
        row.addStretch(1)
        outer.addLayout(row)
        outer.addStretch(1)

        bottom = QHBoxLayout()
        self.status = _label("", "muted")
        bottom.addWidget(self.status, 1)
        tbtn = QPushButton("Режим преподавателя")
        tbtn.setFlat(True)
        tbtn.setCursor(Qt.PointingHandCursor)
        tbtn.setStyleSheet("color:#6b7385; border:none; background:transparent;"
                           " text-decoration:underline;")
        tbtn.clicked.connect(self.teacher.emit)
        tbtn.setVisible(not config.is_student_build())  # в exe для студентов входа нет
        bottom.addWidget(tbtn)
        outer.addLayout(bottom)

        self.go.clicked.connect(self._go)
        self.name.returnPressed.connect(self.group.setFocus)

    def _setup_groups(self, groups: list[str]) -> None:
        self.group.clear()
        if groups:
            self.group.setEditable(False)
            self.group.addItem("— выберите группу —", "")
            for g in groups:
                self.group.addItem(g, g)
        else:
            self.group.setEditable(True)
            le = self.group.lineEdit()
            le.setPlaceholderText("ИВТ-21")
            if not le.property("go_connected"):   # refresh зовётся много раз
                le.returnPressed.connect(self._go)
                le.setProperty("go_connected", True)

    def group_text(self) -> str:
        if self.group.isEditable():
            return self.group.currentText().strip()
        return (self.group.currentData() or "").strip()

    def refresh(self, ts: TaskSet, settings: Settings) -> None:
        self._setup_groups(settings.groups)
        n = len(ts.tasks)
        self.test_title.setText(f"{ts.title} · заданий: {n}")
        self.task_count = n
        self.needs_microphone = any(t.type not in config.WRITTEN_TYPES for t in ts.tasks)
        self.microphone.setVisible(self.needs_microphone)
        if self.needs_microphone:
            self.microphone.refresh()
        else:
            self._refresh_requirements()
        if not settings.mail_ready:
            self.status.setText("Отправка не настроена: записи сохранятся только на этом компьютере.")
        self.name.setFocus()

    def _refresh_requirements(self) -> None:
        problems = []
        if self.task_count == 0:
            problems.append("В тесте нет заданий. Обратитесь к преподавателю.")
        if self.needs_microphone and not self.microphone.available():
            problems.append("Микрофон не найден. Подключите его и нажмите «Обновить».")
        if problems:
            self.info.setText("\n".join(problems))
            self.info.setStyleSheet("color:#d93838;")
        else:
            self.info.setText("Перед каждым заданием будет время на подготовку, затем "
                              "запись включится сама. Говорите чётко, в тихом месте.")
            self.info.setStyleSheet("")
        self.go.setEnabled(not problems)


    def set_status(self, text: str) -> None:
        self.status.setText(text)

    def clear(self) -> None:
        self.name.clear()
        if self.group.isEditable():
            self.group.clearEditText()
        else:
            self.group.setCurrentIndex(0)

    def _go(self) -> None:
        name = normalize_student_name(self.name.text())
        group = self.group_text()
        if name is None:
            QMessageBox.warning(self, APP_NAME,
                                "Введите фамилию и имя полностью, например «Иванов Иван». "
                                "Можно добавить отчество. Цифры и инициалы не допускаются.")
            self.name.setFocus()
            return
        if not group:
            QMessageBox.warning(self, APP_NAME, "Выберите группу." if not self.group.isEditable()
                                else "Введите группу.")
            return
        if self.go.isEnabled():
            self.start.emit(name, group)


# ---------------------------------------------------------------- страница задания

class TaskPage(QWidget):
    """Одно задание. Состояния: intro → prep → rec → review."""
    accepted = Signal(object, int)   # pcm (np.ndarray), attempts
    text_accepted = Signal(str)

    def __init__(self, settings: Settings) -> None:
        super().__init__()
        self.setObjectName("page")
        self.settings = settings
        self.task: Task | None = None
        self.recorder = audio.Recorder()
        self.player = audio.Player()
        self.pcm = np.zeros(0, dtype=np.int16)
        self.attempts = 0
        self.state = "intro"
        self._prep_left = 0.0

        lay = QVBoxLayout(self)
        lay.setContentsMargins(28, 20, 28, 20)
        lay.setSpacing(10)

        self.counter = _label("", "muted")
        lay.addWidget(self.counter)
        self.title = _label("", "h1")
        lay.addWidget(self.title)
        self.instruction = _label("")
        self.instruction.setStyleSheet("font-size:13pt;")
        lay.addWidget(self.instruction)
        self.reading = QTextBrowser()
        self.reading.setObjectName("reading")
        self.reading.setOpenLinks(False)
        lay.addWidget(self.reading, 1)

        self.answer_edit = QPlainTextEdit()
        self.answer_edit.setPlaceholderText("Напишите ответ")
        self.answer_edit.setAccessibleName("Письменный ответ")
        self.answer_edit.document().contentsChanged.connect(self._update_text_answer)
        lay.addWidget(self.answer_edit, 1)
        self.choices = QListWidget()
        self.choices.setAccessibleName("Варианты ответа")
        self.choices.setWordWrap(True)
        self.choices.currentRowChanged.connect(self._update_text_answer)
        lay.addWidget(self.choices, 1)
        self.hidden_hint = _label("", "muted")
        self.hidden_hint.setAlignment(Qt.AlignCenter)
        self.hidden_hint.setStyleSheet("font-size:13pt; color:#6b7385;")
        lay.addWidget(self.hidden_hint, 1)

        # нижняя панель — свой виджет на каждое состояние
        self.panel = QStackedWidget()
        self.panel.setMinimumHeight(130)
        lay.addWidget(self.panel)

        # intro
        w = QWidget(); h = QHBoxLayout(w); h.setContentsMargins(0, 0, 0, 0)
        self.intro_text = _label("")
        h.addWidget(self.intro_text, 1)
        self.btn_begin = _button("Начать задание", "primary")
        self.btn_begin.setMinimumWidth(220)
        h.addWidget(self.btn_begin)
        self.panel.addWidget(w)

        # prep
        w = QWidget(); h = QHBoxLayout(w); h.setContentsMargins(0, 0, 0, 0)
        v = QVBoxLayout()
        v.addWidget(_label("Подготовка. Запись начнётся через", "h2"))
        v.addWidget(_label("Подготовьте ответ. Можно начать раньше.", "muted"))
        h.addLayout(v, 1)
        self.countdown = _label("5", "countdown", wrap=False)
        self.countdown.setMinimumWidth(140)
        self.countdown.setAlignment(Qt.AlignCenter)
        h.addWidget(self.countdown)
        self.btn_skip = _button("Начать сразу")
        h.addWidget(self.btn_skip)
        self.panel.addWidget(w)

        # rec
        w = QWidget(); h = QHBoxLayout(w); h.setContentsMargins(0, 0, 0, 0)
        v = QVBoxLayout()
        self.rec_label = _label("● Идёт запись  0:00", "rec", wrap=False)
        v.addWidget(self.rec_label)
        self.level = QProgressBar()
        self.level.setRange(0, 100)
        self.level.setTextVisible(False)
        self.level.setFixedWidth(360)
        v.addWidget(self.level, 0, Qt.AlignLeft)
        self.rec_hint = _label("Читайте вслух. Когда закончите — нажмите «Закончить».", "muted")
        v.addWidget(self.rec_hint)
        h.addLayout(v, 1)
        self.btn_stop = _button("■  Закончить", "danger")
        self.btn_stop.setMinimumWidth(220)
        h.addWidget(self.btn_stop)
        self.panel.addWidget(w)

        # review
        w = QWidget(); h = QHBoxLayout(w); h.setContentsMargins(0, 0, 0, 0)
        v = QVBoxLayout()
        v.addWidget(_label("Запись готова. Прослушайте её перед тем, как идти дальше.", "h2"))
        prow = QHBoxLayout()
        self.btn_play = _button("▶  Прослушать")
        self.btn_play.setMinimumWidth(170)
        prow.addWidget(self.btn_play)
        self.play_bar = QProgressBar()
        self.play_bar.setRange(0, 1000)
        self.play_bar.setTextVisible(False)
        prow.addWidget(self.play_bar, 1)
        self.play_time = _label("0:00 / 0:00", "muted", wrap=False)
        prow.addWidget(self.play_time)
        v.addLayout(prow)
        self.review_hint = _label("", "muted")
        v.addWidget(self.review_hint)
        h.addLayout(v, 1)
        bcol = QVBoxLayout()
        self.btn_retry = _button("↺  Перезаписать")
        self.btn_next = _button("Дальше  →", "primary")
        self.btn_next.setMinimumWidth(220)
        self.btn_retry.setMinimumWidth(220)
        bcol.addWidget(self.btn_retry)
        bcol.addWidget(self.btn_next)
        h.addLayout(bcol)
        self.panel.addWidget(w)

        self.listener = QMediaPlayer(self)
        self.listener_output = QAudioOutput(self)
        self.listener.setAudioOutput(self.listener_output)
        self.listener.mediaStatusChanged.connect(self._listening_status)
        self.listener.errorOccurred.connect(self._listening_error)
        self.prompt_buffer = QBuffer(self)
        self.heard_prompt = False

        w = QWidget()
        h = QHBoxLayout(w)
        self.listen_status = _label("")
        self.btn_listen = _button("▶ Прослушать")
        self.btn_answer = _button("Начать ответ", "primary")
        self.btn_listen.clicked.connect(self._play_prompt)
        self.btn_answer.clicked.connect(self._begin_prep)
        h.addWidget(self.listen_status, 1)
        h.addWidget(self.btn_listen)
        h.addWidget(self.btn_answer)
        self.panel.addWidget(w)

        w = QWidget()
        h = QHBoxLayout(w)
        h.addStretch()
        self.btn_text_next = _button("Дальше", "primary")
        self.btn_text_next.clicked.connect(self._submit_text)
        h.addWidget(self.btn_text_next)
        self.panel.addWidget(w)

        self.timer = QTimer(self)
        self.timer.setInterval(100)
        self.timer.timeout.connect(self._tick)

        self.btn_begin.clicked.connect(self._begin_prep)
        self.btn_skip.clicked.connect(self._start_rec)
        self.btn_stop.clicked.connect(self._stop_rec)
        self.btn_play.clicked.connect(self._toggle_play)
        self.btn_retry.clicked.connect(self._retry)
        self.btn_next.clicked.connect(self._next)

        # пробел — главная кнопка текущего шага
        sc = QShortcut(QKeySequence(Qt.Key_Space), self)
        sc.activated.connect(self._space)
        self.space_shortcut = sc

    # ---- публичное

    def load(self, task: Task, index: int, total: int) -> None:
        self._reset_prompt()
        self.task = task
        self.pcm = np.zeros(0, dtype=np.int16)
        self.attempts = 0
        self.counter.setText(f"Задание {index + 1} из {total} · {task.type_label}")
        self.title.setText(task.title)
        self.instruction.setText(task.instruction)
        self.instruction.setVisible(bool(task.instruction.strip()))
        self.reading.setHtml(task_html(task))
        self.btn_next.setText("Дальше  →" if index + 1 < total else "Завершить  ✓")
        self.btn_text_next.setText(self.btn_next.text())
        self.answer_edit.clear()
        self.choices.clear()
        self.choices.addItems(task.options)
        self.choices.setCurrentRow(-1)
        if task.type in config.WRITTEN_TYPES:
            self._set_state("answer")
            self._update_text_answer()
            return
        if task.type == "listening":
            self.heard_prompt = False
            self.btn_answer.setEnabled(False)
            self.btn_listen.setEnabled(True)
            self.btn_listen.setText("▶ Прослушать")
            self.listen_status.setText("Прослушайте аудио до конца, затем начните устный ответ.")
            self._set_state("listen")
            return
        parts = []
        if task.prep_seconds:
            parts.append(f"После нажатия появится текст и {task.prep_seconds} сек. на подготовку,"
                         " затем запись включится автоматически.")
        else:
            parts.append("После нажатия появится текст и сразу включится запись.")
        if task.type == "listen_while_recording":
            parts = ["После подготовки аудио и запись начнутся вместе. "
                     "Отвечайте вслух по ходу дорожки. Запись завершится в конце аудио "
                     "или по кнопке «Закончить»."]
        if task.max_seconds:
            parts.append(f"Максимальная длина ответа — {audio.fmt_time(task.max_seconds)}.")
        self.intro_text.setText(" ".join(parts))
        self._set_state("intro")

    def set_preview(self) -> None:
        if self.task.type == "listen_while_recording":
            self.btn_listen.setEnabled(True)
            self.btn_listen.setText("▶ Прослушать")
            self.listen_status.setText("Предпросмотр аудиодорожки.")
            self._set_state("listen")
        elif self.state == "intro":
            self._set_state("preview")
        self.btn_answer.setEnabled(False)
        self.btn_answer.hide()
        self.btn_text_next.hide()

    def _reset_prompt(self) -> None:
        self.listener.stop()
        self.listener.setSource(QUrl())
        self.prompt_buffer.close()

    def _play_prompt(self) -> None:
        assert self.task
        if self.listener.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            self.listener.pause()
            self.btn_listen.setText("▶ Продолжить")
            return
        if not self._load_prompt():
            return
        if self.listener.mediaStatus() == QMediaPlayer.MediaStatus.EndOfMedia:
            self.listener.setPosition(0)
        self.btn_listen.setText("Пауза")
        self.listener.play()

    def _load_prompt(self) -> bool:
        assert self.task
        if not self.prompt_buffer.isOpen():
            try:
                data = base64.b64decode(self.task.audio_data, validate=True)
                if not data:
                    raise ValueError("Аудиофайл пуст.")
            except ValueError as exc:
                self.listen_status.setText(f"Не удалось открыть аудио. {exc}")
                return False
            self.prompt_buffer.setData(QByteArray(data))
            self.prompt_buffer.open(QIODevice.ReadOnly)
            name = "prompt.wav" if self.task.audio_name.lower().endswith(".wav") else "prompt.mp3"
            self.listener.setSourceDevice(self.prompt_buffer, QUrl(name))
        return self.listener.mediaStatus() != QMediaPlayer.MediaStatus.InvalidMedia

    def _listening_status(self, status) -> None:
        if status != QMediaPlayer.MediaStatus.EndOfMedia:
            return
        if self.state == "rec" and self.task.type == "listen_while_recording":
            self._stop_rec()
        elif self.state == "listen" and self.task.type == "listen_while_recording":
            self.btn_listen.setText("▶ Прослушать ещё раз")
        elif self.state == "listen":
            self.heard_prompt = True
            self.btn_answer.setEnabled(True)
            self.btn_listen.setText("▶ Прослушать ещё раз")
            self.listen_status.setText("Аудио прослушано. Можно начинать устный ответ.")

    def _listening_error(self, _error, description: str) -> None:
        if self.state == "rec" and self.task.type == "listen_while_recording":
            self.timer.stop()
            if self.recorder.active:
                self.recorder.stop()
            self.attempts = max(0, self.attempts - 1)
            self._set_state("review" if self.pcm.size else "intro")
            self._reset_prompt()
            QMessageBox.warning(self, APP_NAME, f"Не удалось воспроизвести аудио. {description}")
        elif self.state == "listen":
            self.listen_status.setText(f"Не удалось воспроизвести аудио. {description}")
            self.btn_listen.setText("▶ Прослушать")

    def _text_answer(self) -> str:
        if self.task and self.task.type == "choice":
            item = self.choices.currentItem()
            return item.text() if item else ""
        return self.answer_edit.toPlainText().strip()

    def _update_text_answer(self) -> None:
        self.btn_text_next.setEnabled(bool(self._text_answer()))

    def _submit_text(self) -> None:
        answer = self._text_answer()
        if answer:
            self.text_accepted.emit(answer)

    def busy(self) -> bool:
        return self.state in ("prep", "rec")

    def abort(self) -> None:
        self.timer.stop()
        self.player.stop()
        self._reset_prompt()
        if self.recorder.active:
            self.recorder.stop()

    # ---- состояния

    def _set_state(self, st: str) -> None:
        self.state = st
        self.space_shortcut.setEnabled(st not in ("answer", "preview"))
        idx = {"intro": 0, "prep": 1, "rec": 2, "review": 3, "listen": 4, "answer": 5}
        self.panel.setVisible(st != "preview")
        if st in idx:
            self.panel.setCurrentIndex(idx[st])
        self.answer_edit.setVisible(st == "answer" and self.task.type == "written")
        self.choices.setVisible(st == "answer" and self.task.type == "choice")
        text_visible = st != "intro"
        self.reading.setVisible(text_visible)
        self.hidden_hint.setVisible(not text_visible)
        self.hidden_hint.setText("Текст задания появится после нажатия «Начать задание».")
        if st == "review":
            self._update_review()

    def _begin_prep(self) -> None:
        assert self.task
        if self.task.type == "listening":
            if not self.heard_prompt:
                return
            self.listener.stop()
        self.rec_hint.setText("Отвечайте вслух. Когда закончите, нажмите «Закончить»."
                              if self.task.type in config.AUDIO_TASK_TYPES
                              else "Читайте вслух. Когда закончите, нажмите «Закончить».")
        if self.task.prep_seconds <= 0:
            self._start_rec()
            return
        self._prep_left = float(self.task.prep_seconds)
        self.countdown.setText(str(self.task.prep_seconds))
        self._set_state("prep")
        self.timer.start()

    def _start_rec(self) -> None:
        self.player.stop()
        simultaneous = self.task.type == "listen_while_recording"
        if simultaneous:
            self._reset_prompt()
            if not self._load_prompt():
                self._set_state("review" if self.pcm.size else "intro")
                QMessageBox.warning(self, APP_NAME, "Не удалось открыть аудиодорожку задания.")
                return
        try:
            self.recorder.start()
        except audio.AudioError as e:
            self.timer.stop()
            QMessageBox.critical(self, APP_NAME, str(e))
            self._set_state("listen" if self.task.type == "listening" else "intro")
            return
        self.attempts += 1
        self._set_state("rec")
        self.timer.start()
        if simultaneous:
            self.listener.play()

    def _stop_rec(self) -> None:
        if not self.recorder.active:
            return
        pcm = self.recorder.stop()
        self.timer.stop()
        if self.task.type == "listen_while_recording":
            self.listener.stop()
        if audio.duration_of(pcm) < 1.0:
            QMessageBox.warning(self, APP_NAME,
                                "Запись слишком короткая. Попробуйте ещё раз.")
            self.attempts = max(0, self.attempts - 1)
            self._set_state("review" if self.pcm.size else "intro")
            return
        self.pcm = pcm
        self._set_state("review")

    def _tick(self) -> None:
        if self.state == "prep":
            self._prep_left -= 0.1
            self.countdown.setText(str(max(1, int(np.ceil(self._prep_left)))))
            if self._prep_left <= 0:
                self.timer.stop()
                QApplication.beep()
                self._start_rec()
        elif self.state == "rec":
            t = self.recorder.elapsed()
            limit = self.task.max_seconds if self.task else 0
            txt = f"● Идёт запись  {audio.fmt_time(t)}"
            if limit:
                txt += f"  (осталось {audio.fmt_time(limit - t)})"
            self.rec_label.setText(txt)
            self.level.setValue(int(self.recorder.level() * 100))
            if limit and t >= limit:
                self._stop_rec()
        elif self.state == "review":
            self._update_play()

    def _update_review(self) -> None:
        self.player.stop()
        dur = audio.duration_of(self.pcm)
        self.play_bar.setValue(0)
        self.play_time.setText(f"0:00 / {audio.fmt_time(dur)}")
        self.btn_play.setText("▶  Прослушать")
        s = self.settings
        left = None
        if not s.allow_rerecord:
            can_retry = False
        elif s.max_attempts > 0:
            left = s.max_attempts - self.attempts
            can_retry = left > 0
        else:
            can_retry = True
        self.btn_retry.setVisible(s.allow_rerecord)
        self.btn_retry.setEnabled(can_retry)
        if left is not None:
            self.review_hint.setText(f"Перезаписать можно ещё {left} раз(а)." if left > 0
                                     else "Попытки закончились, эта запись будет отправлена.")
        elif s.allow_rerecord:
            self.review_hint.setText("Если что-то не так — перезапишите.")
        else:
            self.review_hint.setText("")
        self.timer.start()

    def _update_play(self) -> None:
        dur = self.player.duration or audio.duration_of(self.pcm)
        if self.player.playing:
            pos = self.player.position()
            self.play_bar.setValue(int(1000 * pos / dur) if dur else 0)
            self.play_time.setText(f"{audio.fmt_time(pos)} / {audio.fmt_time(dur)}")
        elif self.btn_play.text().startswith("■"):
            self.btn_play.setText("▶  Прослушать")
            self.play_bar.setValue(0)
            self.play_time.setText(f"0:00 / {audio.fmt_time(dur)}")

    def _toggle_play(self) -> None:
        if self.player.playing:
            self.player.stop()
            return
        try:
            self.player.play(self.pcm)
            self.btn_play.setText("■  Стоп")
        except audio.AudioError as e:
            QMessageBox.warning(self, APP_NAME, str(e))

    def _retry(self) -> None:
        self.player.stop()
        self.timer.stop()
        self._begin_prep()

    def _next(self) -> None:
        self.player.stop()
        self.timer.stop()
        self.accepted.emit(self.pcm, self.attempts)

    def _space(self) -> None:
        if self.state == "intro":
            self.btn_begin.click()
        elif self.state == "prep":
            self.btn_skip.click()
        elif self.state == "rec":
            self.btn_stop.click()
        elif self.state == "review":
            self.btn_play.click()


# ---------------------------------------------------------------- итог и отправка

class FinishPage(QWidget):
    finish = Signal()   # «Завершить»: отправить (если отправка настроена) и закрыть
    close_app = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("page")
        self.folder: Path | None = None
        lay = QVBoxLayout(self)
        lay.setContentsMargins(28, 24, 28, 24)
        lay.setSpacing(12)
        self.title = _label("Все задания выполнены", "h1")
        lay.addWidget(self.title)
        self.who = _label("", "muted")
        lay.addWidget(self.who)
        self.list = QListWidget()
        lay.addWidget(self.list, 1)
        self.status = _label("")
        self.status.setStyleSheet("font-size:12pt;")
        lay.addWidget(self.status)

        self.cleanup_after_send = QCheckBox("Удалить ответы с этого компьютера после отправки")
        lay.addWidget(self.cleanup_after_send)

        row = QHBoxLayout()
        self.btn_folder = _button("Открыть папку с записями")
        row.addWidget(self.btn_folder)
        row.addStretch(1)
        self.btn_close = _button("Закрыть")
        self.btn_close.setVisible(False)   # появляется, только если отправка не удалась
        row.addWidget(self.btn_close)
        self.btn_finish = _button("Завершить", "primary")
        self.btn_finish.setMinimumWidth(260)
        row.addWidget(self.btn_finish)
        lay.addLayout(row)

        self.btn_finish.clicked.connect(self.finish.emit)
        self.btn_close.clicked.connect(self.close_app.emit)
        self.btn_folder.clicked.connect(lambda: self.folder and open_folder(self.folder))

    def show_session(self, meta: dict, folder: Path, mail_ready: bool) -> None:
        self.folder = folder
        with QSignalBlocker(self.cleanup_after_send):
            self.cleanup_after_send.setChecked(meta.get("cleanup_after_send") is True)
        self.cleanup_after_send.setVisible(mail_ready)
        self.cleanup_after_send.setEnabled(mail_ready)
        self.who.setText(f"{meta['name']}, {meta['group']} · {meta['test']}")
        self.list.clear()
        for i, it in enumerate(meta["items"], 1):
            detail = ("ответ сохранён" if it.get("type") in config.WRITTEN_TYPES
                      else f"{audio.fmt_time(it['duration'])}, попыток: {it['attempts']}")
            QListWidgetItem(f"{i}. {it['title']} — {detail}", self.list)
        self.btn_finish.setEnabled(True)
        self.btn_finish.setText("Завершить")
        self.btn_close.setVisible(False)
        if mail_ready:
            self.set_status("Ответы сохранены. Нажмите «Завершить» — они уйдут "
                            "преподавателю, и программа закроется.", None)
        else:
            self.set_status("Отправка в программе не настроена, поэтому записи останутся только "
                            "на этом компьютере. Перешлите папку с записями преподавателю "
                            "вручную.", None)

    def set_status(self, text: str, ok: bool | None) -> None:
        color = {True: GREEN_TEXT, False: DANGER, None: TEXT}[ok]
        self.status.setStyleSheet(f"font-size:12pt; color:{color};")
        self.status.setText(text)


# ---------------------------------------------------------------- главное окно

class StudentWindow(QMainWindow):
    def __init__(self, pending_only: list[Path] | None = None) -> None:
        super().__init__()
        self.setWindowTitle(APP_NAME)
        self.resize(1000, 720)
        self.setMinimumSize(800, 600)

        self.tasks: TaskSet = config.load_tasks()
        self.settings: Settings = config.load_settings()
        self.bridge = _Bridge()
        self.bridge.sent.connect(self._on_sent)
        self.bridge.pending_done.connect(self._on_pending)
        self._sending = False
        self._teacher_win = None
        self._pending_only = pending_only

        self.stack = QStackedWidget()
        central = QWidget()
        central.setObjectName("page")
        cl = QVBoxLayout(central)
        cl.setContentsMargins(0, 0, 0, 0)
        cl.setSpacing(0)
        cl.addWidget(brand_bar())
        cl.addWidget(self.stack, 1)
        self.setCentralWidget(central)
        self.login = LoginPage()
        self.task_page = TaskPage(self.settings)
        self.finish = FinishPage()
        for p in (self.login, self.task_page, self.finish):
            self.stack.addWidget(p)

        self.login.start.connect(self._start)
        self.login.teacher.connect(self._open_teacher)
        self.task_page.accepted.connect(self._accept_task)
        self.task_page.text_accepted.connect(self._accept_text)
        self.finish.finish.connect(self._finish)
        self.finish.cleanup_after_send.toggled.connect(self._set_cleanup_preference)
        self.finish.close_app.connect(self._force_close)

        self.session_dir: Path | None = None
        self._sent = False
        self._closing = False
        self.meta: dict = {}
        self.index = 0

        self._to_login()
        QTimer.singleShot(800, self._send_pending_bg)

    # ---- переходы

    def _to_login(self) -> None:
        if self._sending:
            return
        self.login.clear()
        self.login.refresh(self.tasks, self.settings)
        self.stack.setCurrentWidget(self.login)
        self._update_attempt_status()

    def _update_attempt_status(self) -> None:
        try:
            left = 0 if self._pending_only is not None else attempts.remaining()
        except attempts.AttemptError as exc:
            self.login.go.setEnabled(False)
            self.login.set_status(str(exc))
            return
        if left == 0:
            self.login.go.setEnabled(False)
            self.login.set_status(attempts.EXHAUSTED)
        elif left is not None:
            self.login.set_status(f"Осталось попыток пройти тест: {left}.")

    def _start(self, name: str, group: str) -> None:
        if self._pending_only is not None or not self.login.go.isEnabled():
            return
        try:
            if not attempts.claim():
                QMessageBox.warning(self, APP_NAME, attempts.EXHAUSTED)
                self.close()
                return
        except attempts.AttemptError as exc:
            QMessageBox.warning(self, APP_NAME, str(exc))
            return
        stamp = datetime.now()
        folder = config.recordings_dir() / config.safe_filename(
            f"{stamp:%Y-%m-%d_%H-%M}_{name}_{group}", 120)
        n = 2
        base = folder
        while True:
            try:
                folder.mkdir(parents=True)
                break
            except FileExistsError:
                folder = base.with_name(f"{base.name}_{n}")
                n += 1
        self.session_dir = folder
        self._sent = False
        self.meta = {"name": name, "group": group, "test": self.tasks.title,
                     "date": f"{stamp:%d.%m.%Y %H:%M}", "to": self.settings.recipient,
                     "submission_id": uuid.uuid4().hex,
                     "build_id": (config.embedded() or {}).get("build_id"),
                     "cleanup_after_send": self.settings.cleanup_after_send,
                     "complete": False, "items": []}
        self.index = 0
        self.task_page.recorder.device = self.login.microphone.device()
        self._show_task()

    def _show_task(self) -> None:
        self.task_page.settings = self.settings
        self.task_page.load(self.tasks.tasks[self.index], self.index, len(self.tasks.tasks))
        self.stack.setCurrentWidget(self.task_page)

    def _accept_task(self, pcm: np.ndarray, attempts: int) -> None:
        assert self.session_dir
        task = self.tasks.tasks[self.index]
        fname = config.safe_filename(f"{self.index + 1:02d}_{task.title}") + ".mp3"
        try:
            (self.session_dir / fname).write_bytes(audio.encode_mp3(pcm, self.settings.bitrate))
        except Exception as e:
            QMessageBox.critical(self, APP_NAME, f"Не удалось сохранить запись: {e}")
            return
        self._save_answer({"title": task.title, "type": task.type, "file": fname,
                           "duration": round(audio.duration_of(pcm), 1), "attempts": attempts})

    def _accept_text(self, answer: str) -> None:
        task = self.tasks.tasks[self.index]
        self._save_answer({"title": task.title, "type": task.type, "answer": answer})

    def _save_answer(self, item: dict) -> None:
        last = self.index + 1 >= len(self.tasks.tasks)
        new_meta = dict(self.meta)
        new_meta["items"] = self.meta["items"] + [item]
        new_meta["complete"] = last   # в очередь на отправку попадает только законченный тест
        try:
            report = mailer.written_report(new_meta)
            if report is not None:
                temporary = self.session_dir / "answers.tmp"
                temporary.write_bytes(report)
                temporary.replace(self.session_dir / "answers.txt")
            self._save_meta(new_meta)
        except OSError as e:
            QMessageBox.critical(self, APP_NAME, f"Не удалось сохранить запись: {e}")
            return
        self.meta = new_meta
        self.task_page.abort()
        self.index += 1
        if not last:
            self._show_task()
        else:
            self.finish.show_session(self.meta, self.session_dir, self.settings.mail_ready)
            self.stack.setCurrentWidget(self.finish)

    def _save_meta(self, meta: dict) -> None:
        assert self.session_dir
        p = self.session_dir / mailer.SESSION_FILE
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(p)

    # ---- завершение и отправка

    def _set_cleanup_preference(self, enabled: bool) -> None:
        if not self.session_dir or not self.meta.get("complete"):
            return
        new_meta = dict(self.meta, cleanup_after_send=enabled)
        try:
            self._save_meta(new_meta)
        except OSError as exc:
            with QSignalBlocker(self.finish.cleanup_after_send):
                self.finish.cleanup_after_send.setChecked(self.meta.get("cleanup_after_send") is True)
            QMessageBox.warning(self, APP_NAME, f"Не удалось сохранить выбор.\n{exc}")
            return
        self.meta = new_meta

    def _finish(self) -> None:
        if not self.settings.mail_ready:
            QMessageBox.information(
                self, APP_NAME,
                "Отправка не настроена, записи не отправлены.\n\n"
                f"Они сохранены в папке:\n{self.session_dir}\n\n"
                "Перешлите эту папку преподавателю.")
            if self.session_dir:
                open_folder(self.session_dir)
            self._force_close()
            return
        self._send()

    def _force_close(self) -> None:
        self._closing = True
        self.close()

    def _send(self) -> None:
        if self._sending or not self.session_dir:
            return
        self._sending = True
        self.finish.cleanup_after_send.setEnabled(False)
        self.finish.btn_finish.setEnabled(False)
        self.finish.btn_close.setEnabled(False)
        self.finish.set_status("Отправка записей преподавателю…", None)
        folder, settings = self.session_dir, self.settings

        def work() -> None:
            try:
                mailer.send_session(settings, folder)
                self.bridge.sent.emit(True, "")
            except mailer.MailError as e:
                self.bridge.sent.emit(False, str(e))
            except Exception as e:
                self.bridge.sent.emit(False, f"Неожиданная ошибка: {e}")

        threading.Thread(target=work, daemon=True).start()

    def _on_sent(self, ok: bool, err: str) -> None:
        self._sending = False
        self.finish.btn_close.setEnabled(True)
        self.finish.cleanup_after_send.setEnabled(not ok)
        if ok:
            self._sent = True
            self.finish.title.setText("Готово! Записи отправлены")
            self.finish.set_status("Ответы отправлены преподавателю.", True)
            QMessageBox.information(self, APP_NAME,
                                    "Записи отправлены преподавателю.\nСпасибо, тест завершён!")
            self._force_close()
        else:
            self.finish.btn_finish.setEnabled(True)
            self.finish.btn_finish.setText("Повторить отправку")
            self.finish.btn_close.setVisible(True)
            self.finish.set_status(
                f"Не удалось отправить: {err}\nЗаписи сохранены на компьютере. Проверьте "
                "интернет и нажмите «Повторить отправку». Если закрыть программу, она "
                "отправит записи сама при следующем запуске.", False)

    def _send_pending_bg(self) -> None:
        if not self.settings.mail_ready:
            return
        settings = self.settings
        pend = self._pending_only
        if pend is None:
            pend = [d for d in mailer.pending_sessions(settings) if d != self.session_dir]
        if not pend:
            return
        self.login.set_status(f"Досылаю неотправленные записи ({len(pend)})…")

        def work() -> None:
            ok, errors = mailer.send_pending(settings, pend)
            self.bridge.pending_done.emit(ok, errors)

        threading.Thread(target=work, daemon=True).start()

    def _on_pending(self, ok: int, errors: list) -> None:
        if self._pending_only is not None:
            message = ("Сохранённую работу пока не удалось отправить. Попробуйте запустить программу ещё раз."
                       if errors else "Сохранённая работа отправлена.")
            QMessageBox.information(self, APP_NAME, f"{attempts.EXHAUSTED}\n\n{message}")
            self.close()
            return
        if errors:
            self.login.set_status(f"Не все старые записи отправлены (ушло: {ok}). "
                                  "Повторю при следующем запуске.")
        else:
            self.login.set_status(f"Досланы старые записи: {ok}.")

    # ---- преподаватель

    def _open_teacher(self) -> None:
        if config.is_student_build():
            return
        try:
            from . import teacher
        except Exception as e:
            QMessageBox.warning(self, APP_NAME, f"Режим преподавателя недоступен: {e}")
            return
        if not teacher.ask_teacher_access(self):
            return
        win = teacher.TeacherWindow()
        win.closed.connect(self._teacher_closed)
        self._teacher_win = win
        self.hide()
        win.show()

    def _teacher_closed(self) -> None:
        self._teacher_win = None
        self.tasks = config.load_tasks()
        self.settings = config.load_settings()
        self._to_login()
        self.show()
        QTimer.singleShot(300, self._send_pending_bg)

    # ---- закрытие

    def closeEvent(self, e: QCloseEvent) -> None:
        cur = self.stack.currentWidget()
        if self._sending:
            QMessageBox.information(self, APP_NAME, "Идёт отправка, подождите несколько секунд.")
            e.ignore()
            return
        if cur is self.task_page:
            tp = self.task_page
            paused = tp.state == "prep" and tp.timer.isActive()
            if paused:  # пока висит вопрос, отсчёт не должен включить микрофон
                tp.timer.stop()
            r = QMessageBox.question(
                self, APP_NAME,
                "Тест не закончен. Выйти? Уже сделанные записи останутся в папке, "
                "но преподавателю они не уйдут, пока тест не пройден до конца.")
            if r != QMessageBox.Yes:
                if paused:
                    tp.timer.start()
                e.ignore()
                return
            tp.abort()
        elif (cur is self.finish and not self._closing and not self._sent
              and self.settings.mail_ready):
            r = QMessageBox.question(
                self, APP_NAME,
                "Записи ещё не отправлены преподавателю. Отправить сейчас?",
                QMessageBox.Yes | QMessageBox.No | QMessageBox.Cancel)
            if r == QMessageBox.Yes:
                e.ignore()
                self._send()
                return
            if r == QMessageBox.Cancel:
                e.ignore()
                return
        e.accept()
