"""Отправка записей в Telegram-группу с темами через Bot API (без сервера).

Схема: преподаватель создаёт группу, включает «Темы», добавляет бота админом с правом
«Управление темами». Программа создаёт по теме на каждую учебную группу; работа студента
приходит в тему своей группы одним альбомом MP3 с подписью и тегом #Фамилия_Имя.

Все функции бросают TgError с понятным по-русски текстом.
"""
from __future__ import annotations

import html
import json
import mimetypes
import re
import ssl
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

API = "https://api.telegram.org"
ALBUM_MAX = 10          # Telegram: не больше 10 файлов в одном альбоме
CAPTION_MAX = 1024


class TgError(Exception):
    """fatal=True — нет связи или неверный ключ (дальше слать бессмысленно)."""

    def __init__(self, text: str, fatal: bool = True) -> None:
        super().__init__(text)
        self.fatal = fatal


# ---------------------------------------------------------------- низкий уровень

def _call(token: str, method: str, params: dict | None = None,
          files: dict[str, tuple[str, bytes]] | None = None, timeout: float = 30) -> object:
    """Вызов метода Bot API. files: {поле: (имя_файла, байты)}."""
    if not token:
        raise TgError("Не указан ключ бота.")
    url = f"{API}/bot{token}/{method}"
    params = {k: v for k, v in (params or {}).items() if v is not None}
    if files:
        body, ctype = _multipart(params, files)
    else:
        body, ctype = json.dumps(params).encode("utf-8"), "application/json"
    req = urllib.request.Request(url, data=body, headers={"Content-Type": ctype})
    ctx = ssl.create_default_context()
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=timeout, context=ctx) as r:
                data = json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            try:
                data = json.loads(e.read().decode("utf-8"))
            except Exception:
                raise TgError(f"Telegram ответил ошибкой {e.code}.") from e
        except (urllib.error.URLError, OSError, TimeoutError) as e:
            raise TgError("Нет связи с Telegram. Проверьте интернет.") from e
        if data.get("ok"):
            return data.get("result")
        code = data.get("error_code")
        desc = str(data.get("description", ""))
        extra = data.get("parameters") or {}
        if extra.get("migrate_to_chat_id"):
            raise TgError("Группа в Telegram была преобразована (так бывает при включении "
                          "«Тем»). Преподавателю нужно заново нажать «Найти группу» и "
                          "пересоздать файл для студентов.")
        retry = extra.get("retry_after")
        if code == 429 and retry:
            if int(retry) > 30 or attempt >= 2:   # долго ждать — отложить до следующего раза
                raise TgError(f"Telegram просит подождать {int(retry)} сек. "
                              "Записи отправятся позже.")
            time.sleep(int(retry) + 1)
            continue
        raise _explain(code, desc)
    raise TgError("Telegram просит подождать. Попробуйте через минуту.")


def _explain(code: int | None, desc: str) -> TgError:
    d = desc.lower()
    if code == 401 or "unauthorized" in d:
        return TgError("Telegram не принял ключ бота. Проверьте его в @BotFather.")
    if "chat not found" in d:
        return TgError("Бот не видит группу. Добавьте его в группу заново.")
    if "not enough rights" in d or "need administrator rights" in d or "chat_admin_required" in d:
        return TgError("У бота нет прав в группе. Сделайте его администратором с правом "
                       "«Управление темами».")
    if "message thread not found" in d or "topic_deleted" in d or "topic_closed" in d:
        return TgError("Тема группы не найдена (удалена или закрыта).", fatal=False)
    if "bot was kicked" in d or "bot is not a member" in d:
        return TgError("Бота удалили из группы. Добавьте его обратно.")
    if "file is too big" in d or "too large" in d:
        return TgError("Файл слишком большой для Telegram.", fatal=False)
    if "forum" in d and "not" in d:
        return TgError("В группе не включены «Темы».")
    return TgError(f"Ошибка Telegram: {desc or code}", fatal=code is None or code >= 500)


def _multipart(params: dict, files: dict[str, tuple[str, bytes]]) -> tuple[bytes, str]:
    boundary = "----SpeakingLab" + uuid.uuid4().hex
    out = bytearray()
    for k, v in params.items():
        if isinstance(v, (dict, list)):
            v = json.dumps(v, ensure_ascii=False)
        out += (f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n"
                f"{v}\r\n").encode("utf-8")
    for field, (fname, data) in files.items():
        safe = fname.replace('"', "'")
        out += (f"--{boundary}\r\nContent-Disposition: form-data; name=\"{field}\"; "
                f"filename=\"{safe}\"\r\nContent-Type: {mimetypes.guess_type(fname)[0] or 'application/octet-stream'}\r\n\r\n").encode("utf-8")
        out += data + b"\r\n"
    out += f"--{boundary}--\r\n".encode("utf-8")
    return bytes(out), f"multipart/form-data; boundary={boundary}"


