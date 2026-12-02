"""Общие данные Speaking Lab: пути, задания, настройки.

Файлы данных лежат в папке data рядом с программой (или рядом с app.py при
запуске из исходников). Записи студентов — в Документы\\Speaking Lab.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import sys
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path

APP_NAME = "Speaking Lab"

# Типы заданий: код -> (подпись, подготовка по умолчанию, лимит записи по умолчанию)
AUDIO_TASK_TYPES = ("listening", "listen_while_recording")
WRITTEN_TYPES = ("written", "choice")
AUDIO_LIMIT = 15 * 1024 * 1024
TASK_TYPES: dict[str, tuple[str, int, int]] = {
    "listening": ("Аудирование с устным ответом", 5, 0),
    "listen_while_recording": ("Устный ответ во время аудио", 5, 0),
    "written": ("Письменный ответ", 0, 0),
    "choice": ("Выбор одного ответа", 0, 0),
    "text": ("Прочитать текст", 5, 0),
    "sentences": ("Прочитать предложения", 5, 0),
    "topic": ("Высказывание на тему", 60, 180),
}


def app_dir() -> Path:
    """Папка программы: рядом с exe или корень проекта при запуске из исходников."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def data_dir() -> Path:
    """Рабочие файлы преподавателя: %APPDATA%\\Speaking Lab у exe, data\\ у исходников."""
    if getattr(sys, "frozen", False):
        base = Path(os.environ.get("APPDATA", str(Path.home())))
        d = base / APP_NAME
    else:
        d = app_dir() / "data"
    d.mkdir(parents=True, exist_ok=True)
    return d


# ---------------------------------------------------------------- exe для студентов
# Задания и настройки дописываются в конец копии exe:
#   <exe> <json> <длина json: 8 байт LE> <PAYLOAD_MAGIC>
# Загрузчик PyInstaller ищет свой архив с конца файла и такие хвосты пропускает.

PAYLOAD_MAGIC = b"TSTVCHK1"
_TAIL = 8 + len(PAYLOAD_MAGIC)
_payload_cache: dict | None | bool = False   # False = ещё не читали


