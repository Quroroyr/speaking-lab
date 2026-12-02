"""Оффскрин-прогон окна студента: вход → задания с синтетической записью → итог.

Микрофон не нужен: Recorder подменяется заглушкой. Почта не настроена →
отправки нет, проверяем сохранение MP3 и session.json.
Запуск: .venv\\Scripts\\python tests\\smoke_student.py
"""
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import numpy as np  # noqa: E402
from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402

from testovichok import audio, config, mailer  # noqa: E402

tmp = Path(tempfile.mkdtemp())
(tmp / "data").mkdir()
(tmp / "rec").mkdir()
config.data_dir = lambda: tmp / "data"
config.recordings_dir = lambda: tmp / "rec"
mailer.recordings_dir = config.recordings_dir
audio.has_microphone = lambda: True
QMessageBox.warning = staticmethod(lambda *a, **k: print("WARN:", a[2] if len(a) > 2 else a))
QMessageBox.critical = staticmethod(lambda *a, **k: print("CRIT:", a[2] if len(a) > 2 else a))


class FakeRecorder:
    def __init__(self):
        self._active = False

    def start(self):
        self._active = True

    def stop(self):
        self._active = False
        t = np.arange(int(audio.SAMPLE_RATE * 2.5)) / audio.SAMPLE_RATE
        return (np.sin(2 * np.pi * 440 * t) * 8000).astype(np.int16)

    @property
    def active(self):
        return self._active

    def elapsed(self):
        return 1.0

    def level(self):
        return 0.3


from testovichok.student import StudentWindow  # noqa: E402

app = QApplication([])
w = StudentWindow()
w.task_page.recorder = FakeRecorder()
w.show()

assert w.stack.currentWidget() is w.login
w.login.name.setText("Иванов Иван")
w.login.group.setEditText("ИВТ-21")
w.login.go.click()
assert w.stack.currentWidget() is w.task_page

total = len(w.tasks.tasks)
for i in range(total):
    tp = w.task_page
    assert tp.state == "intro", tp.state
    tp.btn_begin.click()
    assert tp.state == "prep"
    tp.btn_skip.click()
    assert tp.state == "rec"
    tp.btn_stop.click()
    assert tp.state == "review"
    if i == 0:  # перезапись
        tp.btn_retry.click()
        assert tp.state == "prep"
        tp.btn_skip.click()
        tp.btn_stop.click()
        assert tp.attempts == 2
    tp.btn_next.click()
    if i == 0:  # незаконченный тест не попадает в очередь отправки
        assert mailer.pending_sessions() == [], mailer.pending_sessions()

assert w.stack.currentWidget() is w.finish
sess = w.session_dir
meta = json.loads((sess / "session.json").read_text(encoding="utf-8"))
assert len(meta["items"]) == total
assert meta["items"][0]["attempts"] == 2
for it in meta["items"]:
    p = sess / it["file"]
    assert p.exists() and p.stat().st_size > 5000, p
    assert p.read_bytes()[:3] in (b"ID3", b"\xff\xfb", b"\xff\xf3") or p.read_bytes()[0] == 0xFF
print("files:", [it["file"] for it in meta["items"]])
print("pending:", [d.name for d in mailer.pending_sessions()])
assert mailer.pending_sessions() == [sess]

# «Завершить» при настроенной почте: отправка в фоне → сообщение → окно закрывается
import time  # noqa: E402
QMessageBox.information = staticmethod(lambda *a, **k: print("INFO:", a[2] if len(a) > 2 else a))
sent_dirs = []


def fake_send(settings, folder):
    time.sleep(0.2)
    sent_dirs.append(folder)
    (folder / mailer.SENT_MARK).write_text("x")


mailer.send_session = fake_send
w.settings = config.Settings(delivery="email", teacher_email="t@example.com", smtp_user="b@example.com",
                             smtp_password=config.obfuscate("p"))
assert w.settings.mail_ready
assert w.finish.btn_finish.text() == "Завершить"
w.finish.btn_finish.click()
for _ in range(100):
    app.processEvents()
    if not w.isVisible():
        break
    time.sleep(0.05)
assert sent_dirs == [sess], sent_dirs
assert w._sent and not w.isVisible(), (w._sent, w.isVisible())
assert mailer.pending_sessions() == []

# «Завершить» без почты: окно закрывается, файлы остаются
import testovichok.student as st  # noqa: E402
st.open_folder = lambda p: None
w2 = StudentWindow()
w2.task_page.recorder = FakeRecorder()
w2.show()
w2.login.name.setText("Петров Пётр")
w2.login.group.setEditText("ИВТ-22")
w2.login.go.click()
for _ in range(total):
    tp = w2.task_page
    tp.btn_begin.click(); tp.btn_skip.click(); tp.btn_stop.click(); tp.btn_next.click()
assert not w2.settings.mail_ready
w2.finish.btn_finish.click()
app.processEvents()
assert not w2.isVisible()
assert len(list(w2.session_dir.glob("*.mp3"))) == total

shutil.rmtree(tmp, ignore_errors=True)
print("OK")
