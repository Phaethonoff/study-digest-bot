"""
Расписание учебных занятий для групп COMSE-26A и COMSE-26B (Осень 2026-2027)
Международный Университет «Ала-Тоо» (AIU, Бишкек)
Синхронизация звонков с учетом 5-минутных перемен внутри пар.
Имена преподавателей хранятся вне репозитория, в teachers.json (образец: teachers.example.json).
По умолчанию используется подгруппа COMSE-26B.
"""
from datetime import date as date_cls, datetime, timedelta
from typing import Optional, Tuple, Dict, Any, List
import difflib
import json
import os
import re

from timeutil import BISHKEK_TZ

# Имена преподавателей не лежат в git: они в teachers.json рядом с ботом
# (файл в .gitignore, образец ключей: teachers.example.json). Без файла поля пустые.
TEACHERS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "teachers.json")


def _load_teachers(path: str = TEACHERS_FILE) -> Dict[str, str]:
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    return {str(k): str(v) for k, v in data.items()} if isinstance(data, dict) else {}


TEACHERS: Dict[str, str] = _load_teachers()


def T(key: str) -> str:
    """Имя преподавателя по ключу из teachers.json (пустая строка, если не задано)."""
    return TEACHERS.get(key, "")


# =========================================================================
# 1. РАСПИСАНИЕ COMSE-26B (По умолчанию)
# =========================================================================
SCHEDULE_COMSE_26B = {
    0: {  # Понедельник
        "day_name": "Понедельник",
        "lessons": [
            (
                "08:00–08:40 • 08:45–09:25 • 09:30–10:10",
                "★ Русский язык",
                "B101 / B102 / B103 / B104",
                T("russian_stream")
            ),
        ]
    },
    1: {  # Вторник
        "day_name": "Вторник",
        "lessons": [
            (
                "08:00–08:40 • 08:45–09:25",
                "Introduction to Eng & CS",
                "B103",
                T("cs")
            ),
            (
                "09:30–10:10 • 10:15–10:55",
                "★ География Кыргызстана",
                "B201",
                T("geo")
            ),
            (
                "11:00–11:40 • 11:45–12:25",
                "★ Физкультура (PE)",
                "Sport Hall",
                T("pe")
            ),
        ]
    },
    2: {  # Среда
        "day_name": "Среда",
        "lessons": [
            (
                "08:00–08:40 • 08:45–09:25",
                "Introduction to Eng & CS",
                "B101",
                T("cs")
            ),
            (
                "09:30–10:10 • 10:15–10:55",
                "Calculus I (Матан)",
                "B101 / B102 / B103 / B104",
                T("matan_lessons")
            ),
            (
                "11:00–11:40 • 11:45–12:25",
                "Programming language (Java)",
                "B111 LAB",
                T("java")
            ),
        ]
    },
    3: {  # Четверг
        "day_name": "Четверг",
        "lessons": [
            (
                "08:00–08:40 • 08:45–09:25",
                "Linear Algebra (Линал)",
                "B101 / B102 / B103 / B104",
                T("linal_lessons")
            ),
            (
                "09:30–10:10 • 10:15–10:55",
                "Calculus I (Матан)",
                "B101 / B102 / B103 / B104",
                T("matan_lessons")
            ),
            (
                "11:00–11:40 • 11:45–12:25",
                "★ English language",
                "B202",
                T("english_b")
            ),
        ]
    },
    4: {  # Пятница
        "day_name": "Пятница",
        "lessons": [
            (
                "09:30–10:10 • 10:15–10:55",
                "Programming language (Java)",
                "LAB3 210",
                T("java")
            ),
            (
                "11:00–11:40 • 11:45–12:25",
                "Linear Algebra (Линал)",
                "B101 / B103 / B104 / B205",
                T("linal_lessons_2")
            ),
            (
                "14:00–14:40",
                "Кураторский час (Advisor hour)",
                "B101",
                T("java")
            ),
        ]
    },
    5: {  # Суббота
        "day_name": "Суббота",
        "lessons": [
            (
                "10:15–10:55 • 11:00–11:40",
                "★ Манасоведение (Manas Studies)",
                "Дистанционно / Web-based",
                T("manas")
            ),
        ]
    },
    6: {  # Воскресенье
        "day_name": "Воскресенье",
        "lessons": []
    }
}