# ---------------------------------------------------------------- для режима преподавателя

def bot_info(token: str) -> dict:
    """getMe: {'id', 'username', 'first_name', ...}. Проверка, что ключ верный."""
    return _call(token, "getMe")  # type: ignore[return-value]


def find_chats(token: str) -> list[dict]:
    """Группы, в которые недавно добавили бота или где ему писали (по getUpdates за ~24 ч).

    Возвращает [{'id', 'title', 'type', 'is_forum'}], новые сверху.
    """
    updates: list[dict] = []
    offset = None
    for _ in range(20):                      # постранично, до 2000 последних событий
        page = _call(token, "getUpdates", {"limit": 100, "timeout": 0, "offset": offset,
                                           "allowed_updates": ["message", "my_chat_member"]})
        page = list(page or [])  # type: ignore[arg-type]
        updates += page
        if len(page) < 100:
            break
        offset = page[-1]["update_id"] + 1
    found: dict[int, dict] = {}
    for u in updates:
        for key in ("my_chat_member", "message", "edited_message"):
            chat = (u.get(key) or {}).get("chat")
            if chat and chat.get("type") in ("group", "supergroup"):
                found.pop(chat["id"], None)  # свежие — в конец
                found[chat["id"]] = {"id": chat["id"], "title": chat.get("title", ""),
                                     "type": chat["type"],
                                     "is_forum": bool(chat.get("is_forum"))}
        msg = u.get("message") or {}
        if msg.get("migrate_to_chat_id"):    # старая группа -> новая супергруппа
            old = msg["chat"]
            found.pop(old["id"], None)
            new_id = msg["migrate_to_chat_id"]
            found.setdefault(new_id, {"id": new_id, "title": old.get("title", ""),
                                      "type": "supergroup", "is_forum": False})
        if msg.get("migrate_from_chat_id"):  # то же событие со стороны новой супергруппы
            found.pop(msg["migrate_from_chat_id"], None)
    return list(reversed(list(found.values())))


def check_chat(token: str, chat_id: int) -> dict:
    """{'title', 'is_forum', 'is_admin', 'can_manage_topics'} — готова ли группа."""
    chat = _call(token, "getChat", {"chat_id": chat_id})
    me = bot_info(token)
    member = _call(token, "getChatMember", {"chat_id": chat_id, "user_id": me["id"]})
    status = member.get("status")  # type: ignore[union-attr]
    return {
        "title": chat.get("title", ""),  # type: ignore[union-attr]
        "is_forum": bool(chat.get("is_forum")),  # type: ignore[union-attr]
        "is_admin": status in ("administrator", "creator"),
        "can_manage_topics": status == "creator" or bool(member.get("can_manage_topics")),  # type: ignore[union-attr]
    }


# цвета значков тем, которые разрешает Telegram
_TOPIC_COLORS = [0x6FB9F0, 0x8EEE98, 0xFFD67E, 0xCB86DB, 0xFF93B2, 0xFB6F5F]


def create_topics(token: str, chat_id: int, groups: list[str],
                  existing: dict[str, int] | None = None) -> dict[str, int]:
    """Создать темы для групп, у которых их ещё нет. Возвращает полное соответствие
    группа -> message_thread_id (существующие сохраняются)."""
    result = dict(existing or {})
    for i, g in enumerate(groups):
        if g in result:
            continue
        try:
            topic = _call(token, "createForumTopic",
                          {"chat_id": chat_id, "name": g[:128],
                           "icon_color": _TOPIC_COLORS[i % len(_TOPIC_COLORS)]})
        except TgError as e:
            e.partial = result  # type: ignore[attr-defined]  # уже созданные — не терять
            raise
        result[g] = int(topic["message_thread_id"])  # type: ignore[index]
    return result


def delete_topic(token: str, chat_id: int, thread_id: int) -> bool:
    """Удалить тему ВМЕСТЕ со всеми сообщениями в ней. True — удалена,
    False — её уже не было в Telegram. Боту нужны права администратора
    с правом «Удаление сообщений»."""
    try:
        _call(token, "deleteForumTopic", {"chat_id": chat_id, "message_thread_id": thread_id})
        return True
    except TgError as e:
        if not e.fatal and "Тема" in str(e):
            return False
        if "нет прав" in str(e):
            raise TgError("У бота нет прав удалять темы. Временно сделайте его администратором "
                          "с правами «Управление темами» и «Удаление сообщений», удалите тему "
                          "и снимите права обратно.") from e
        raise


