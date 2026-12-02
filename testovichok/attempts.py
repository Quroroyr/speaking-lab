"""Локальный счётчик запусков студенческих сборок."""
from __future__ import annotations

import os
import sqlite3
from contextlib import closing
from pathlib import Path

from . import config

EXHAUSTED = "Все попытки для этого теста использованы. За новой попыткой обратитесь к преподавателю."


class AttemptError(Exception):
    """Не удалось прочитать или сохранить счётчик."""


def policy() -> tuple[str, int] | None:
    payload = config.embedded()
    if payload is None:
        return None
    limit = int(payload.get("settings", {}).get("test_attempt_limit", 0))
    build_id = payload.get("build_id")
    if limit > 0 and build_id:
        return build_id, limit
    return None


def _database() -> Path:
    root = Path(os.environ.get("LOCALAPPDATA") or Path.home())
    return root / config.APP_NAME / "attempts.sqlite3"


def _used(claim: bool) -> tuple[int, int] | None:
    limits = policy()
    if limits is None:
        return None
    build_id, limit = limits
    path = _database()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(path, timeout=5)) as db, db:
            if claim:
                db.execute("BEGIN IMMEDIATE")
            db.execute("CREATE TABLE IF NOT EXISTS attempts (build TEXT PRIMARY KEY, used INTEGER NOT NULL)")
            row = db.execute("SELECT used FROM attempts WHERE build = ?", (build_id,)).fetchone()
            used = row[0] if row else 0
            if claim and used < limit:
                db.execute("INSERT OR REPLACE INTO attempts VALUES (?, ?)", (build_id, used + 1))
            return used, limit
    except (OSError, sqlite3.Error) as exc:
        raise AttemptError("Не удалось открыть счётчик попыток. Обратитесь к преподавателю.") from exc


def remaining() -> int | None:
    counts = _used(claim=False)
    return None if counts is None else max(0, counts[1] - counts[0])


def claim() -> bool:
    counts = _used(claim=True)
    return counts is None or counts[0] < counts[1]