# =========================================================================
# 2. РАСПИСАНИЕ COMSE-26A
# =========================================================================
SCHEDULE_COMSE_26A = {
    0: {  # Понедельник
        "day_name": "Понедельник",
        "lessons": [
            (
                "08:00–08:40 • 08:45–09:25 • 09:30–10:10",
                "★ Русский язык",
                "B101 / B102 / B103 / B104",
                T("russian_stream")
            ),
        ]
    },
    1: {  # Вторник
        "day_name": "Вторник",
        "lessons": [
            (
                "08:00–08:40 • 08:45–09:25",
                "★ География Кыргызстана",
                "B113",
                T("geo")
            ),
            (
                "09:30–10:10 • 10:15–10:55",
                "Introduction to Eng & CS",
                "B103",
                T("cs")
            ),
            (
                "11:00–11:40 • 11:45–12:25",
                "★ Физкультура (PE)",
                "Sport Hall",
                T("pe")
            ),
        ]
    },
    2: {  # Среда
        "day_name": "Среда",
        "lessons": [
            (
                "08:00–08:40 • 08:45–09:25",
                "Programming language (Java)",
                "B110 LAB",
                T("java")
            ),
            (
                "09:30–10:10 • 10:15–10:55",
                "Calculus I (Матан)",
                "B101 / B102 / B103 / B104",
                T("matan_lessons")
            ),
        ]
    },
    3: {  # Четверг
        "day_name": "Четверг",
        "lessons": [
            (
                "08:00–08:40 • 08:45–09:25",
                "Linear Algebra (Линал)",
                "B101 / B102 / B103 / B104",
                T("linal_lessons")
            ),
            (
                "09:30–10:10 • 10:15–10:55",
                "Calculus I (Матан)",
                "B101 / B102 / B103 / B104",
                T("matan_lessons")
            ),
            (
                "11:00–11:40 • 11:45–12:25",
                "★ English language",
                "B201",
                T("english_a")
            ),
        ]
    },
    4: {  # Пятница
        "day_name": "Пятница",
        "lessons": [
            (
                "09:30–10:10 • 10:15–10:55",
                "Introduction to Eng & CS",
                "B105",
                T("cs")
            ),
            (
                "11:00–11:40 • 11:45–12:25",
                "Linear Algebra (Линал)",
                "B101 / B103 / B104 / B205",
                T("linal_lessons_2")
            ),
            (
                "12:30–13:10 • 13:15–13:55",
                "Programming language (Java)",
                "LAB4 211",
                T("java")
            ),
            (
                "14:00–14:40",
                "Кураторский час (Advisor hour)",
                "B101",
                T("java")
            ),
        ]
    },
    5: {  # Суббота
        "day_name": "Суббота",
        "lessons": [
            (
                "10:15–10:55 • 11:00–11:40",
                "★ Манасоведение (Manas Studies)",
                "Дистанционно / Web-based",
                T("manas")
            ),
        ]
    },
    6: {  # Воскресенье
        "day_name": "Воскресенье",
        "lessons": []
    }
}

SCHEDULE_BY_GROUP = {
    "A": SCHEDULE_COMSE_26A,
    "B": SCHEDULE_COMSE_26B,
}

# Реестр предметов с преподавателями и псевдонимами для поиска через точку/слэш
SUBJECT_REGISTRY: Dict[str, Dict[str, Any]] = {
    "matan": {
        "title": "📐 Calculus I (Матан)",
        "teacher": T("matan"),
        "aliases": ["матан", "математика", "calculus", "калкулус", "матанализ", "calc", "мат"],
        "lessons": [
            {"weekday": 2, "day_name": "Среда", "time": "09:30–10:10 • 10:15–10:55", "start_hour": 9, "start_min": 30, "room": "B101 / B102 / B103 / B104"},
            {"weekday": 3, "day_name": "Четверг", "time": "09:30–10:10 • 10:15–10:55", "start_hour": 9, "start_min": 30, "room": "B101 / B102 / B103 / B104"},
        ]
    },
    "linal": {
        "title": "🔢 Linear Algebra (Линал)",
        "teacher": T("linal"),
        "aliases": ["линал", "алгебра", "linear", "algebra", "линале", "ла"],
        "lessons": [
            {"weekday": 3, "day_name": "Четверг", "time": "08:00–08:40 • 08:45–09:25", "start_hour": 8, "start_min": 0, "room": "B101 / B102 / B103 / B104"},
            {"weekday": 4, "day_name": "Пятница", "time": "11:00–11:40 • 11:45–12:25", "start_hour": 11, "start_min": 0, "room": "B101 / B103 / B104 / B205"},
        ]
    },
    "java": {
        "title": "☕️ Java (Programming Language)",
        "teacher": T("java"),
        "aliases": ["java", "джава", "джаваа", "ява", "oop", "ооп", "jav", "программирование"],
        "lessons": [
            {"weekday": 2, "day_name": "Среда", "time": "11:00–11:40 • 11:45–12:25 (B) / 08:00–09:25 (A)", "start_hour": 11, "start_min": 0, "room": "B111 LAB (B) / B110 LAB (A)"},
            {"weekday": 4, "day_name": "Пятница", "time": "09:30–10:10 • 10:15–10:55 (B) / 12:30–13:55 (A)", "start_hour": 9, "start_min": 30, "room": "LAB3 210 (B) / LAB4 211 (A)"},
        ]
    },
    "cs": {
        "title": "💻 Introduction to Eng & CS",
        "teacher": T("cs"),
        "aliases": ["cs", "интро", "intro", "инженерка", "intro to cs", "введение", "информатика"],
        "lessons": [
            {"weekday": 1, "day_name": "Вторник", "time": "08:00–08:40 • 08:45–09:25 (B) / 09:30–10:55 (A)", "start_hour": 8, "start_min": 0, "room": "B103"},
            {"weekday": 2, "day_name": "Среда", "time": "08:00–08:40 • 08:45–09:25 (только B)", "start_hour": 8, "start_min": 0, "room": "B101"},
            {"weekday": 4, "day_name": "Пятница", "time": "09:30–10:10 • 10:15–10:55 (только A)", "start_hour": 9, "start_min": 30, "room": "B105"},
        ]
    },
    "english": {
        "title": "🇬🇧 English Language",
        "teacher": T("english"),
        "aliases": ["англ", "английский", "english", "инглиш", "eng"],
        "lessons": [
            {"weekday": 3, "day_name": "Четверг", "time": "11:00–11:40 • 11:45–12:25", "start_hour": 11, "start_min": 0, "room": "B202 (B) / B201 (A)"},
        ]
    },
    "geo": {
        "title": "🌍 География Кыргызстана",
        "teacher": T("geo"),
        "aliases": ["география", "гео", "geography", "геогр"],
        "lessons": [
            {"weekday": 1, "day_name": "Вторник", "time": "09:30–10:10 • 10:15–10:55 (B) / 08:00–09:25 (A)", "start_hour": 9, "start_min": 30, "room": "B201 (B) / B113 (A)"},
        ]
    },
    "pe": {
        "title": "🏃‍♂️ Физкультура (PE)",
        "teacher": T("pe"),
        "aliases": ["физра", "физкультура", "pe", "спорт", "спортзал"],
        "lessons": [
            {"weekday": 1, "day_name": "Вторник", "time": "11:00–11:40 • 11:45–12:25", "start_hour": 11, "start_min": 0, "room": "Sport Hall"},
        ]
    },
    "manas": {
        "title": "📜 Манасоведение (Manas Studies)",
        "teacher": T("manas"),
        "aliases": ["манас", "манасоведение", "manas"],
        "lessons": [
            {"weekday": 5, "day_name": "Суббота", "time": "10:15–10:55 • 11:00–11:40", "start_hour": 10, "start_min": 15, "room": "Дистанционно / Web-based"},
        ]
    },
    "russian": {
        "title": "📖 Русский язык",
        "teacher": T("russian"),
        "aliases": ["русский", "русяз", "russian", "рус"],
        "lessons": [
            {"weekday": 0, "day_name": "Понедельник", "time": "08:00–08:40 • 08:45–09:25 • 09:30–10:10", "start_hour": 8, "start_min": 0, "room": "B101 / B102 / B103 / B104"},
        ]
    },
}

