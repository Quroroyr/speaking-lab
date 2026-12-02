"""Отправка записей преподавателю по SMTP и очередь неотправленных.

Каждая попытка студента — папка в Документы\\Speaking Lab:
    2026-11-25_14-30_Иванов Иван_ИВТ-21\\
        session.json        кто, когда, кому, какие задания и файлы; complete=true в конце
        01_Read the text.mp3
        ...
        .sent               появляется сразу после того, как сервер принял письмо
"""
from __future__ import annotations

import base64
import json
import logging
import smtplib
import ssl
import urllib.error
import urllib.request
import uuid
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from pathlib import Path

from . import telegram
from .config import (APP_NAME, DELIVERY_APPS_SCRIPT, DELIVERY_TELEGRAM, WRITTEN_TYPES,
                     Settings, deobfuscate, recordings_dir)

SENT_MARK = ".sent"
TG_PROGRESS = ".tg_progress"   # сколько альбомов работы уже ушло в Telegram
SESSION_FILE = "session.json"



class MailError(Exception):
    """Ошибка отправки с понятным человеку текстом.

    fatal=True — нет связи или не пускают в ящик: дальше по очереди слать бессмысленно.
    fatal=False — сервер отверг конкретное письмо: остальные можно пробовать.
    """

    def __init__(self, text: str, fatal: bool = True) -> None:
        super().__init__(text)
        self.fatal = fatal


def _connect(s: Settings, timeout: float = 30) -> smtplib.SMTP:
    if not s.mail_ready:
        raise MailError("Почта не настроена. Обратитесь к преподавателю.")
    ctx = ssl.create_default_context()
    smtp = None
    stage = "подключение к серверу"
    try:
        if int(s.smtp_port) == 465:
            stage = "подключение по TLS"
            smtp = smtplib.SMTP_SSL(s.smtp_host, int(s.smtp_port), timeout=timeout, context=ctx)
        else:
            smtp = smtplib.SMTP(s.smtp_host, int(s.smtp_port), timeout=timeout)
            stage = "переход на STARTTLS"
            smtp.starttls(context=ctx)
        stage = "приветствие сервера после шифрования (EHLO)"
        code, _ = smtp.ehlo()
        if code != 250:
            raise MailError(f"Сервер отклонил EHLO. Код SMTP {code}.")
        stage = "вход в ящик (AUTH)"
        password = s.password_plain()
        if s.smtp_host.strip().lower() == "smtp.gmail.com":
            password = "".join(password.split())
            smtp.login(s.smtp_user.strip(), password, initial_response_ok=False)
        else:
            smtp.login(s.smtp_user.strip(), password)
    except (OSError, MailError) as exc:
        if smtp is not None:
            smtp.close()
        if isinstance(exc, MailError):
            raise
        if isinstance(exc, smtplib.SMTPAuthenticationError):
            raise MailError(f"Сервер отклонил вход. Код SMTP {exc.smtp_code}. Проверьте логин и пароль приложения.") from exc
        if isinstance(exc, smtplib.SMTPResponseException):
            detail = f"код SMTP {exc.smtp_code}"
        else:
            detail = type(exc).__name__
        raise MailError(f"SMTP {s.smtp_host}:{s.smtp_port} — {stage}.\nОшибка: {detail}.") from exc
    return smtp


def _quit(smtp: smtplib.SMTP) -> None:
    try:
        smtp.quit()
    except Exception:
        pass


def _deliver(s: Settings, msg: EmailMessage, timeout: float = 30,
             on_accepted=None) -> None:
    """Отправить письмо; on_accepted вызывается сразу после приёма сервером, до QUIT."""
    smtp = _connect(s, timeout=timeout)
    try:
        smtp.send_message(msg)
    except smtplib.SMTPServerDisconnected as e:
        raise MailError("Связь с почтовым сервером оборвалась.") from e
    except smtplib.SMTPException as e:
        raise MailError(f"Сервер не принял письмо: {e}", fatal=False) from e
    except OSError as e:
        raise MailError("Связь с почтовым сервером оборвалась.") from e
    else:
        if on_accepted:
            on_accepted()
    finally:
        _quit(smtp)