def send_test(token: str, chat_id: int, topics: dict[str, int] | None = None) -> None:
    """Пробное сообщение: в общий чат и (если есть) в каждую тему."""
    _call(token, "sendMessage", {"chat_id": chat_id, "text":
          "✅ Speaking Lab подключён. Сюда будут приходить записи студентов."})
    for g, thread in (topics or {}).items():
        _call(token, "sendMessage", {"chat_id": chat_id, "message_thread_id": thread,
                                     "text": f"Тема группы {g}: записи студентов будут здесь."})


# ---------------------------------------------------------------- отправка работы студента

def hashtag(text: str) -> str:
    """#Иванов_Иван — по тегу в Telegram можно найти все работы студента."""
    t = re.sub(r"[^\w]+", "_", text, flags=re.UNICODE).strip("_")
    return "#" + (t or "без_имени")


def _cut(text: str, n: int) -> str:
    text = str(text)
    return text if len(text) <= n else text[:n - 1] + "…"


def build_caption(meta: dict, items: list[dict]) -> str:
    """Подпись к работе. Поля обрезаются ДО экранирования, чтобы не порвать HTML."""
    e = html.escape
    name, group = _cut(meta.get("name", ""), 80), _cut(meta.get("group", ""), 40)
    head = [f"🎓 <b>{e(name)}</b> · {e(group)}",
            f"{e(_cut(meta.get('test', ''), 80))} · {e(_cut(meta.get('date', ''), 20))}"]
    tail = [f"{e(hashtag(name))} {e(hashtag(group))}"]
    missing = meta.get("missing") or []
    if missing:
        tail.insert(0, "⚠ Нет файла: " + e(_cut(", ".join(missing), 150)))
    body = []
    for i, it in enumerate(items, 1):
        dur = int(it.get("duration", 0))
        body.append(f"{i}. {e(_cut(it.get('title', ''), 60))} — {dur // 60}:{dur % 60:02d}"
                    f", попыток: {it.get('attempts', 1)}")
    shown = len(body)
    while body and len("\n".join(head + body + tail)) > CAPTION_MAX - 20:
        body.pop()                                   # слишком длинно — меньше строк
    if len(body) < shown:
        body.append(f"… и ещё {shown - len(body)}")
    return "\n".join(head + body + tail)


def send_report(token: str, chat_id: int, thread_id: int, meta: dict, report: bytes) -> None:
    _call(token, "sendDocument", {
        "chat_id": chat_id, "message_thread_id": thread_id,
        "caption": build_caption(meta, []), "parse_mode": "HTML",
    }, {"document": ("answers.txt", report)}, timeout=180)


def send_session(token: str, chat_id: int, thread_id: int | None, meta: dict,
                 files: list[tuple[Path, dict]], on_accepted=None,
                 done_albums: int = 0, on_album=None) -> None:
    """Send each album to the assigned topic and checkpoint accepted albums."""
    if not thread_id or not files:
        raise TgError("Для отправки нужны тема учебной группы и записи.")
    caption = build_caption(meta, [it for _, it in files])
    chunks = [files[i:i + ALBUM_MAX] for i in range(0, len(files), ALBUM_MAX)]
    for index in range(done_albums, len(chunks)):
        _send_album(token, chat_id, thread_id, meta, chunks[index],
                    caption if index == 0 else None)
        if on_album:
            on_album(index + 1)
    if on_accepted:
        on_accepted()


def _send_album(token: str, chat_id: int, thread_id: int | None, meta: dict,
                chunk: list[tuple[Path, dict]], caption: str | None) -> None:
    performer = meta.get("name", "")
    media, uploads = [], {}
    for j, (path, item) in enumerate(chunk):
        key = f"f{j}"
        uploads[key] = (path.name, path.read_bytes())
        m = {"type": "audio", "media": f"attach://{key}",
             "title": str(item.get("title", path.stem))[:64], "performer": performer[:64],
             "duration": int(item.get("duration", 0))}
        if caption and j == 0:
            m["caption"] = caption
            m["parse_mode"] = "HTML"
        media.append(m)
    if len(chunk) == 1:   # sendMediaGroup требует 2+ файла
        m = media[0]
        params = {"chat_id": chat_id, "message_thread_id": thread_id,
                  "title": m["title"], "performer": m["performer"],
                  "duration": m["duration"], "caption": m.get("caption"),
                  "parse_mode": m.get("parse_mode")}
        _call(token, "sendAudio", params, {"audio": uploads["f0"]}, timeout=180)
    else:
        _call(token, "sendMediaGroup",
              {"chat_id": chat_id, "message_thread_id": thread_id, "media": media},
              uploads, timeout=180)