# ==============================================================================
# Живое расписание: Google Sheets (schedule_cache.json) с запасным встроенным вариантом
# ==============================================================================
SCHEDULE_CACHE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "schedule_cache.json")
DEFAULT_LESSON_MINUTES = 85  # пара = 2 × 40 мин + 5 мин перемены

DAY_NAMES = ["Понедельник", "Вторник", "Среда", "Четверг", "Пятница", "Суббота", "Воскресенье"]
DAY_ACCUSATIVE = ["понедельник", "вторник", "среду", "четверг", "пятницу", "субботу", "воскресенье"]

_TIME_RE = re.compile(r"(\d{1,2})[.:](\d{2})")


def _parse_times(text: str) -> List[Tuple[int, int]]:
    return [(int(h), int(m)) for h, m in _TIME_RE.findall(text or "") if int(h) < 24 and int(m) < 60]


def _fmt_hm(minutes: int) -> str:
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def normalize_group(group: Optional[str]) -> str:
    """'a'/'а'/'A' → 'A', всё остальное → 'B' (группа по умолчанию)."""
    return "A" if (group or "").strip().upper() in ("A", "А") else "B"


def _builtin_lessons(weekday: int, group: str = "B") -> List[Dict[str, Any]]:
    """Встроенное расписание (из кода) в общем формате."""
    info = SCHEDULE_BY_GROUP[normalize_group(group)].get(weekday) or {"lessons": []}
    lessons = []
    for lesson in info["lessons"]:
        time_slot, subject, room = lesson[0], lesson[1], lesson[2]
        teachers = lesson[3] if len(lesson) > 3 else ""
        times = _parse_times(time_slot)
        if not times:
            continue
        start = times[0][0] * 60 + times[0][1]
        end = times[-1][0] * 60 + times[-1][1] if len(times) > 1 else start + DEFAULT_LESSON_MINUTES
        lessons.append({"start": start, "end": end, "time": time_slot, "subject": subject,
                        "room": room, "teachers": teachers})
    return lessons


def load_live_schedule(path: Optional[str] = None) -> Tuple[Dict[str, Any], Optional[str]]:
    """Читает расписание, скачанное из Google Sheets. Возвращает (дни, время последней проверки)."""
    candidates = [path] if path else [SCHEDULE_CACHE_FILE, "schedule_cache.json"]
    for p in candidates:
        try:
            with open(p, "r", encoding="utf-8") as f:
                data = json.load(f)
            days = data.get("comse26b_schedule") or {}
            if days:
                return days, data.get("last_check")
        except (OSError, ValueError):
            continue
    return {}, None


