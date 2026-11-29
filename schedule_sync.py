"""
Модуль живой синхронизации расписания AIU COMSE-26B из Google Sheets.
Автоматически выгружает расписание группы COMSE-26B и определяет ТОЧНЫЕ изменения
(смена кабинета, перенос или отмена пары, смена преподавателя) вместо спама общими хешами.
"""
import csv
import io
import json
import logging
import os
import re
from datetime import datetime
from typing import Dict, List, Tuple
from urllib.request import Request, urlopen

logger = logging.getLogger("ScheduleSync")

def sheet_id() -> str:
    """ID Google-таблицы с расписанием: только из .env (GOOGLE_SHEET_ID), в коде его нет."""
    return (os.getenv("GOOGLE_SHEET_ID") or "").strip()

DAYS_GIDS = {
    0: ("Понедельник", "1558763581"),
    1: ("Вторник", "744359869"),
    2: ("Среда", "1475112883"),
    3: ("Четверг", "63838362"),
    4: ("Пятница", "830486508"),
    5: ("Суббота", "1830844596"),
}

CACHE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "schedule_cache.json")

def fetch_sheet_csv(gid: str, timeout: int = 15) -> str:
    url = f"https://docs.google.com/spreadsheets/d/{sheet_id()}/export?format=csv&gid={gid}"
    req = Request(url, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"})
    with urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8")


def parse_day_lessons_for_comse26b(day_name: str, gid: str) -> List[Dict[str, str]]:
    """Парсит пары конкретно для COMSE-26B с учетом потоковых лекций."""
    content = fetch_sheet_csv(gid)
    reader = csv.reader(io.StringIO(content))
    rows = list(reader)
    if not rows:
        return []

    # Поиск строки со звонками
    header_idx = None
    for idx, r in enumerate(rows[:5]):
        for c in r:
            if "08.00" in c or "08:00" in c:
                header_idx = idx
                break
        if header_idx is not None:
            break

    if header_idx is None:
        header_idx = 3 if len(rows) > 3 else 0

    header_row = rows[header_idx]

    # Поиск строк групп COMSE-26A и COMSE-26B
    a_row, b_row = None, None
    for r in rows:
        c0 = r[0].strip().upper().replace(" ", "") if len(r) > 0 else ""
        c1 = r[1].strip().upper().replace(" ", "") if len(r) > 1 else ""
        if "COMSE-26A" in c0 or "COMSE26A" in c0 or "26AGROUP" in c1:
            a_row = r
        elif "COMSE-26B" in c0 or "COMSE26B" in c0 or "26BGROUP" in c1:
            b_row = r

    lessons = []
    checked_cols = set()

    for col_idx in range(1, len(header_row)):
        if col_idx in checked_cols:
            continue

        raw_b = b_row[col_idx].strip() if b_row and col_idx < len(b_row) else ""
        raw_a = a_row[col_idx].strip() if a_row and col_idx < len(a_row) else ""

        cell_text = ""
        # Если есть индивидуальная запись для B — берем ее
        if raw_b and "LUNCH" not in raw_b.upper() and raw_b != "COMSE-26 B group":
            cell_text = raw_b
        # Иначе проверяем потоковые общие лекции из строки A
        elif raw_a and "LUNCH" not in raw_a.upper():
            a_upper = raw_a.upper()
            stream_keywords = [
                "RUSSIAN", "РУССК", "CALCULUS", "МАТАН", "LINEAR ALGEBRA", "ЛИНАЛ",
                "PHYSICAL EDUCATION", "ФИЗКУЛЬТУРА", "ENGLISH", "АНГЛ", "MANAS", "МАНАС", "ADVISOR HOUR"
            ]
            if any(k in a_upper for k in stream_keywords):
                cell_text = raw_a

        if not cell_text:
            continue

        time_str = header_row[col_idx].strip() if col_idx < len(header_row) else f"Пара {col_idx}"
        checked_cols.add(col_idx + 1)

        # Выделение предмета, преподавателя и аудитории
        lines = [l.strip() for l in cell_text.split("\n") if l.strip()]
        subject = lines[0] if lines else cell_text
        details = " | ".join(lines[1:]) if len(lines) > 1 else ""

        rooms = re.findall(r"\b(?:[A-Z]\s*\d{3}|LAB\d*|\d+LAB|BIGLAB|Sport\s*Hall|Web-based)\b", cell_text, re.IGNORECASE)
        room_str = " / ".join(dict.fromkeys(rooms)) if rooms else ""

        lessons.append({
            "time": time_str,
            "subject": subject,
            "room": room_str,
            "details": details,
            "raw": " ".join(cell_text.split()),
        })

    return lessons


def sync_schedule_data() -> Tuple[bool, str]:
    """
    Проверяет онлайн-расписание Google Sheets ТОЛЬКО для группы COMSE-26B.
    Возвращает (has_changes, report_text):
    - Если изменений нет: has_changes=False (алерты не отправляются).
    - Если изменения есть: has_changes=True с детальным описанием что конкретно поменялось.
    """
    if not sheet_id():
        return False, "Google-таблица с расписанием не настроена (GOOGLE_SHEET_ID в .env)."

    cache = {}
    if os.path.exists(CACHE_FILE):
        try:
            with open(CACHE_FILE, "r", encoding="utf-8") as f:
                cache = json.load(f)
        except Exception as e:
            logger.warning("Не удалось прочитать кэш расписания: %s", e)

    old_schedules = cache.get("comse26b_schedule", {})
    new_schedules = {}
    diff_reports = []

    for day_idx, (day_name, gid) in DAYS_GIDS.items():
        try:
            day_lessons = parse_day_lessons_for_comse26b(day_name, gid)
            new_schedules[str(day_idx)] = day_lessons

            # При первом запуске инициализируем кэш без ложной тревоги
            if str(day_idx) not in old_schedules:
                continue

            old_lessons = old_schedules[str(day_idx)]
            day_diffs = []

            old_map = {l["subject"]: l for l in old_lessons}
            new_map = {l["subject"]: l for l in day_lessons}

            # 1. Проверяем изменения аудитории, преподавателя или отмену
            for subj, old_l in old_map.items():
                if subj not in new_map:
                    day_diffs.append(f"• **{subj}** ({old_l['time']}): пара отменена или перенесена")
                else:
                    new_l = new_map[subj]
                    if old_l["raw"] != new_l["raw"]:
                        if old_l.get("room") != new_l.get("room") and new_l.get("room"):
                            day_diffs.append(
                                f"• **{subj}** ({new_l['time']}): аудитория изменена с `{old_l.get('room') or 'не указана'}` на `{new_l['room']}`"
                            )
                        else:
                            day_diffs.append(
                                f"• **{subj}** ({new_l['time']}): информация обновлена ({new_l['details'] or new_l['raw']})"
                            )

            # 2. Проверяем добавление новых пар
            for subj, new_l in new_map.items():
                if subj not in old_map:
                    room_info = f" (ауд. `{new_l['room']}`)" if new_l.get("room") else ""
                    day_diffs.append(f"• Добавлена новая пара: **{subj}** в {new_l['time']}{room_info}")

            if day_diffs:
                diff_reports.append(f"📅 **{day_name.upper()}:**\n" + "\n".join(day_diffs))

        except Exception as e:
            logger.error("Ошибка при проверке листа %s (gid=%s): %s", day_name, gid, e)

    # Сохраняем актуальный снимок расписания COMSE-26B
    cache["comse26b_schedule"] = new_schedules
    cache["last_check"] = datetime.now().isoformat()
    try:
        with open(CACHE_FILE, "w", encoding="utf-8") as f:
            json.dump(cache, f, ensure_ascii=False, indent=2)
    except Exception as e:
        logger.error("Ошибка сохранения кэша: %s", e)

    if diff_reports:
        full_report = "Обнаружены точные изменения в расписании COMSE-26B:\n\n" + "\n\n".join(diff_reports)
        return True, full_report

    return False, "В расписании группы COMSE-26B изменений нет (все пары и аудитории актуальны)."


if __name__ == "__main__":
    import sys
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    logging.basicConfig(level=logging.INFO)
    changed, msg = sync_schedule_data()
    print("Changed:", changed)
    print("Report:\n", msg)