def test_connection(s: Settings) -> None:
    """Проверить вход в ящик-отправитель. Бросает MailError."""
    _quit(_connect(s))


def send_test_email(s: Settings) -> None:
    """Отправить преподавателю пробное письмо без вложений."""
    msg = _base_message(s, f"{APP_NAME}: проверка почты")
    msg.set_content("Это пробное письмо. Если вы его видите, отправка записей работает.")
    _deliver(s, msg)


APPS_SCRIPT_MAX_BYTES = 10 * 1024 * 1024


def _post_to_apps_script(s: Settings, meta: dict, files: list[tuple[str, bytes]]) -> None:
    if not s.mail_ready or s.delivery != DELIVERY_APPS_SCRIPT:
        raise MailError("Укажите ссылку Apps Script с окончанием /exec и код UPLOAD_TOKEN.")
    if len(files) > 50 or sum(len(data) for _, data in files) > APPS_SCRIPT_MAX_BYTES:
        raise MailError("Лимит Apps Script на одну работу — 50 файлов общим размером до 10 МБ.", fatal=False)
    body = json.dumps({
        "token": deobfuscate(s.apps_script_token),
        "id": meta["submission_id"],
        "student": meta["name"],
        "group": meta["group"],
        "test": meta["test"],
        "files": [{"name": name, "base64": base64.b64encode(data).decode("ascii")}
                  for name, data in files],
    }).encode("utf-8")
    request = urllib.request.Request(s.apps_script_url, data=body,
                                     headers={"Content-Type": "application/json"})
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(request, timeout=45) as response:
            result = json.loads(response.read(8192))
    except urllib.error.HTTPError as exc:
        raise MailError(f"Apps Script вернул HTTP {exc.code}. Проверьте ссылку /exec и доступ «Anyone».") from exc
    except OSError as exc:
        raise MailError("Не удалось подключиться к Apps Script. Записи сохранены для повторной отправки.") from exc
    except ValueError as exc:
        raise MailError("Google вернул страницу вместо ответа скрипта. Проверьте доступ «Anyone».") from exc
    if isinstance(result, dict) and result.get("ok") is True and result.get("status") == "sent":
        return
    status = result.get("status") if isinstance(result, dict) else None
    error = {
        "unauthorized": "Код UPLOAD_TOKEN не совпадает с настройкой скрипта.",
        "busy": "Apps Script занят. Повторите отправку позже.",
        "mail_quota": "На сегодня исчерпана квота отправки Google.",
        "delivery_unknown": "Google не подтвердил доставку. Уточните у преподавателя, пришло ли письмо.",
        "attachment_size": "Вложения слишком большие для Apps Script.",
        "payload_size": "Данные слишком большие для Apps Script.",
    }.get(status if isinstance(status, str) else "", "Apps Script не подтвердил отправку. Проверьте журнал выполнений Google.")
    raise MailError(error, fatal=False)


def send_test_apps_script(s: Settings) -> None:
    _post_to_apps_script(s, {"submission_id": uuid.uuid4().hex, "name": "Пробное письмо",
                             "group": "Проверка", "test": APP_NAME},
                         [("answers.txt", "Проверка отправки Speaking Lab.".encode("utf-8"))])


def read_meta(session_dir: Path) -> dict:
    return json.loads((session_dir / SESSION_FILE).read_text(encoding="utf-8"))


def _attachment(session_dir: Path, name: str | None) -> Path | None:
    """Только MP3 из самой папки сессии — без путей наружу."""
    if not name:
        return None
    p = session_dir / Path(name).name
    if p.suffix.lower() != ".mp3" or not p.is_file():
        return None
    return p


