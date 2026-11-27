"""
Время Бишкека и вспомогательные функции для работы со временем.

Бот работает на VPS в Амстердаме, поэтому «локальное» время сервера использовать нельзя:
все даты для пользователей считаются по Бишкеку (UTC+6, без перехода на летнее время).
"""

import json
import os
import tempfile
from datetime import date, datetime, timedelta, timezone
from typing import Any, Optional

BISHKEK_TZ = timezone(timedelta(hours=6), name="Asia/Bishkek")


def bishkek_now() -> datetime:
    return datetime.now(BISHKEK_TZ)


def to_bishkek(dt: datetime) -> datetime:
    """Переводит любое время в часовой пояс Бишкека (наивное считается UTC, как у Telegram)."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(BISHKEK_TZ)


def _pacific_offset(utc_dt: datetime) -> timedelta:
    """
    Смещение тихоокеанского времени (по нему Google сбрасывает дневные лимиты API).
    Правило США: летнее время со 2-го воскресенья марта 02:00 до 1-го воскресенья ноября 02:00.
    """
    year = utc_dt.year

    def nth_sunday(month: int, n: int) -> date:
        d = date(year, month, 1)
        d += timedelta(days=(6 - d.weekday()) % 7)
        return d + timedelta(weeks=n - 1)

    dst_start = datetime.combine(nth_sunday(3, 2), datetime.min.time(), tzinfo=timezone.utc) + timedelta(hours=10)
    dst_end = datetime.combine(nth_sunday(11, 1), datetime.min.time(), tzinfo=timezone.utc) + timedelta(hours=9)
    return timedelta(hours=-7) if dst_start <= utc_dt < dst_end else timedelta(hours=-8)


def pacific_day(now: Optional[datetime] = None) -> str:
    """Дата по тихоокеанскому времени в формате YYYY-MM-DD (сутки квоты Gemini)."""
    utc_now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    return (utc_now + _pacific_offset(utc_now)).date().isoformat()


def next_pacific_midnight(now: Optional[datetime] = None) -> datetime:
    """Момент (UTC) следующей полуночи по тихоокеанскому времени — сброс дневной квоты."""
    utc_now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    offset = _pacific_offset(utc_now)
    local = utc_now + offset
    next_local_midnight = datetime.combine(local.date() + timedelta(days=1), datetime.min.time(), tzinfo=timezone.utc)
    return next_local_midnight - offset


def atomic_write_json(path: str, data: Any) -> None:
    """
    Записывает JSON атомарно: сначала во временный файл, потом подмена.
    Если процесс оборвётся посреди записи, старый файл останется целым.
    """
    directory = os.path.dirname(os.path.abspath(path)) or "."
    fd, tmp_path = tempfile.mkstemp(prefix=".tmp_", suffix=".json", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
        os.replace(tmp_path, path)
    except Exception:
        try:
            os.remove(tmp_path)
        except OSError:
            pass
        raise


def read_json(path: str, default: Any) -> Any:
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default
