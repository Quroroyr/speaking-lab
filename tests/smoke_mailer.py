"""Проверка письма на локальном SMTP (без SSL/логина): тема, текст, вложения, метка .sent.

Запуск: .venv\\Scripts\\python tests\\smoke_mailer.py
"""
import asyncore  # noqa: F401  (нужен smtpd в 3.10)
import email
import json
import shutil
import smtpd
import smtplib
import sys
import tempfile
import threading
import warnings
from email import policy
from pathlib import Path

warnings.filterwarnings("ignore", category=DeprecationWarning)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from testovichok import config, mailer  # noqa: E402

got = []


class Catch(smtpd.SMTPServer):
    def process_message(self, peer, mailfrom, rcpttos, data, **kw):
        got.append((mailfrom, rcpttos, data))


srv = Catch(("127.0.0.1", 0), None, decode_data=False)
port = srv.socket.getsockname()[1]
threading.Thread(target=asyncore.loop, kwargs={"timeout": 0.1}, daemon=True).start()

mailer._connect = lambda s, timeout=30: smtplib.SMTP("127.0.0.1", port, timeout=timeout)

tmp = Path(tempfile.mkdtemp())
mailer.recordings_dir = lambda: tmp
sess = tmp / "2026-11-25_10-00_Петров Пётр_ИВТ-21"
sess.mkdir()
(sess / "01_Read.mp3").write_bytes(b"\xff\xfb" + b"\x00" * 2000)
(tmp / "secret.txt").write_text("не должно попасть в письмо")
(sess / "session.json").write_text(json.dumps({
    "name": "Петров Пётр", "group": "ИВТ-21", "test": "Тест", "date": "25.11.2026 10:00",
    "to": "teacher@example.com", "complete": True,
    "items": [{"title": "Read", "file": "01_Read.mp3", "duration": 12.3, "attempts": 2},
              {"title": "Missing", "file": "02_x.mp3", "duration": 0, "attempts": 1},
              {"title": "Escape", "file": "../secret.txt", "duration": 0, "attempts": 1}]},
    ensure_ascii=False), encoding="utf-8")


def make_session(name, **meta):
    d = tmp / name
    d.mkdir()
    (d / "session.json").write_text(json.dumps(dict(
        {"name": "X", "group": "Y", "items": []}, **meta)), encoding="utf-8")
    return d


make_session("unfinished", to="teacher@example.com", complete=False)   # не закончен
make_session("other_teacher", to="other@example.com", complete=True)   # чужой преподаватель

s = config.Settings(delivery="email", teacher_email="teacher@example.com", smtp_user="bot@example.com",
                    smtp_password=config.obfuscate("x"))
assert config.deobfuscate(s.smtp_password) == "x"
assert mailer.pending_sessions(s) == [sess], mailer.pending_sessions(s)
ok, errors = mailer.send_pending(s)
assert ok == 0 and errors and not got
assert not (sess / mailer.SENT_MARK).exists()
manifest = sess / "session.json"
meta = json.loads(manifest.read_text(encoding="utf-8"))
meta["items"].pop(1)
manifest.write_text(json.dumps(meta), encoding="utf-8")
ok, errors = mailer.send_pending(s)
assert ok == 0 and errors and not got
assert not (sess / mailer.SENT_MARK).exists()
meta["items"].pop(1)
manifest.write_text(json.dumps(meta), encoding="utf-8")
ok, errors = mailer.send_pending(s)
assert ok == 1 and not errors, (ok, errors)
assert (sess / mailer.SENT_MARK).exists()
assert mailer.pending_sessions(s) == []
# повторная отправка уже отправленного — ничего не делает
mailer.send_session(s, sess)

import time  # noqa: E402
for _ in range(50):
    if got:
        break
    time.sleep(0.05)
time.sleep(0.3)
assert len(got) == 1, f"писем {len(got)}, ожидалось 1"
mailfrom, rcpt, data = got[0]
msg = email.message_from_bytes(data, policy=policy.default)
assert rcpt == ["teacher@example.com"], rcpt
assert "Петров Пётр" in msg["Subject"], msg["Subject"]
body = msg.get_body(("plain",)).get_content()
assert "попыток: 2" in body, body
atts = [p.get_filename() for p in msg.iter_attachments()]
assert atts == ["01_Read.mp3"], atts
print("subject:", msg["Subject"].encode("unicode_escape")[:60])
shutil.rmtree(tmp, ignore_errors=True)
print("OK")
