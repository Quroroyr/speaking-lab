"""Отправка в Telegram на поддельном Bot API (локальный HTTP-сервер): альбом, подпись,
тема группы, падение в общий чат при удалённой теме, очередь, вырезание секретов из exe.

Запуск: .venv\\Scripts\\python tests\\smoke_telegram.py
"""
import cgi  # noqa: F401  (3.10: разбор multipart)
import json
import shutil
import sys
import tempfile
import threading
import warnings
from email.parser import BytesParser
from email.policy import default as email_policy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

warnings.filterwarnings("ignore", category=DeprecationWarning)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from testovichok import config, mailer, telegram  # noqa: E402

calls = []
deleted_topics = set()
fail_next = []
forbidden_topics = set()


class FakeApi(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):
        token, method = self.path.split("/")[1][3:], self.path.split("/")[2]
        body = self.rfile.read(int(self.headers["Content-Length"]))
        ctype = self.headers["Content-Type"]
        params, files = {}, {}
        if ctype.startswith("multipart/"):
            msg = BytesParser(policy=email_policy).parsebytes(
                b"Content-Type: " + ctype.encode() + b"\r\n\r\n" + body)
            for part in msg.iter_parts():
                name = part.get_param("name", header="content-disposition")
                if part.get_filename():
                    files[name] = (part.get_filename(), part.get_payload(decode=True))
                else:
                    params[name] = part.get_payload(decode=True).decode("utf-8")
            if "media" in params:
                params["media"] = json.loads(params["media"])
        else:
            params = json.loads(body or b"{}")
        calls.append((method, params, files))
        if token != "GOOD":
            return self._send({"ok": False, "error_code": 401, "description": "Unauthorized"})
        if fail_next and fail_next[0] == method:      # одноразовый сбой сети
            fail_next.pop(0)
            return self._send({"ok": False, "error_code": 502, "description": "Bad Gateway"})
        if method == "createForumTopic" and params.get("name") in forbidden_topics:
            return self._send({"ok": False, "error_code": 400,
                               "description": "Bad Request: not enough rights"})
        if "<b>" in str(params) and str(params).count("<b>") != str(params).count("</b>"):
            return self._send({"ok": False, "error_code": 400,
                               "description": "Bad Request: can't parse entities"})
        thread = params.get("message_thread_id")
        if thread is not None and int(thread) in deleted_topics:
            return self._send({"ok": False, "error_code": 400,
                               "description": "Bad Request: message thread not found"})
        if method == "createForumTopic":
            return self._send({"ok": True, "result": {"message_thread_id": 100 + len(calls)}})
        return self._send({"ok": True, "result": {"message_id": len(calls)}})

    def _send(self, data):
        raw = json.dumps(data).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


srv = ThreadingHTTPServer(("127.0.0.1", 0), FakeApi)
threading.Thread(target=srv.serve_forever, daemon=True).start()
telegram.API = f"http://127.0.0.1:{srv.server_address[1]}"

tmp = Path(tempfile.mkdtemp())
mailer.recordings_dir = lambda: tmp

# --- неверный ключ
try:
    telegram.bot_info("BAD")
    raise AssertionError("должна быть ошибка")
except telegram.TgError as e:
    assert "ключ" in str(e) and e.fatal, e

# --- создание тем: существующие не пересоздаются
topics = telegram.create_topics("GOOD", -100, ["ИВТ-21", "ИВТ-22"], {"ИВТ-21": 7})
assert topics["ИВТ-21"] == 7 and topics["ИВТ-22"] > 100, topics
assert [c[1]["name"] for c in calls if c[0] == "createForumTopic"] == ["ИВТ-22"]

s = config.Settings(delivery="telegram", tg_token=config.obfuscate("GOOD"), tg_chat_id=-100,
                    groups=["ИВТ-21", "ИВТ-22"], tg_topics=topics)
assert s.mail_ready and s.recipient == "tg:-100"


def make_session(name, group, n_files, to="tg:-100", complete=True):
    d = tmp / name
    d.mkdir()
    items = []
    for i in range(n_files):
        f = f"{i + 1:02d}_task{i + 1}.mp3"
        (d / f).write_bytes(b"\xff\xfb" + bytes([i]) * 500)
        items.append({"title": f"Task {i + 1}", "file": f, "duration": 61 + i, "attempts": 1})
    (d / "session.json").write_text(json.dumps({
        "name": "Иванов Иван", "group": group, "test": "Тест 1", "date": "25.11.2026 14:30",
        "to": to, "complete": complete, "items": items}, ensure_ascii=False), encoding="utf-8")
    return d


# --- альбом из 3 файлов в тему группы
calls.clear()
s1 = make_session("s1", "ИВТ-22", 3)
make_session("other", "ИВТ-21", 1, to="tg:-999")          # другой преподаватель — не трогать
make_session("unfinished", "ИВТ-21", 1, complete=False)   # не закончен — не трогать
assert mailer.pending_sessions(s) == [s1], mailer.pending_sessions(s)
ok, errors = mailer.send_pending(s)
assert ok == 1 and not errors, errors
method, params, files = calls[-1]
assert method == "sendMediaGroup" and int(params["message_thread_id"]) == topics["ИВТ-22"]
assert len(params["media"]) == 3 and len(files) == 3
cap = params["media"][0]["caption"]
assert "Иванов Иван" in cap and "#Иванов_Иван" in cap and "#ИВТ_22" in cap, cap
assert params["media"][1].get("caption") is None
assert params["media"][0]["performer"] == "Иванов Иван" and params["media"][2]["title"] == "Task 3"
assert (s1 / mailer.SENT_MARK).exists()