def _split_payload(blob: bytes) -> tuple[bytes, dict | None]:
    """Разделить файл exe на исходный exe и встроенные данные (если есть)."""
    if len(blob) > _TAIL and blob.endswith(PAYLOAD_MAGIC):
        n = int.from_bytes(blob[-_TAIL:-len(PAYLOAD_MAGIC)], "little")
        start = len(blob) - _TAIL - n
        if 0 < n and start > 0:
            try:
                return blob[:start], json.loads(blob[start:start + n].decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                pass
    return blob, None


def _read_payload(exe: Path) -> dict | None:
    try:
        with exe.open("rb") as f:
            f.seek(0, 2)
            size = f.tell()
            if size <= _TAIL:
                return None
            f.seek(size - _TAIL)
            tail = f.read(_TAIL)
            if not tail.endswith(PAYLOAD_MAGIC):
                return None
            n = int.from_bytes(tail[:8], "little")
            if n <= 0 or n > size - _TAIL:
                return None
            f.seek(size - _TAIL - n)
            return json.loads(f.read(n).decode("utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None


def embedded() -> dict | None:
    """Встроенные в exe задания и настройки (только у exe для студентов)."""
    global _payload_cache
    if _payload_cache is False:
        _payload_cache = (_read_payload(Path(sys.executable))
                          if getattr(sys, "frozen", False) else None)
    return _payload_cache  # type: ignore[return-value]


def is_student_build() -> bool:
    return embedded() is not None


def default_base_exe() -> Path | None:
    """Чистый exe, из которого делается копия для студентов."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable)
    p = app_dir() / "dist" / APP_NAME / f"{APP_NAME}.exe"
    return p if p.exists() else None


def build_student_exe(dest: Path, ts: "TaskSet", s: "Settings",
                      base: Path | None = None) -> None:
    """Создать exe для студентов со встроенными заданиями и настройками почты."""
    base = base or default_base_exe()
    if base is None or not base.exists():
        raise FileNotFoundError("Не найден исходный exe программы. Соберите программу "
                                f"(build.ps1) или запускайте эту функцию из {APP_NAME}.exe.")
    clean, _ = _split_payload(base.read_bytes())
    student_settings = Settings.from_dict(asdict(s))
    student_settings.teacher_password = ""        # студенту хеш пароля ни к чему
    # в exe попадает только секрет выбранного способа отправки
    if student_settings.delivery != DELIVERY_EMAIL:
        student_settings.smtp_password = ""
    if student_settings.delivery != DELIVERY_TELEGRAM:
        student_settings.tg_token = ""
    if student_settings.delivery != DELIVERY_APPS_SCRIPT:
        student_settings.apps_script_token = ""
    payload = json.dumps({"version": 1, "build_id": uuid.uuid4().hex, "tasks": ts.to_dict(),
                          "settings": asdict(student_settings)},
                         ensure_ascii=False).encode("utf-8")
    tmp = dest.with_name(dest.name + ".tmp")
    with tmp.open("wb") as f:
        f.write(clean)
        f.write(payload)
        f.write(len(payload).to_bytes(8, "little"))
        f.write(PAYLOAD_MAGIC)
    tmp.replace(dest)


def recordings_dir() -> Path:
    docs = Path(os.environ.get("USERPROFILE", str(Path.home()))) / "Documents"
    d = docs / APP_NAME
    d.mkdir(parents=True, exist_ok=True)
    return d


TASKS_FILE = "tasks.json"
SETTINGS_FILE = "settings.json"


# ---------------------------------------------------------------- задания

@dataclass
class Task:
    title: str = "Новое задание"
    type: str = "text"            # ключ из TASK_TYPES
    instruction: str = ""         # что сделать, показывается над текстом
    content: str = ""             # сам текст / предложения (по строке) / тема
    prep_seconds: int = 5         # подготовка перед записью
    max_seconds: int = 0          # 0 = без лимита, студент сам жмёт «Закончить»
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:8])

    audio_data: str = ""
    audio_name: str = ""
    options: list[str] = field(default_factory=list)

    def validation_error(self) -> str:
        if self.type in AUDIO_TASK_TYPES and not self.audio_data:
            return "Загрузите аудиофайл."
        if self.type == "choice" and len(set(self.options)) < 2:
            return "Добавьте минимум два разных варианта."
        return ""

    @property
    def type_label(self) -> str:
        return TASK_TYPES.get(self.type, (self.type, 0, 0))[0]

    @classmethod
    def from_dict(cls, d: dict) -> "Task":
        known = {k: d[k] for k in cls.__dataclass_fields__ if k in d}
        t = cls(**known)
        t.prep_seconds = max(0, int(t.prep_seconds))
        t.max_seconds = max(0, int(t.max_seconds))
        return t


@dataclass
class TaskSet:
    title: str = "Тест по английскому"
    tasks: list[Task] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {"title": self.title, "tasks": [asdict(t) for t in self.tasks]}

    @classmethod
    def from_dict(cls, d: dict) -> "TaskSet":
        return cls(title=d.get("title", cls.title),
                   tasks=[Task.from_dict(x) for x in d.get("tasks", [])])


def load_tasks() -> TaskSet:
    emb = embedded()
    if emb is not None:
        return TaskSet.from_dict(emb.get("tasks", {}))
    p = data_dir() / TASKS_FILE
    if not p.exists():
        ts = sample_tasks()
        save_tasks(ts)
        return ts
    return TaskSet.from_dict(json.loads(p.read_text(encoding="utf-8")))


def save_tasks(ts: TaskSet) -> None:
    _write_json(data_dir() / TASKS_FILE, ts.to_dict())


def sample_tasks() -> TaskSet:
    return TaskSet(title="Тест по английскому (пример)", tasks=[
        Task(title="Read the text", type="text",
             instruction="Прочитайте текст вслух.",
             content=("London is the capital of Great Britain. It is one of the largest "
                      "cities in the world. Every year millions of tourists come to London "
                      "to see its famous sights: Big Ben, the Tower of London and "
                      "Buckingham Palace."),
             prep_seconds=5),
        Task(title="Read the sentences", type="sentences",
             instruction="Прочитайте предложения по порядку.",
             content=("I have been learning English for three years.\n"
                      "She would rather stay at home than go to the party.\n"
                      "If I had known about it, I would have helped you."),
             prep_seconds=5),
        Task(title="My hobby", type="topic",
             instruction="Расскажите о своём хобби (8–10 предложений).",
             content=("Talk about your hobby:\n"
                      "• what you do\n• when you started\n• why you like it"),
             prep_seconds=60, max_seconds=180),
    ])


# ---------------------------------------------------------------- настройки

DELIVERY_TELEGRAM = "telegram"
DELIVERY_EMAIL = "email"
DELIVERY_APPS_SCRIPT = "apps_script"


def valid_apps_script_url(url: str) -> bool:
    return bool(re.fullmatch(r"https://script\.google\.com/macros/s/[A-Za-z0-9_-]+/exec", url))


@dataclass
class Settings:
    delivery: str = DELIVERY_TELEGRAM    # куда слать записи: "telegram" | "email"

    # --- Telegram: группа с темами, по теме на каждую учебную группу
    tg_token: str = ""                   # ключ бота от @BotFather, хранится через obfuscate()
    tg_chat_id: int = 0                  # id Telegram-группы (супергруппа с темами)
    tg_chat_title: str = ""              # название группы — только для показа
    groups: list[str] = field(default_factory=list)       # учебные группы: ["ИВТ-21", ...]
    tg_topics: dict[str, int] = field(default_factory=dict)  # группа -> message_thread_id

    # --- почта
    apps_script_url: str = ""
    apps_script_token: str = ""
    teacher_email: str = ""              # куда слать записи
    smtp_host: str = "smtp.yandex.ru"
    smtp_port: int = 465                 # 465 = SSL, 587 = STARTTLS
    smtp_user: str = ""                  # ящик-отправитель (логин)
    smtp_password: str = ""              # пароль приложения, хранится через obfuscate()
    subject_template: str = "Speaking Lab: {name}, {group}, {date}"
    allow_rerecord: bool = True
    cleanup_after_send: bool = False
    test_attempt_limit: int = 0          # попыток пройти тест в одном профиле Windows
    max_attempts: int = 3                # 0 = без ограничений
    bitrate: int = 64                    # кбит/с, моно
    teacher_password: str = ""           # hash_password(); пусто = ещё не задан

    @classmethod
    def from_dict(cls, d: dict) -> "Settings":
        s = cls(**{k: d[k] for k in cls.__dataclass_fields__ if k in d})
        if s.subject_template.startswith("Тестовичок:"):   # старое название программы
            s.subject_template = APP_NAME + s.subject_template[len("Тестовичок"):]
        if "delivery" not in d and d.get("teacher_email"):
            s.delivery = DELIVERY_EMAIL      # старые настройки были только с почтой
        s.groups = [str(g).strip() for g in (s.groups or []) if str(g).strip()]
        s.tg_topics = {str(k): int(v) for k, v in (s.tg_topics or {}).items()}
        s.tg_chat_id = int(s.tg_chat_id or 0)
        return s

    @property
    def email_ready(self) -> bool:
        return bool(self.teacher_email and self.smtp_host and self.smtp_user
                    and self.smtp_password)

    @property
    def telegram_ready(self) -> bool:
        return bool(self.tg_token and self.tg_chat_id)

    @property
    def mail_ready(self) -> bool:
        """Отправка настроена (выбранным способом). Имя историческое."""
        if self.delivery == DELIVERY_TELEGRAM:
            return self.telegram_ready
        if self.delivery == DELIVERY_APPS_SCRIPT:
            return valid_apps_script_url(self.apps_script_url) and bool(self.apps_script_token)
        return self.email_ready

    @property
    def recipient(self) -> str:
        """Кому уходят записи — для привязки очереди к преподавателю."""
        if self.delivery == DELIVERY_TELEGRAM:
            return f"tg:{self.tg_chat_id}"
        if self.delivery == DELIVERY_APPS_SCRIPT:
            return "apps:" + self.apps_script_url
        return self.teacher_email

    def password_plain(self) -> str:
        return deobfuscate(self.smtp_password)

    def token_plain(self) -> str:
        return deobfuscate(self.tg_token)


def load_settings() -> Settings:
    emb = embedded()
    if emb is not None:
        return Settings.from_dict(emb.get("settings", {}))
    p = data_dir() / SETTINGS_FILE
    if not p.exists():
        s = Settings()
        save_settings(s)
        return s
    return Settings.from_dict(json.loads(p.read_text(encoding="utf-8")))


def save_settings(s: Settings) -> None:
    _write_json(data_dir() / SETTINGS_FILE, asdict(s))


# ---------------------------------------------------------------- утилиты

_KEY = b"testovichok-v1"


def obfuscate(plain: str) -> str:
    """Не шифрование, а защита от чтения «на глаз» в settings.json."""
    if not plain:
        return ""
    raw = plain.encode("utf-8")
    x = bytes(b ^ _KEY[i % len(_KEY)] for i, b in enumerate(raw))
    return "obf:" + base64.b64encode(x).decode("ascii")


def deobfuscate(stored: str) -> str:
    if not stored:
        return ""
    if not stored.startswith("obf:"):
        return stored
    x = base64.b64decode(stored[4:])
    return bytes(b ^ _KEY[i % len(_KEY)] for i, b in enumerate(x)).decode("utf-8")


def hash_password(pw: str) -> str:
    salt = uuid.uuid4().hex[:16]
    h = hashlib.sha256((salt + pw).encode("utf-8")).hexdigest()
    return f"{salt}${h}"


def check_password(pw: str, stored: str) -> bool:
    if not stored or "$" not in stored:
        return False
    salt, h = stored.split("$", 1)
    return hashlib.sha256((salt + pw).encode("utf-8")).hexdigest() == h


def safe_filename(s: str, limit: int = 60) -> str:
    bad = '<>:"/\\|?*\n\r\t'
    out = "".join("_" if c in bad else c for c in s).strip(" .")
    return (out or "без_имени")[:limit]


def _write_json(p: Path, data: dict) -> None:
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(p)
