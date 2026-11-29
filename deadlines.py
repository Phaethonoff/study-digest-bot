"""
База дедлайнов.

Gemini периодически читает только НОВЫЕ сообщения из чатов ДЗ, чатов предметов, заметок и COMSE и возвращает
структурированный список (JSON): новые задания и изменения уже известных. Бот хранит их
в deadlines.json, поэтому:
  - /hw и /deadlines отвечают мгновенно и без запроса к Gemini;
  - утренний брифинг не тратит квоту;
  - напоминания за сутки и за 3 часа приходят сами;
  - /exams показывает обратный отсчёт до мидтермов, квизов и экзаменов.

Модуль не зависит от Telegram и Gemini: их вызовы передаются снаружи.
"""

import difflib
import logging
import os
import re
import uuid
from datetime import date, datetime, timedelta
from typing import Any, Callable, Dict, List, Optional, Tuple

from calendar_helper import create_gcal_link
from timeutil import BISHKEK_TZ, atomic_write_json, read_json

logger = logging.getLogger("Deadlines")

DEADLINES_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "deadlines.json")

KINDS = ["homework", "lab", "quiz", "midterm", "final", "project", "other"]
SUBJECT_KEYS = ["matan", "linal", "java", "cs", "english", "geo", "pe", "manas", "russian", "other"]
# lesson — срок «к паре»: точное время начала пары бот берёт из расписания сам;
# exact — названо конкретное время; end_of_day — только день (до 23:59).
DUE_TYPES = ["lesson", "exact", "end_of_day"]
EXAM_KINDS = {"quiz", "midterm", "final"}
KIND_LABELS = {
    "homework": "📝 ДЗ", "lab": "🧪 Лаба", "quiz": "❓ Квиз", "midterm": "📌 Мидтерм",
    "final": "🎓 Финал", "project": "🛠 Проект", "other": "📎 Задание",
}
# (метка, за сколько до срока напоминать) — от раннего к срочному
REMINDERS: List[Tuple[str, timedelta]] = [("24h", timedelta(hours=24)), ("3h", timedelta(hours=3))]
QUIET_HOURS = (23, 7)  # с 23:00 до 07:00 по Бишкеку напоминания не отправляются
MONTHS_GEN = ["января", "февраля", "марта", "апреля", "мая", "июня", "июля",
              "августа", "сентября", "октября", "ноября", "декабря"]
WEEKDAYS_SHORT = ["пн", "вт", "ср", "чт", "пт", "сб", "вс"]

EXTRACTION_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {
        "new": {
            "type": "array",
            "description": "Задания и события, которых ещё нет в списке известных дедлайнов.",
            "items": {
                "type": "object",
                "properties": {
                    "subject": {"type": "string", "description": "Предмет, коротко: Java, Calculus, Linear Algebra..."},
                    "subject_key": {"type": "string", "enum": SUBJECT_KEYS,
                                    "description": "Ключ предмета: matan=Calculus, linal=Linear Algebra, java, cs=Intro to Eng & CS, english, geo, pe, manas, russian; иначе other."},
                    "title": {"type": "string", "description": "Суть задания одной строкой."},
                    "due": {"type": "string", "description": "Срок по Бишкеку: YYYY-MM-DDTHH:MM, или YYYY-MM-DD, если время не указано."},
                    "due_type": {"type": "string", "enum": DUE_TYPES,
                                 "description": "lesson — сдать к паре / на паре / контрольная на паре (в due — дата этой пары); exact — названо точное время (например «до 23:59», «до 14:00»); end_of_day — только день, без времени и без привязки к паре."},
                    "kind": {"type": "string", "enum": KINDS},
                    "link": {"type": "string", "description": "URL исходного сообщения из поля «Ссылка»."},
                    "details": {"type": "string", "description": "Важные детали: формат сдачи, аудитория, номера задач."},
                },
                "required": ["subject", "subject_key", "title", "due", "due_type", "kind", "link"],
            },
        },
        "updates": {
            "type": "array",
            "description": "Изменения уже известных дедлайнов: перенос срока, уточнение, отмена.",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string", "description": "id известного дедлайна из списка."},
                    "due": {"type": "string"},
                    "due_type": {"type": "string", "enum": DUE_TYPES},
                    "title": {"type": "string"},
                    "details": {"type": "string"},
                    "cancelled": {"type": "boolean"},
                    "link": {"type": "string"},
                },
                "required": ["id"],
            },
        },
    },
    "required": ["new", "updates"],
}