def get_day_lessons(
    weekday: int, live: Optional[Dict[str, Any]] = None, group: str = "B"
) -> Tuple[List[Dict[str, Any]], str]:
    """
    Пары на день недели. Возвращает (пары, источник): источник 'sheets' или 'builtin'.
    Группа B: время начала, кабинеты и преподаватели берутся из Google Sheets. Длительность
    пары — из встроенного расписания, если там есть пара с тем же началом (в таблице указана
    только первая половина пары), иначе стандартная пара 85 минут.
    Группа A: только встроенное расписание (синхронизация с таблицей читает группу B).
    """
    group = normalize_group(group)
    builtin = _builtin_lessons(weekday, group)
    if group == "A":
        return builtin, "builtin"
    if live is None:
        live, _ = load_live_schedule()
    day = live.get(str(weekday)) if live else None
    if day is None:
        return builtin, "builtin"

    by_start = {b["start"]: b for b in builtin}
    lessons = []
    for item in day:
        times = _parse_times(item.get("time", ""))
        if not times:
            continue
        start = times[0][0] * 60 + times[0][1]
        twin = by_start.get(start)
        subject_low = (item.get("subject") or "").lower()
        if "lunch" in subject_low or "обед" in subject_low:
            continue  # «LUNCH TIME» в таблице — перерыв, а не пара
        default_len = 40 if ("advisor" in subject_low or "куратор" in subject_low) else DEFAULT_LESSON_MINUTES
        end = twin["end"] if twin else start + default_len
        time_str = twin["time"] if twin else f"{_fmt_hm(start)}–{_fmt_hm(end)}"
        lessons.append({
            "start": start, "end": end, "time": time_str,
            "subject": (item.get("subject") or "").strip() or "Пара",
            "room": (item.get("room") or "").strip() or "не указана",
            "teachers": (item.get("details") or "").strip(),
        })
    lessons.sort(key=lambda l: l["start"])
    return lessons, "sheets"


# Как узнать предмет по названию пары в таблице или по названию предмета в дедлайне.
# Ключи совпадают с командами карточек (/matan, /linal...).
SUBJECT_KEYWORDS: Dict[str, Tuple[str, ...]] = {
    "matan": ("calculus", "матан", "математ"),
    "linal": ("linear", "линал", "алгебр"),
    "java": ("java", "джава", "programming language", "ооп"),
    "cs": ("introduction", "intro", "eng & cs", "интро"),
    "english": ("english", "англ"),
    "geo": ("geograph", "географ"),
    "pe": ("physical", "физкульт", "физра"),
    "manas": ("manas", "манас"),
    "russian": ("russian", "русск"),
}


def subject_key_for(text: str) -> Optional[str]:
    """'CALCULUS I' → 'matan', 'Linear Algebra' → 'linal', 'Russian language' → 'russian'; иначе None."""
    low = (text or "").lower()
    for key, words in SUBJECT_KEYWORDS.items():
        if any(w in low for w in words):
            return key
    return None