def written_report(meta: dict) -> bytes | None:
    responses = []
    for index, item in enumerate(meta.get("items", []), 1):
        if item.get("type") in WRITTEN_TYPES:
            answer = item.get("answer", "")
            if not isinstance(answer, str) or not answer.strip():
                raise MailError(f"Отсутствует ответ на задание {index}.")
            responses.append(f"{index}. {item['title']}\n{answer}")
    if not responses:
        return None
    header = "\n".join(f"{label}: {meta.get(key, '')}" for label, key in (
        ("Студент", "name"), ("Группа", "group"), ("Тест", "test"), ("Дата", "date")))
    return (header + "\n\n" + "\n\n".join(responses) + "\n").encode("utf-8")


def _required_attachments(session_dir: Path, meta: dict) -> list[tuple[Path, dict]]:
    files = []
    for item in meta.get("items", []):
        if item.get("type") in WRITTEN_TYPES:
            continue
        path = _attachment(session_dir, item.get("file"))
        if path is None or not path.stat().st_size:
            title = item.get("title") or item.get("file") or "без названия"
            raise MailError(f"Не найдена запись задания «{title}». Работа не отправлена.")
        files.append((path, item))
    if not files and not meta.get("items"):
        raise MailError("В работе нет ответов.")
    return files


def send_session(s: Settings, session_dir: Path) -> None:
    """Serialize delivery of one submission across Windows processes."""
    import msvcrt

    with (session_dir / ".send.lock").open("a+b") as lock_file:
        lock_file.seek(0)
        try:
            msvcrt.locking(lock_file.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            raise MailError("Работа уже отправляется или папка записей занята. Повторите позже.") from exc
        if not (session_dir / SENT_MARK).exists():
            meta = read_meta(session_dir)
            _send_session(s, session_dir, meta)
            if meta.get("cleanup_after_send") is True and (session_dir / SENT_MARK).is_file():
                _cleanup_submission(session_dir, meta)


def _mark_sent(session_dir: Path) -> None:
    (session_dir / SENT_MARK).write_text(formatdate(localtime=True), encoding="utf-8")


def _cleanup_submission(session_dir: Path, meta: dict) -> None:
    # Удаляем только файлы этой работы. Метка .sent и счётчик попыток сохраняются.
    if session_dir.resolve().parent != session_dir.parent.resolve():
        return
    names = {"answers.txt", TG_PROGRESS, SESSION_FILE}
    for item in meta.get("items", []):
        name = item.get("file")
        if isinstance(name, str) and Path(name).name == name and Path(name).suffix.lower() == ".mp3":
            names.add(name)
    for name in names:
        try:
            (session_dir / name).unlink(missing_ok=True)
        except OSError:
            logging.getLogger(__name__).warning("Could not remove sent submission file: %s", name)


def _send_session(s: Settings, session_dir: Path, meta: dict) -> None:
    if meta.get("to") != s.recipient:
        raise MailError("Эта запись сделана для другого преподавателя или до настройки "
                        "отправки — она остаётся в папке.", fatal=False)
    if s.delivery == DELIVERY_TELEGRAM:
        _send_session_telegram(s, session_dir, meta)
        return
    if s.delivery == DELIVERY_APPS_SCRIPT:
        files = [(path.name, path.read_bytes()) for path, _ in _required_attachments(session_dir, meta)]
        report = written_report(meta)
        if report is not None:
            files.append(("answers.txt", report))
        if "submission_id" not in meta:
            meta = dict(meta, submission_id=uuid.uuid5(uuid.NAMESPACE_URL, str(session_dir.resolve())).hex)
        _post_to_apps_script(s, meta, files)
        _mark_sent(session_dir)
        return
    try:
        subject = s.subject_template.format(
            name=meta.get("name", ""), group=meta.get("group", ""),
            date=meta.get("date", ""), test=meta.get("test", ""))
    except (KeyError, IndexError, ValueError):
        subject = f"{APP_NAME}: {meta.get('name', '')}, {meta.get('group', '')}"
    msg = _base_message(s, subject)

    lines = [
        f"Студент: {meta.get('name', '')}",
        f"Группа: {meta.get('group', '')}",
        f"Тест: {meta.get('test', '')}",
        f"Дата: {meta.get('date', '')}",
        "",
        "Записи:",
    ]
    files = _required_attachments(session_dir, meta)
    for i, (path, item) in enumerate(files, 1):
        dur = int(item.get("duration", 0))
        attempts = item.get("attempts", 1)
        lines.append(f"{i}. {item.get('title', '')} — {path.name}, "
                     f"{dur // 60}:{dur % 60:02d}, попыток: {attempts}")
    lines += ["", f"Письмо отправлено программой «{APP_NAME}»."]
    msg.set_content("\n".join(lines))

    for p, _ in files:
        msg.add_attachment(p.read_bytes(), maintype="audio", subtype="mpeg", filename=p.name)

    report = written_report(meta)
    if report is not None:
        msg.add_attachment(report.decode("utf-8"), subtype="plain", filename="answers.txt")
    _deliver(s, msg, timeout=120, on_accepted=lambda: _mark_sent(session_dir))


def _send_session_telegram(s: Settings, session_dir: Path, meta: dict) -> None:
    """Deliver only complete submissions to their assigned topic."""
    if not s.telegram_ready:
        raise MailError("Отправка в Telegram не настроена. Обратитесь к преподавателю.")
    thread = s.tg_topics.get(meta.get("group", ""))
    if not thread:
        raise MailError("Для вашей группы не настроена тема. Записи сохранены на компьютере.")
    files = _required_attachments(session_dir, meta)
    report = written_report(meta)
    progress_file = session_dir / TG_PROGRESS
    try:
        progress = json.loads(progress_file.read_text(encoding="utf-8"))
        done = max(0, int(progress["albums"]))
        report_sent = bool(progress.get("report_sent"))
    except (OSError, ValueError, KeyError, TypeError):
        done, report_sent = 0, False

    def save_progress(n: int) -> None:   # ушедшие альбомы при повторе не дублируются
        temporary = progress_file.with_suffix(".tmp")
        temporary.write_text(json.dumps({"albums": n, "report_sent": report_sent}), encoding="utf-8")
        temporary.replace(progress_file)

    try:
        if files:
            telegram.send_session(s.token_plain(), s.tg_chat_id, thread, meta, files,
                                  done_albums=done, on_album=save_progress)
        if report is not None and not report_sent:
            telegram.send_report(s.token_plain(), s.tg_chat_id, thread, meta, report)
            report_sent = True
            save_progress((len(files) + telegram.ALBUM_MAX - 1) // telegram.ALBUM_MAX)
        _mark_sent(session_dir)
    except telegram.TgError as e:
        raise MailError(str(e), fatal=e.fatal) from e


def pending_sessions(s: Settings | None = None, build_id: str | None = None) -> list[Path]:
    """Законченные, но ещё не отправленные попытки.

    Если передать настройки — только те, что записаны для этого же преподавателя
    (у студента может быть несколько exe от разных преподавателей).
    """
    root = recordings_dir()
    out = []
    for d in root.iterdir():
        if not d.is_dir() or (d / SENT_MARK).exists() or not (d / SESSION_FILE).exists():
            continue
        try:
            meta = read_meta(d)
        except (OSError, ValueError):
            continue
        if build_id is not None and meta.get("build_id") != build_id:
            continue
        if not meta.get("complete"):
            continue
        if s is not None and meta.get("to") != s.recipient:
            continue
        out.append(d)
    return sorted(out)


def send_pending(s: Settings, sessions: list[Path] | None = None) -> tuple[int, list[str]]:
    """Дослать очередь. Возвращает (сколько ушло, ошибки)."""
    ok, errors = 0, []
    for d in (pending_sessions(s) if sessions is None else sessions):
        try:
            send_session(s, d)
            ok += 1
        except MailError as e:
            errors.append(f"{d.name}: {e}")
            if e.fatal:
                break  # нет сети или не пускают — дальше пробовать бессмысленно
        except Exception as e:  # битая папка не должна стопорить остальные
            errors.append(f"{d.name}: {e}")
    return ok, errors


def _base_message(s: Settings, subject: str) -> EmailMessage:
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = f"{APP_NAME} <{s.smtp_user}>"
    msg["To"] = s.teacher_email
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid(domain=s.smtp_user.split("@")[-1] or None)
    return msg
