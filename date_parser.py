"""
Модуль парсинга дат и временных интервалов для гибкой генерации дайджестов.
Поддерживает русскоязычные запросы:
  - "21.09", "02.10", "21.09.2026"
  - "21.09 - 25.09" (диапазон)
  - "вчера", "сегодня"
  - "прошлая неделя", "за прошлую неделю"
  - "эта неделя", "за эту неделю"
  - "за 3 дня", "за 7 дней", "за неделю"
"""

import re
from datetime import datetime, time, timedelta
from typing import Optional, Tuple


MONTHS_RU = {
    1: "января", 2: "февраля", 3: "марта", 4: "апреля",
    5: "мая", 6: "июня", 7: "июля", 8: "августа",
    9: "сентября", 10: "октября", 11: "ноября", 12: "декабря"
}


def parse_date_period(query: str, ref_dt: Optional[datetime] = None) -> Tuple[Optional[datetime], Optional[datetime], str]:
    """
    Парсит текстовый запрос и возвращает:
      (start_dt, end_dt, description_label)
    Все даты возвращаются с локальным tzinfo.
    Если запрос задает только лимит сообщений (например, "500"), возвращает (None, None, label).
    """
    if ref_dt is None:
        ref_dt = datetime.now().astimezone()
    else:
        if ref_dt.tzinfo is None:
            ref_dt = ref_dt.astimezone()

    tz = ref_dt.tzinfo
    current_year = ref_dt.year

    raw = query.strip().lower()
    # Убираем префиксы команд
    prefixes = [
        "/digest", "/сводка", "/summary", "/саммари",
        "/hw", "/дедлайны", "/календарь", "/пары", "/расписание",
        "сделай сводку", "сделай саммари",
        "саммари", "summary", "сводка", "дайджест",
        "че там", "что там", "че было", "что было",
        "дедлайны", "дедлайн", "дз", "инфа", "итоги", "за"
    ]
    for prefix in prefixes:
        if raw.startswith(prefix + " "):
            raw = raw[len(prefix):].strip()
        elif raw == prefix:
            raw = ""

    # 1. "сегодня"
    if raw in ["сегодня", "today"]:
        start_dt = datetime.combine(ref_dt.date(), time.min).replace(tzinfo=tz)
        end_dt = ref_dt
        label = f"за сегодня ({ref_dt.day} {MONTHS_RU[ref_dt.month]} {ref_dt.year})"
        return start_dt, end_dt, label

    # 2. "завтра" / "на завтра" (для дедлайнов и домашек)
    if raw in ["завтра", "tomorrow", "на завтра", "назавтра"]:
        tomorrow_date = ref_dt.date() + timedelta(days=1)
        # Ищем в переписке за последнюю неделю сообщения о дедлайнах на завтра
        start_dt = datetime.combine(ref_dt.date() - timedelta(days=7), time.min).replace(tzinfo=tz)
        end_dt = ref_dt
        label = f"дедлайны на завтра ({tomorrow_date.day} {MONTHS_RU[tomorrow_date.month]} {tomorrow_date.year})"
        return start_dt, end_dt, label

    # 2.1. "на неделю" / "на эту неделю" (будущие дедлайны)
    if raw in ["на неделю", "на эту неделю", "на 7 дней", "вперед на неделю"]:
        end_target = ref_dt.date() + timedelta(days=7)
        start_dt = datetime.combine(ref_dt.date() - timedelta(days=7), time.min).replace(tzinfo=tz)
        end_dt = ref_dt
        label = f"дедлайны на неделю вперед (до {end_target.strftime('%d.%m.%Y')})"
        return start_dt, end_dt, label

    # 3. "вчера"
    if raw in ["вчера", "yesterday"]:
        yesterday_date = ref_dt.date() - timedelta(days=1)
        start_dt = datetime.combine(yesterday_date, time.min).replace(tzinfo=tz)
        end_dt = datetime.combine(yesterday_date, time.max).replace(tzinfo=tz)
        label = f"за вчера ({yesterday_date.day} {MONTHS_RU[yesterday_date.month]} {yesterday_date.year})"
        return start_dt, end_dt, label

    # 4. "прошлая неделя" / "прошлую неделю"
    if "прошл" in raw and "недел" in raw:
        # Понедельник текущей недели
        current_monday = ref_dt.date() - timedelta(days=ref_dt.weekday())
        prev_monday = current_monday - timedelta(days=7)
        prev_sunday = prev_monday + timedelta(days=6)
        start_dt = datetime.combine(prev_monday, time.min).replace(tzinfo=tz)
        end_dt = datetime.combine(prev_sunday, time.max).replace(tzinfo=tz)
        label = f"за прошлую неделю ({prev_monday.strftime('%d.%m')} - {prev_sunday.strftime('%d.%m.%Y')})"
        return start_dt, end_dt, label

    # 5. "эта неделя" / "эту неделю" / "текущая неделя"
    if "эт" in raw and "недел" in raw or "текущ" in raw and "недел" in raw:
        current_monday = ref_dt.date() - timedelta(days=ref_dt.weekday())
        start_dt = datetime.combine(current_monday, time.min).replace(tzinfo=tz)
        end_dt = ref_dt
        label = f"за текущую неделю (с {current_monday.strftime('%d.%m')} по сегодня)"
        return start_dt, end_dt, label

    # 6. "за 2 недели" / "2 недели"
    if "2 недел" in raw or "две недел" in raw:
        start_date = ref_dt.date() - timedelta(days=14)
        start_dt = datetime.combine(start_date, time.min).replace(tzinfo=tz)
        end_dt = ref_dt
        label = f"за последние 2 недели ({start_date.strftime('%d.%m')} - {ref_dt.strftime('%d.%m.%Y')})"
        return start_dt, end_dt, label

    # 7. "неделя" / "последняя неделя" / "за 7 дней"
    if raw in ["неделю", "неделя", "последние 7 дней", "7 дней", "за неделю"]:
        start_date = ref_dt.date() - timedelta(days=7)
        start_dt = datetime.combine(start_date, time.min).replace(tzinfo=tz)
        end_dt = ref_dt
        label = f"за последние 7 дней ({start_date.strftime('%d.%m')} - {ref_dt.strftime('%d.%m.%Y')})"
        return start_dt, end_dt, label

    # 8. "за N дней" / "N дней"
    days_match = re.search(r"(\d+)\s*(?:дня|дней|день)", raw)
    if days_match:
        n_days = int(days_match.group(1))
        start_date = ref_dt.date() - timedelta(days=n_days)
        start_dt = datetime.combine(start_date, time.min).replace(tzinfo=tz)
        end_dt = ref_dt
        label = f"за последние {n_days} дн. ({start_date.strftime('%d.%m')} - {ref_dt.strftime('%d.%m.%Y')})"
        return start_dt, end_dt, label

    # 7. Диапазон дат: "21.09 - 25.09" или "21.09.2026 - 25.09.2026"
    range_match = re.search(r"(\d{1,2})[./](\d{1,2})(?:[./](\d{4}))?\s*[-–—]\s*(\d{1,2})[./](\d{1,2})(?:[./](\d{4}))?", raw)
    if range_match:
        d1, m1, y1, d2, m2, y2 = range_match.groups()
        year1 = int(y1) if y1 else current_year
        year2 = int(y2) if y2 else current_year
        dt1 = datetime(year1, int(m1), int(d1)).date()
        dt2 = datetime(year2, int(m2), int(d2)).date()
        start_dt = datetime.combine(dt1, time.min).replace(tzinfo=tz)
        end_dt = datetime.combine(dt2, time.max).replace(tzinfo=tz)
        label = f"за период с {dt1.strftime('%d.%m.%Y')} по {dt2.strftime('%d.%m.%Y')}"
        return start_dt, end_dt, label

    # 8. Одиночная дата: "21.09", "02.10", "21.09.2026"
    single_date_match = re.search(r"(\d{1,2})[./](\d{1,2})(?:[./](\d{4}))?", raw)
    if single_date_match:
        d, m, y = single_date_match.groups()
        year = int(y) if y else current_year
        day = int(d)
        month = int(m)
        target_date = datetime(year, month, day).date()
        start_dt = datetime.combine(target_date, time.min).replace(tzinfo=tz)
        end_dt = datetime.combine(target_date, time.max).replace(tzinfo=tz)
        label = f"за {day} {MONTHS_RU.get(month, f'месяц {month}')} {year}"
        return start_dt, end_dt, label

    # 9. Число сообщений: "500", "1000"
    if raw.isdigit():
        count = int(raw)
        return None, None, f"последние {count} сообщений"

    # По умолчанию — последние 24 часа
    start_dt = ref_dt - timedelta(hours=24)
    end_dt = ref_dt
    return start_dt, end_dt, "за последние 24 часа"