EXTRACTION_SYSTEM_PROMPT = """Ты извлекаешь учебные дедлайны группы COMSE-26B (университет «Ала-Тоо», Бишкек) из сообщений чатов.

Верни ТОЛЬКО JSON по схеме:
- "new": новые задания, лабы, квизы, мидтермы, финалы, проекты со сроком сдачи или датой проведения;
- "updates": изменения дедлайнов из списка «Уже известные дедлайны» (перенос, уточнение, отмена) — укажи их id.

Правила:
1. Не дублируй: если задание уже есть в списке известных, не добавляй его в "new"; если срок или суть изменились — добавь в "updates".
2. Срок пиши по времени Бишкека: YYYY-MM-DDTHH:MM. Если время не названо — только дату YYYY-MM-DD.
3. «К следующей паре», «к пятнице», «через неделю», «до завтра» — вычисли дату от даты сообщения (она указана в каждой строке), используя расписание группы. «До завтра» и «к следующей паре» по предмету — это день следующей пары этого предмета или следующий день.
3а. ТИП СРОКА (due_type) — обязательно:
   - "lesson": сдать/показать/рассказать к паре или на паре, контрольная или тест на паре, «к следующему уроку», «на следующей паре», а также «до завтра»/«к понедельнику», если речь о домашке к уроку этого предмета. В "due" поставь ДАТУ этой пары, время не придумывай — бот сам подставит начало пары из расписания.
   - "exact": в сообщении прямо названо время («до 23:59», «до 14:00», «до 9 вечера»).
   - "end_of_day": есть только день без времени и без привязки к паре (например, сдача в OCS «до пятницы»).
   НЕ подставляй 08:00 или другое время «на глаз»: если время не названо — это "lesson" или "end_of_day".
4. Пропускай болтовню, мемы и задания без срока, которые невозможно привязать к дате.
5. "link" — ровно URL из поля «Ссылка» сообщения, откуда взято задание (для задания из переписки — сообщение, где оно впервые названо).
6. Пиши по-русски, коротко; названия предметов можно оставлять на английском.
7. Если ничего нового нет — верни {"new": [], "updates": []}.

ЗАДАНИЯ В ПЕРЕПИСКЕ — читай диалог целиком, а не по одному сообщению:
8. Задание может быть разбросано по нескольким сообщениям разных людей: вопрос «Тесты OCS?» + ответ «Их тоже да» = задание «пройти тесты в OCS»; «Она говорила о рефератах?» — «Да, нужно выбрать тему» — «До завтра» = задание «выбрать тему реферата» со сроком на завтра. Подтверждения «да», «их тоже», «тоже надо» относятся к предыдущему вопросу или к последнему названному заданию.
9. «[Ответ на #N: «…»]» показывает текст сообщения, на которое отвечают, — учитывай его.
10. Если в одном обсуждении перечислено несколько дел (упражнения, контрольная, реферат, тесты), каждое — отдельный пункт "new", если это разные действия. Контрольная/тест в аудитории — kind "quiz"; выбрать тему или написать реферат/эссе — "project"; тесты и задания на платформе OCS или LMS — "homework", а в title укажи «в OCS».
11. Предмет определяй по чату, по преподавателю (список преподавателей дан ниже) или по обсуждению.
12. Раздел «Контекст» — уже обработанные ранее сообщения: из них самих новые задания не добавляй, но используй их, чтобы понять новые сообщения (например, новое «Их тоже да» отвечает на вопрос из контекста).
"""


def parse_due(raw: str) -> Optional[Tuple[datetime, bool]]:
    """'2026-11-25T14:00' → (datetime по Бишкеку, False); '2026-11-25' → (25.11 23:59, True — весь день)."""
    raw = (raw or "").strip()
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{1,2}):(\d{2}))?", raw)
    if not m:
        return None
    y, mo, d, hh, mm = m.groups()
    try:
        if hh is None:
            return datetime(int(y), int(mo), int(d), 23, 59, tzinfo=BISHKEK_TZ), True
        return datetime(int(y), int(mo), int(d), int(hh), int(mm), tzinfo=BISHKEK_TZ), False
    except ValueError:
        return None