def lesson_start(
    subject_key: Optional[str],
    day: date_cls,
    not_before: Optional[datetime] = None,
    search_days: int = 7,
    live: Optional[Dict[str, Any]] = None,
) -> Optional[datetime]:
    """
    Начало пары предмета в указанный день (время Бишкека). Если в этот день пары нет
    (или она уже началась раньше not_before) — ближайшая следующая пара в пределах search_days.
    Нужна, чтобы срок «к паре» был точным временем начала пары, а не догадкой модели.
    """
    if not subject_key or subject_key not in SUBJECT_KEYWORDS:
        return None
    if live is None:
        live, _ = load_live_schedule()
    for offset in range(search_days + 1):
        current = day + timedelta(days=offset)
        lessons, _ = get_day_lessons(current.weekday(), live)
        for lesson in lessons:
            if subject_key_for(lesson["subject"]) != subject_key:
                continue
            start = datetime(current.year, current.month, current.day,
                             lesson["start"] // 60, lesson["start"] % 60, tzinfo=BISHKEK_TZ)
            if not_before is None or start > not_before:
                return start
    return None


def _schedule_footer(source: str, last_check: Optional[str], group: str = "B") -> str:
    if group == "A":
        return "\n__Источник: встроенное расписание COMSE-26A__"
    if source == "sheets":
        when = ""
        if last_check:
            try:
                when = f", проверено {datetime.fromisoformat(last_check).strftime('%d.%m %H:%M')}"
            except ValueError:
                pass
        return f"\n__Источник: Google Sheets{when}__"
    return "\n__Источник: встроенное расписание (таблица недоступна)__"


def get_schedule_for_day(weekday: int, group: str = "B") -> Tuple[str, str]:
    """
    Возвращает (название дня, форматированное расписание) на день недели (0 — понедельник).
    group: 'A' или 'B' (по умолчанию B).
    """
    group = normalize_group(group)
    live, last_check = load_live_schedule()
    lessons, source = get_day_lessons(weekday, live, group)
    day_name = DAY_NAMES[weekday % 7]
    if not lessons:
        return day_name, f"🎉 В этот день для COMSE-26{group} пар нет, отдыхаем!"

    lines = [f"🏛 **Расписание COMSE-26{group} на {DAY_ACCUSATIVE[weekday % 7]}:**\n"]
    for idx, l in enumerate(lessons, 1):
        block = f"{idx}. ⏰ **{l['time']}** — {l['subject']}\n   📍 Аудитория: `{l['room']}`\n"
        if l["teachers"]:
            block += f"   👨‍🏫 {l['teachers']}\n"
        lines.append(block)
    return day_name, "\n".join(lines) + _schedule_footer(source, last_check, group)


def get_now_text(now: datetime, group: str = "B") -> str:
    """Какая пара идёт сейчас и какая следующая (now — время Бишкека, group — 'A' или 'B')."""
    group = normalize_group(group)
    live, _ = load_live_schedule()
    minutes = now.hour * 60 + now.minute
    today, _ = get_day_lessons(now.weekday(), live, group)

    current = next((l for l in today if l["start"] <= minutes < l["end"]), None)
    upcoming = [l for l in today if l["start"] > minutes]
    lines = [f"🕐 **Сейчас {now.strftime('%H:%M')}, {DAY_NAMES[now.weekday()].lower()} • COMSE-26{group}**\n"]

    if current:
        left = current["end"] - minutes
        lines.append(
            f"▶️ **Идёт:** {current['subject']}\n"
            f"   📍 `{current['room']}` • до {_fmt_hm(current['end'])} (осталось {left} мин)"
        )
    if upcoming:
        nxt = upcoming[0]
        wait = nxt["start"] - minutes
        wait_str = f"через {wait} мин" if wait < 60 else f"через {wait // 60} ч {wait % 60} мин"
        lines.append(
            f"⏭ **Следующая:** {nxt['subject']}\n"
            f"   📍 `{nxt['room']}` • в {_fmt_hm(nxt['start'])} ({wait_str})"
        )
    if not current and not upcoming:
        lines.append("✅ На сегодня пары закончились." if today else "🎉 Сегодня пар нет.")
        for offset in range(1, 8):
            wd = (now.weekday() + offset) % 7
            day_lessons, _ = get_day_lessons(wd, live, group)
            if day_lessons:
                first = day_lessons[0]
                when = "Завтра" if offset == 1 else DAY_NAMES[wd]
                lines.append(
                    f"\n⏭ **{when} первая пара:** {first['subject']}\n"
                    f"   📍 `{first['room']}` • в {_fmt_hm(first['start'])}"
                )
                break
    return "\n".join(lines)


def schedule_prompt_text() -> str:
    """Краткое расписание недели для промптов Gemini (чтобы считать «к следующей паре»)."""
    live, _ = load_live_schedule()
    parts = []
    for wd in range(7):
        lessons, _ = get_day_lessons(wd, live)
        if lessons:
            items = ", ".join(f"{_fmt_hm(l['start'])} {l['subject']} ({l['room']})" for l in lessons)
            parts.append(f"{DAY_NAMES[wd]}: {items}")
    return "; ".join(parts)

ALL_COMMAND_MAP: Dict[str, List[str]] = {
    "/today": ["today", "сегодня", "пары", "расписание", "тодей", "тудей"],
    "/tomorrow": ["tomorrow", "завтра", "туморроу"],
    "/hw": ["hw", "дз", "дедлайны", "календарь", "домашка", "лабы", "хв"],
    "/digest": ["digest", "инфо", "сводка", "саммари", "че там", "дайджест", "диджест"],
    "/chat": ["chat", "студчат"],
    "/comse": ["comse", "комсе", "официальный", "официалка"],
    "/notes": ["notes", "заметки", "заметка", "материалы"],
    "/morning": ["morning", "утро", "брифинг", "морнинг"],
    "/postfix": ["postfix", "постфиксы", "постфикс", "памятка", "memo"],
    "/sync": ["sync", "обновить", "синхронизация", "update", "синк"],
    "/guide": ["guide", "гайд", "инструкция", "гайды"],
    "/help": ["help", "помощь", "команды", "меню", "хелп"],
    "/now": ["now", "сейчас", "нау"],
    "/exams": ["exams", "экзамены", "мидтермы", "экзамен"],
    "/ask": ["ask", "спроси", "вопрос"],
    "/missed": ["missed", "пропустил"],
    "/matan": ["matan", "матан", "математика", "calculus", "калкулус", "матанализ"],
    "/java": ["java", "джава", "ява", "jav", "oop", "ооп", "программирование"],
    "/linal": ["linal", "линал", "алгебра", "linear"],
    "/cs": ["cs", "интро", "intro", "инженерка", "intro to cs", "введение"],
    "/geo": ["geo", "география", "гео", "geography"],
    "/english": ["english", "английский", "англ", "инглиш", "eng"],
    "/pe": ["pe", "физра", "физкультура", "спорт"],
    "/manas": ["manas", "манас", "манасоведение"],
    "/russian": ["russian", "русский", "русяз"],
}

def guess_command(word: str) -> List[str]:
    """Умное догадывание команды по опечатке с помощью difflib."""
    clean_w = word.lower().strip().lstrip("/").lstrip(".").strip()
    first_token = clean_w.split()[0] if clean_w else ""
    if not first_token:
        return []

    all_words = []
    word_to_cmd = {}
    for cmd, aliases in ALL_COMMAND_MAP.items():
        cmd_clean = cmd.lstrip("/")
        all_words.append(cmd_clean)
        word_to_cmd[cmd_clean] = cmd
        for a in aliases:
            all_words.append(a)
            word_to_cmd[a] = cmd

    matches = difflib.get_close_matches(first_token, all_words, n=2, cutoff=0.6)
    suggested = []
    for m in matches:
        cmd = word_to_cmd[m]
        if cmd not in suggested:
            suggested.append(cmd)
    return suggested

WEEKDAY_SCHEDULE_MAP: Dict[str, int] = {
    "понедельник": 0, "пн": 0, "mon": 0, "monday": 0,
    "вторник": 1, "вт": 1, "tue": 1, "tuesday": 1,
    "среда": 2, "ср": 2, "среду": 2, "wed": 2, "wednesday": 2,
    "четверг": 3, "чт": 3, "thu": 3, "thursday": 3,
    "пятница": 4, "пт": 4, "пятницу": 4, "fri": 4, "friday": 4,
    "суббота": 5, "сб": 5, "субботу": 5, "sat": 5, "saturday": 5,
    "воскресенье": 6, "вс": 6, "sun": 6, "sunday": 6,
}

_GROUP_LETTERS = {"a": "A", "а": "A", "b": "B", "в": "B"}
_GROUP_WORDS = ("группа", "группы", "group", "подгруппа")


def extract_group(text: str) -> Tuple[str, str]:
    """
    Выделяет подгруппу из запроса: 'пары а', 'today b', 'пары завтра группа a'.
    Возвращает (группа 'A'/'B', запрос без указания группы). По умолчанию — B.
    Кириллическая «в» считается группой B только последним словом («пары в» — да,
    «пары в пятницу» — нет, это предлог).
    """
    tokens = text.split()
    group, found, rest = "B", False, []
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        nxt = tokens[i + 1] if i + 1 < len(tokens) else ""
        if not found and tok in _GROUP_WORDS and nxt in _GROUP_LETTERS:
            group, found = _GROUP_LETTERS[nxt], True
            i += 2
            continue
        if not found and tok in ("a", "а", "b"):
            group, found = _GROUP_LETTERS[tok], True
            i += 1
            continue
        rest.append(tok)
        i += 1
    if not found and len(rest) > 1 and rest[-1] == "в":
        group = "B"
        rest.pop()
    return group, " ".join(rest)


def parse_schedule_query(query: str, ref_dt: Optional[datetime] = None) -> Tuple[Optional[int], Optional[str], str]:
    """
    Парсит запрос расписания с поддержкой подгруппы A или B:
    'пары', 'пары завтра', 'пары в пятницу', 'пары 09.10', 'расписание на понедельник',
    'пары а', 'today b', 'пары завтра a'.
    Возвращает (weekday_index, display_label, group); при неудаче — (None, None, group).
    По умолчанию group='B'.
    """
    if ref_dt is None:
        ref_dt = datetime.now().astimezone()

    raw = query.lower().strip().lstrip("/").lstrip(".").strip()
    target_group, raw = extract_group(raw)

    # Очищаем префиксы расписания
    for prefix in ["расписание", "пары", "уроки", "занятия", "пара", "today", "tomorrow"]:
        if raw.startswith(prefix + " "):
            raw = raw[len(prefix):].strip()
        elif raw == prefix:
            raw = "сегодня" if prefix != "tomorrow" else "завтра"

    if raw in ["сегодня", "today", ""]:
        return ref_dt.weekday(), "сегодня", target_group

    if raw in ["завтра", "tomorrow"]:
        return (ref_dt.weekday() + 1) % 7, "завтра", target_group

    if raw in ["послезавтра"]:
        return (ref_dt.weekday() + 2) % 7, "послезавтра", target_group

    # Дни недели (с предлогами 'в', 'во', 'на')
    clean_w = re.sub(r"^(?:в|во|на)\s+", "", raw).strip()
    if clean_w in WEEKDAY_SCHEDULE_MAP:
        return WEEKDAY_SCHEDULE_MAP[clean_w], clean_w, target_group

    # Числовая дата: '09.10' или '09.10.2026'
    m = re.search(r"(\d{1,2})[./](\d{1,2})(?:[./](\d{4}))?", raw)
    if m:
        d, mon, y = m.groups()
        year = int(y) if y else ref_dt.year
        try:
            target_date = datetime(year, int(mon), int(d))
            return target_date.weekday(), f"{int(d):02d}.{int(mon):02d}", target_group
        except Exception:
            pass

    return None, None, target_group

def find_subject_by_query(query: str) -> Tuple[Optional[str], Optional[Dict[str, Any]], List[str]]:
    """
    Ищет предмет по точному совпадению или алиасу.
    Возвращает (subject_key, subject_data, suggestions).
    """
    clean_q = query.lower().strip().lstrip("/").lstrip(".").strip()
    if not clean_q:
        return None, None, []

    # 1. Точное совпадение с ключом или алиасом
    for key, data in SUBJECT_REGISTRY.items():
        if clean_q == key or clean_q in data["aliases"]:
            return key, data, []

    # 2. Нечеткий поиск через guess_command
    suggestions = guess_command(clean_q)
    return None, None, suggestions

def find_subject_and_postfix(query: str) -> Tuple[Optional[str], Optional[Dict[str, Any]], Optional[str], List[str]]:
    """
    Ищет предмет и отделяет постфикс периода (например: '/matan вчера' -> ('matan', data, 'вчера', [])).
    Если предмет не найден из-за опечатки, возвращает suggestions с догадками.
    """
    clean_q = query.lower().strip().lstrip("/").lstrip(".").strip()
    if not clean_q:
        return None, None, None, []

    # 1. Сначала проверяем точное совпадение всей строки целиком
    s_key, s_data, _ = find_subject_by_query(clean_q)
    if s_data:
        return s_key, s_data, None, []

    # 2. Пробуем отделить постфикс даты
    parts = clean_q.split()
    for i in range(len(parts) - 1, 0, -1):
        subj_candidate = " ".join(parts[:i])
        postfix_candidate = " ".join(parts[i:])
        s_key, s_data, _ = find_subject_by_query(subj_candidate)
        if s_data:
            return s_key, s_data, postfix_candidate, []

    # 3. Если ничего не подошло, ищем опечатку в первом слове через guess_command
    suggestions = guess_command(clean_q)
    return None, None, None, suggestions

def get_next_lesson_info(subject_data: Dict[str, Any], current_dt: Optional[datetime] = None) -> str:
    """Вычисляет ближайшую следующую пару по расписанию."""
    if not current_dt:
        current_dt = datetime.now().astimezone()

    cur_w = current_dt.weekday()
    cur_h = current_dt.hour
    cur_m = current_dt.minute

    lessons = subject_data.get("lessons", [])
    if not lessons:
        return "В расписании пар не найдено."

    for day_offset in range(7):
        target_w = (cur_w + day_offset) % 7
        for l in lessons:
            if l["weekday"] == target_w:
                if day_offset == 0:
                    start_min_total = l["start_hour"] * 60 + l["start_min"]
                    cur_min_total = cur_h * 60 + cur_m
                    if cur_min_total > start_min_total + 85:
                        continue  # Пара уже закончилась

                day_str = "Сегодня" if day_offset == 0 else ("Завтра" if day_offset == 1 else l["day_name"])
                return (
                    f"• **{day_str}**, ⏰ `{l['time']}`\n"
                    f"📍 Аудитория: `{l['room']}`"
                    + (f"\n👨‍🏫 Преподаватели: {subject_data['teacher']}" if subject_data.get("teacher") else "")
                )

    first_l = lessons[0]
    return (
        f"• **{first_l['day_name']}**, ⏰ `{first_l['time']}`\n"
        f"📍 Аудитория: `{first_l['room']}`"
        + (f"\n👨‍🏫 Преподаватели: {subject_data['teacher']}" if subject_data.get("teacher") else "")
    )

def get_all_commands_menu() -> str:
    """Возвращает структурированный интерактивный список всех доступных команд."""
    return (
        "📋 **СПИСОК ВСЕХ КОМАНД БОТА (COMSE-26):**\n\n"
        "📅 **Расписание (по умолчанию группа B):**\n"
        "• `/now` (или `сейчас`) — какая пара идёт сейчас и какая следующая\n"
        "• `/today` (или `пары`, `сегодня`) — пары на сегодня\n"
        "• `/today a` или `пары а` — расписание для группы A\n"
        "• `/tomorrow` (или `завтра`) — пары на завтра\n"
        "• `пары пятница`, `пары 09.10 b` — расписание на любой день, дату и группу\n\n"
        "⏰ **Задания и дедлайны (мгновенно, из базы):**\n"
        "• `/hw` (или `дз`) — дедлайны на 2 недели с кнопками Google Календаря\n"
        "• `/hw обновить` — проверить новые сообщения прямо сейчас\n"
        "• `/exams` — обратный отсчёт до квизов, мидтермов и финалов\n"
        "• `дз вчера` / `дз за 3 дня` — сводка заданий за период\n"
        "• Напоминания о дедлайнах приходят в канал за сутки и за 3 часа\n\n"
        "📰 **Сводки и новости:**\n"
        "• `/digest` (или `че там`) — общая сводка: студчат + COMSE-2026 (новое с вашего прошлого запроса)\n"
        "• `/comse` (или `комсе`) — официальные объявления куратора и деканата\n"
        "• `/chat` (или `студчат`) — студенческий чат: обсуждения, фото досок, конспекты\n"
        "• `/missed 3` — что я пропустил за 3 дня + дедлайны вперёд\n"
        "• `/ask когда мидтерм по матану?` — вопрос по переписке (в ЛС можно просто спросить со «?»)\n"
        "• `/morning` (или `утро`) — утренний брифинг (расписание + дедлайны)\n"
        "• К любой сводке можно добавить период: `че там вчера`, `/chat 05.10`\n\n"
        "🔍 **Карточки предметов (поддерживают даты и периоды):**\n"
        "• `/matan` (или `матан`) — Calculus I\n"
        "• `/linal` (или `линал`) — Linear Algebra\n"
        "• `/java` (или `джава`) — Programming Language (Java)\n"
        "• `/cs` (или `интро`) — Intro to Eng & CS\n"
        "• `/english` (или `англ`) — English Language\n"
        "• `/geo` (или `гео`) — География Кыргызстана\n"
        "• `/pe` (или `физра`) — Физкультура (Sport Hall)\n"
        "• `/manas` (или `манас`) — Манасоведение\n"
        "• `/russian` (или `русский`) — Русский язык (B101–B104)\n"
        "💡 *Примеры с периодом:* `матан вчера`, `/java за 2 недели`, `линал 20.09`\n\n"
        "📖 **Справка:**\n"
        "• `/postfix` (или `постфиксы`) — памятка по периодам и датам\n"
        "• `/guide` (или `гайд`) — подробное руководство\n"
        "• `/sync` — принудительно обновить расписание из Google Sheets\n\n"
        "💡 **__В личке с ботом можно писать со слэшем (`/today`) или простыми словами (`сегодня`, `пары`, `дз`, `матан`). "
        "В группах — только со слэшем. Сводки через Gemini — до 10 в сутки на человека; расписание и дедлайны — без ограничений.__**"
    )

def get_postfix_memo() -> str:
    """Памятка по постфиксам (дата/период после команды)."""
    return (
        "🕒 **ПАМЯТКА: ПОСТФИКСЫ И ПЕРИОДЫ**\n"
        "Формат: `команда постфикс` (например `че там вчера` или `/digest вчера`)\n\n"
        "📆 **Один день**\n"
        "• `сегодня`, `вчера`\n"
        "• `20.09` или `20.09.2026`\n\n"
        "🗓 **Период назад**\n"
        "• `за 3 дня`, `за неделю`, `за 2 недели`\n"
        "• `прошлая неделя`\n"
        "• `20.09 - 25.09` — диапазон дат\n\n"
        "⏭ **Вперед (дедлайны)**\n"
        "• `завтра` / `на завтра`\n"
        "• `на неделю`, `на 7 дней`\n\n"
        "🏛 **Расписание**\n"
        "• `завтра`, `послезавтра`, `пн`–`вс`, `в пятницу`, `09.10`\n"
        "• Подгруппы: `пары а`, `пары b`, `/now a` (по умолчанию B)\n\n"
        "✅ **Где работают**\n"
        "• `/digest`, `/chat`, `/comse`, `/notes` (и `че там`, `студчат`)\n"
        "• `/hw` (или `дз`) — с периодом это сводка заданий за период\n"
        "• Карточки предметов (`матан`, `джава`, `линал`...)\n"
        "• `/missed 5` — число дней (1–14)\n\n"
        "**__Без постфикса: сводки — новое с вашего прошлого запроса, `/hw` — база дедлайнов на 2 недели, "
        "карточки предметов — последние 7 дней.__**"
    )

def get_guide_text() -> str:
    """Возвращает краткое руководство пользователя."""
    return (
        "**Руководство пользователя COMSE-26 (группа B по умолчанию)**\n\n"
        "**1. Источники**\n"
        "• COMSE-2026 — официальный чат (куратор, преподаватели, деканат).\n"
        "• Студенческий чат — обсуждения, фото досок, конспекты.\n"
        "• Канал ДЗ (Ho📖eWork) — домашние задания.\n"
        "• Личные заметки — отдельная группа; бот ставит 👍 на каждую заметку.\n"
        "• Голосовые в заметках бот сразу расшифровывает и отвечает текстом.\n\n"
        "**2. Команды и сводки**\n"
        "• В личке можно писать со слэшем (`/today`, `/hw`) или простыми словами (`сегодня`, `пары`, `дз`, `матан`). В группах — только со слэшем.\n"
        "• `/hw` (или `дз`) — дедлайны на 2 недели из базы (мгновенно), с кнопками Google Календаря.\n"
        "• `/exams` — обратный отсчёт до квизов и экзаменов.\n"
        "• `/digest` (или `че там`) — общая сводка студчат + COMSE (новое с вашего прошлого запроса).\n"
        "• `/comse`, `/chat` — сводка одного чата.\n"
        "• `/missed 3` — что я пропустил за 3 дня.\n"
        "• `/ask вопрос` — ответ по переписке со ссылками.\n"
        "• `/morning` (или `утро`) — утренний брифинг.\n\n"
        "**3. Расписание (группа B по умолчанию, есть группа A)**\n"
        "• `/now` (или `сейчас`) — какая пара сейчас и где; `/now a` — для группы A.\n"
        "• `пары` / `сегодня` / `/today` — расписание на сегодня (COMSE-26B, из Google Таблицы).\n"
        "• `пары а` / `/today a` — расписание группы COMSE-26A.\n"
        "• `пары завтра`, `пары пятница`, `пары 09.10 a` — любой день, дата и группа.\n\n"
        "**4. Автоматика в канале сводок**\n"
        "• 07:30 — утренний брифинг (расписание + дедлайны).\n"
        "• Напоминания о дедлайнах — за сутки и за 3 часа.\n"
        "• Авто-алерт — срочные сообщения из COMSE-2026 (от куратора или со словами «отмена», «перенос», «кабинет», «срочно» и т.п.).\n"
        "• Google Sheets — проверка в 07:00, 07:45, 09:15, 10:45, 13:00; при изменениях приходит уведомление. Вручную: `/sync`.\n\n"
        "**5. Карточки предметов**\n"
        "• `матан`, `джава`, `линал`, `интро`, `гео`, `англ`, `физра`, `манас`, `русский` — ближайшая пара, задания и объявления.\n"
        "• Поддерживают периоды: `матан вчера`, `джава за неделю`. Полная памятка: `/postfix`.\n\n"
        "**__Данные формируются по переписке в чатах. Информация может корректироваться оффлайн на парах.__**"
    )