# A deleted topic must not redirect recordings to the general chat.
calls.clear()
deleted_topics.add(7)
s2 = make_session("s2", "ИВТ-21", 1)
ok, errors = mailer.send_pending(s, [s2])
assert ok == 0 and errors
assert [c[0] for c in calls] == ["sendAudio"]
assert int(calls[0][1]["message_thread_id"]) == 7
assert not (s2 / mailer.SENT_MARK).exists()
calls.clear()
unmapped = make_session("unmapped", "ИВТ-99", 1)
ok, errors = mailer.send_pending(s, [unmapped])
assert ok == 0 and errors and not calls

# --- 12 файлов: два альбома (10 + 2), подпись только у первого
calls.clear()
s3 = make_session("s3", "ИВТ-22", 12)
mailer.send_session(s, s3)
assert [c[0] for c in calls] == ["sendMediaGroup", "sendMediaGroup"]
assert len(calls[0][1]["media"]) == 10 and len(calls[1][1]["media"]) == 2
assert "caption" not in calls[1][1]["media"][0]

# --- обрыв на втором альбоме: при повторе первый альбом НЕ отправляется заново
calls.clear()
s5 = make_session("s5", "ИВТ-22", 12)
fail_next.append("sendMediaGroup")          # первый альбом уйдёт, второй — сбой
fail_next.insert(0, "skip")                 # маркер, чтобы сбой случился на втором вызове
fail_next.pop(0)


class FailSecond:
    n = 0


orig_call = telegram._call


def flaky_call(token, method, params=None, files=None, timeout=30):
    if method == "sendMediaGroup":
        FailSecond.n += 1
        if FailSecond.n == 2:
            raise telegram.TgError("Нет связи с Telegram. Проверьте интернет.")
    return orig_call(token, method, params, files, timeout)


fail_next.clear()
telegram._call = flaky_call
ok, errors = mailer.send_pending(s, [s5])
assert ok == 0 and errors and not (s5 / mailer.SENT_MARK).exists()
telegram._call = orig_call
calls.clear()
mailer.send_session(s, s5)                   # повтор
assert [c[0] for c in calls] == ["sendMediaGroup"], [c[0] for c in calls]
assert len(calls[0][1]["media"]) == 2        # только остаток
assert (s5 / mailer.SENT_MARK).exists()

# A missing file blocks delivery and preserves the session for retry.
calls.clear()
s6 = make_session("s6", "ИВТ-22", 2)
(s6 / "02_task2.mp3").unlink()
ok, errors = mailer.send_pending(s, [s6])
assert ok == 0 and errors and "Task 2" in errors[0]
assert not calls and not (s6 / mailer.SENT_MARK).exists()

# --- длинные ФИО и названия: подпись ≤1024 и HTML не рвётся
long_meta = {"name": "<script> " + "Оченьдлиннаяфамилия" * 10, "group": "ИВТ-21",
             "test": "T" * 300, "date": "25.11.2026"}
items = [{"title": "Очень длинное задание " * 10, "duration": 5, "attempts": 1}] * 40
cap = telegram.build_caption(long_meta, items)
assert len(cap) <= 1024 and cap.count("<b>") == cap.count("</b>") == 1, len(cap)
assert "&lt;script&gt;" in cap and "… и ещё" in cap

# --- работа другого преподавателя не отправляется даже явным вызовом
s7 = make_session("s7", "ИВТ-21", 1, to="tg:-999")
try:
    mailer.send_session(s, s7)
    raise AssertionError("должна быть ошибка")
except mailer.MailError as e:
    assert not e.fatal
assert not (s7 / mailer.SENT_MARK).exists()

# --- частично созданные темы не теряются
forbidden_topics.add("ПИ-23")
try:
    telegram.create_topics("GOOD", -100, ["ИВТ-31", "ПИ-23"], {})
    raise AssertionError("должна быть ошибка")
except telegram.TgError as e:
    assert list(e.partial) == ["ИВТ-31"], e.partial

# --- удаление темы: удалена / уже не было / нет прав
calls.clear()
assert telegram.delete_topic("GOOD", -100, 555) is True
assert calls[-1][0] == "deleteForumTopic" and int(calls[-1][1]["message_thread_id"]) == 555
deleted_topics.add(556)
assert telegram.delete_topic("GOOD", -100, 556) is False
forbidden_delete = telegram._call


def no_rights(token, method, params=None, files=None, timeout=30):
    if method == "deleteForumTopic":
        raise telegram._explain(400, "Bad Request: not enough rights to delete topic")
    return forbidden_delete(token, method, params, files, timeout)


telegram._call = no_rights
try:
    telegram.delete_topic("GOOD", -100, 557)
    raise AssertionError("должна быть ошибка")
except telegram.TgError as e:
    assert "Удаление сообщений" in str(e), e
telegram._call = forbidden_delete

# --- неверный ключ в очереди: фатально, метки .sent нет
bad = config.Settings(delivery="telegram", tg_token=config.obfuscate("BAD"), tg_chat_id=-100)
s4 = make_session("s4", "ИВТ-21", 1)
ok, errors = mailer.send_pending(bad, [s4])
assert ok == 0 and errors and not (s4 / mailer.SENT_MARK).exists()

# --- exe для студентов: только секрет выбранного способа
base = tmp / "base.exe"
base.write_bytes(b"MZ" + b"\0" * 100)
s.smtp_password = config.obfuscate("mailpass")
config.build_student_exe(tmp / "st.exe", config.sample_tasks(), s, base)
emb = config._read_payload(tmp / "st.exe")["settings"]
assert emb["smtp_password"] == "" and config.deobfuscate(emb["tg_token"]) == "GOOD"
assert emb["tg_topics"] == topics and emb["groups"] == ["ИВТ-21", "ИВТ-22"]

srv.shutdown()
shutil.rmtree(tmp, ignore_errors=True)
print("OK")