def _norm(text: str) -> str:
    return re.sub(r"[^\w]+", " ", (text or "").lower()).strip()


def _similar(a: str, b: str) -> float:
    return difflib.SequenceMatcher(None, _norm(a), _norm(b)).ratio()


class DeadlineStore:
    def __init__(self, path: str = DEADLINES_FILE):
        self.path = path
        data = read_json(path, {}) if path else {}
        self.items: List[Dict[str, Any]] = data.get("items", [])
        self.cursor: Dict[str, int] = data.get("cursor", {})
        self.last_run: Optional[str] = data.get("last_run")

    def save(self) -> None:
        if not self.path:
            return
        atomic_write_json(self.path, {"items": self.items, "cursor": self.cursor, "last_run": self.last_run})

    # ------------------------------------------------------------------ выборки
    @staticmethod
    def due_of(item: Dict[str, Any]) -> datetime:
        return datetime.fromisoformat(item["due"])

    def active(self, now: datetime, horizon_days: Optional[int] = None,
               include_overdue_hours: int = 0) -> List[Dict[str, Any]]:
        """Активные дедлайны от (now − include_overdue_hours) до now + horizon_days, по возрастанию срока."""
        start = now - timedelta(hours=include_overdue_hours)
        end = now + timedelta(days=horizon_days) if horizon_days else None
        result = []
        for it in self.items:
            if it.get("status") != "active":
                continue
            due = self.due_of(it)
            if due < start or (end and due > end):
                continue
            result.append(it)
        return sorted(result, key=self.due_of)

    def find_duplicate(self, subject: str, title: str, due: datetime) -> Optional[Dict[str, Any]]:
        for it in self.items:
            if it.get("status") != "active":
                continue
            same_day = abs((self.due_of(it) - due).total_seconds()) < 36 * 3600
            same_subject = _similar(it["subject"], subject) > 0.6
            if same_subject and same_day and _similar(it["title"], title) > 0.55:
                return it
        return None

    # ------------------------------------------------------------------ изменения
    def apply_extraction(
        self,
        result: Dict[str, Any],
        now: datetime,
        source: str = "",
        lesson_resolver: Optional[Callable[[Optional[str], str, date, datetime], Optional[datetime]]] = None,
    ) -> Dict[str, int]:
        """
        Применяет ответ Gemini. Возвращает счётчики {'added', 'updated', 'cancelled', 'skipped'}.
        lesson_resolver(subject_key, subject_text, day, not_before) → начало пары предмета: для сроков
        «к паре» (due_type=lesson) время берётся из расписания, а не из ответа модели.
        """
        counts = {"added": 0, "updated": 0, "cancelled": 0, "skipped": 0}
        now_iso = now.isoformat()
        by_id = {it["id"]: it for it in self.items}

        def resolve(entry: Dict[str, Any], parsed: Tuple[datetime, bool], subject: str) -> Tuple[datetime, bool, str]:
            due, all_day = parsed
            due_type = entry.get("due_type") if entry.get("due_type") in DUE_TYPES else ""
            if due_type == "lesson" and lesson_resolver:
                key = entry.get("subject_key") if entry.get("subject_key") in SUBJECT_KEYS[:-1] else None
                start = lesson_resolver(key, subject, due.date(), now)
                if start:
                    return start, False, "lesson"
                logger.info("Не нашёл пару для «%s» на %s — оставляю срок как есть", subject, due.date())
            if due_type == "end_of_day":
                return due.replace(hour=23, minute=59), True, due_type
            return due, all_day, due_type

        for upd in result.get("updates") or []:
            it = by_id.get(str(upd.get("id", "")))
            if not it:
                counts["skipped"] += 1
                continue
            if upd.get("cancelled"):
                if it["status"] != "cancelled":
                    it["status"] = "cancelled"
                    it["updated"] = now_iso
                    counts["cancelled"] += 1
                continue
            changed = False
            if upd.get("due"):
                parsed = parse_due(upd["due"])
                if parsed:
                    entry = dict(upd, subject_key=it.get("subject_key"))
                    new_due, new_all_day, due_type = resolve(entry, parsed, it["subject"])
                    if new_due.isoformat() != it["due"]:
                        it["due"], it["all_day"] = new_due.isoformat(), new_all_day
                        if due_type:
                            it["due_type"] = due_type
                        it["reminded"] = []  # новый срок — напоминания заново
                        changed = True
            for field in ("title", "details", "link"):
                if upd.get(field) and upd[field] != it.get(field):
                    it[field] = upd[field]
                    changed = True
            if changed:
                it["updated"] = now_iso
                counts["updated"] += 1

        for new in result.get("new") or []:
            parsed = parse_due(new.get("due", ""))
            subject = (new.get("subject") or "").strip()
            title = (new.get("title") or "").strip()
            if not parsed or not subject or not title:
                counts["skipped"] += 1
                continue
            due, all_day, due_type = resolve(new, parsed, subject)
            # Защита от галлюцинаций: срок должен быть разумно близко к сегодняшнему дню
            if due < now - timedelta(days=14) or due > now + timedelta(days=200):
                counts["skipped"] += 1
                continue
            dup = self.find_duplicate(subject, title, due)
            if dup:
                if new.get("details") and not dup.get("details"):
                    dup["details"] = new["details"]
                    dup["updated"] = now_iso
                counts["skipped"] += 1
                continue
            kind = new.get("kind") if new.get("kind") in KINDS else "other"
            item = {
                "id": uuid.uuid4().hex[:8],
                "subject": subject, "title": title,
                "subject_key": new.get("subject_key") if new.get("subject_key") in SUBJECT_KEYS else "other",
                "due": due.isoformat(), "all_day": all_day, "due_type": due_type, "kind": kind,
                "link": (new.get("link") or "").strip(),
                "details": (new.get("details") or "").strip(),
                "source": source, "status": "active",
                "created": now_iso, "updated": now_iso, "reminded": [],
            }
            # Срок уже прошёл — напоминать не о чем
            if due <= now:
                item["reminded"] = [tag for tag, _ in REMINDERS]
            self.items.append(item)
            by_id[item["id"]] = item
            counts["added"] += 1

        # Чистим старьё: всё, что закончилось больше 30 дней назад
        cutoff = now - timedelta(days=30)
        self.items = [it for it in self.items if self.due_of(it) >= cutoff]
        return counts

    def due_reminders(self, now: datetime) -> List[Tuple[Dict[str, Any], str]]:
        """
        Какие напоминания пора отправить. На каждый дедлайн — не больше одного за раз:
        самое срочное из неотправленных (более ранние помечаются отправленными).
        В тихие часы (23:00–07:00) ничего не отправляется.
        """
        if now.hour >= QUIET_HOURS[0] or now.hour < QUIET_HOURS[1]:
            return []
        due_list = []
        for it in self.active(now):
            left = self.due_of(it) - now
            if left <= timedelta(0):
                continue
            reminded = set(it.get("reminded") or [])
            applicable = [tag for tag, delta in REMINDERS if left <= delta and tag not in reminded]
            if applicable:
                due_list.append((it, applicable[-1]))
        return due_list

    def mark_reminded(self, item_id: str, tag: str) -> None:
        tags = [t for t, _ in REMINDERS]
        for it in self.items:
            if it["id"] == item_id:
                upto = tags.index(tag) if tag in tags else len(tags) - 1
                it["reminded"] = sorted(set((it.get("reminded") or []) + tags[: upto + 1]))


# ---------------------------------------------------------------------------- форматирование
def format_due(item: Dict[str, Any], now: datetime) -> str:
    due = datetime.fromisoformat(item["due"])
    days = (due.date() - now.date()).days
    if days == 0:
        day_str = "сегодня"
    elif days == 1:
        day_str = "завтра"
    elif days == -1:
        day_str = "вчера"
    else:
        day_str = f"{due.day} {MONTHS_GEN[due.month - 1]} ({WEEKDAYS_SHORT[due.weekday()]})"
    return day_str if item.get("all_day") else f"{day_str} в {due.strftime('%H:%M')}"


def _left_str(item: Dict[str, Any], now: datetime) -> str:
    left = datetime.fromisoformat(item["due"]) - now
    if left.total_seconds() < 0:
        return "⌛ срок прошёл"
    hours = int(left.total_seconds() // 3600)
    if hours < 24:
        return f"⏳ осталось {max(hours, 1)} ч"
    return f"⏳ осталось {left.days} дн."


def calendar_link(item: Dict[str, Any]) -> str:
    due = datetime.fromisoformat(item["due"])
    start = due.strftime("%Y%m%dT%H%M%S")
    details = item.get("details") or ""
    if item.get("link"):
        details = (details + f"\nИсточник: {item['link']}").strip()
    return create_gcal_link(f"[COMSE] {item['subject']}: {item['title']}", start, details=details, location="AIU")


def render_item(item: Dict[str, Any], now: datetime, with_calendar: bool = True) -> str:
    label = KIND_LABELS.get(item.get("kind"), KIND_LABELS["other"])
    line = f"• **{item['subject']}** — {item['title']}\n  {label} • 🗓 {format_due(item, now)} • {_left_str(item, now)}"
    if item.get("details"):
        line += f"\n  ℹ️ {item['details']}"
    links = []
    if item.get("link"):
        links.append(f"[источник]({item['link']})")
    if with_calendar:
        links.append(f"[🗓 в календарь]({calendar_link(item)})")
    if links:
        line += "\n  " + " • ".join(links)
    return line


def render_list(items: List[Dict[str, Any]], now: datetime, empty_text: str, with_calendar: bool = True) -> str:
    if not items:
        return empty_text
    return "\n\n".join(render_item(it, now, with_calendar) for it in items)


def render_exams(store: DeadlineStore, now: datetime, horizon_days: int = 60) -> str:
    exams = [it for it in store.active(now, horizon_days) if it.get("kind") in EXAM_KINDS]
    if not exams:
        return f"ℹ️ В ближайшие {horizon_days} дней квизов, мидтермов и экзаменов не найдено."
    lines = []
    for it in exams:
        days = (datetime.fromisoformat(it["due"]).date() - now.date()).days
        countdown = "🔥 сегодня" if days == 0 else ("⚡️ завтра" if days == 1 else f"через {days} дн.")
        label = KIND_LABELS.get(it["kind"], "")
        src = f" ([источник]({it['link']}))" if it.get("link") else ""
        lines.append(f"• {label} **{it['subject']}** — {it['title']}\n  🗓 {format_due(it, now)} • **{countdown}**{src}")
    return "\n\n".join(lines)


def render_reminder(item: Dict[str, Any], tag: str, now: datetime) -> str:
    head = "⏰ **НАПОМИНАНИЕ: ДЕДЛАЙН ЧЕРЕЗ 3 ЧАСА**" if tag == "3h" else "📅 **НАПОМИНАНИЕ: ДЕДЛАЙН ЗАВТРА**"
    if tag == "24h" and (datetime.fromisoformat(item["due"]).date() - now.date()).days == 0:
        head = "📅 **НАПОМИНАНИЕ: ДЕДЛАЙН СЕГОДНЯ**"
    return f"{head}\n\n{render_item(item, now)}"


def build_extraction_prompt(
    store: DeadlineStore,
    messages: List[str],
    now: datetime,
    schedule_text: str,
    context_lines: Optional[List[str]] = None,
    teachers_text: str = "",
) -> str:
    known = store.active(now, include_overdue_hours=48)
    if known:
        known_lines = "\n".join(
            f"- id={it['id']} | {it['subject']} | {it['title']} | срок {it['due'][:16]}" for it in known
        )
    else:
        known_lines = "(пока нет)"
    parts = [
        f"Сегодня: {now.strftime('%Y-%m-%d %H:%M')} ({WEEKDAYS_SHORT[now.weekday()]}), время Бишкека.\n"
        f"Расписание группы: {schedule_text}\n"
    ]
    if teachers_text:
        parts.append(f"Предметы и преподаватели: {teachers_text}\n")
    parts.append(f"\nУже известные дедлайны:\n{known_lines}\n")
    if context_lines:
        parts.append(
            "\nКонтекст — последние уже обработанные сообщения (новые задания из них НЕ добавлять):\n"
            "```text\n" + "\n".join(context_lines) + "\n```\n"
        )
    parts.append("\nНовые сообщения (от старых к новым):\n```text\n" + "\n".join(messages) + "\n```")
    return "".join(parts)
