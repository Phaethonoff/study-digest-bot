"""Тесты базы дедлайнов: разбор ответа Gemini, дубли, переносы, напоминания."""

import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import deadlines as dl  # noqa: E402
from timeutil import BISHKEK_TZ  # noqa: E402

NOW = datetime(2026, 11, 21, 14, 0, tzinfo=BISHKEK_TZ)  # суббота


def new(subject, title, due, kind="homework", link="https://t.me/c/1/2", **kw):
    return {"subject": subject, "title": title, "due": due, "kind": kind, "link": link, **kw}


class ParseDueTests(unittest.TestCase):
    def test_with_time(self):
        due, all_day = dl.parse_due("2026-11-25T14:30")
        self.assertEqual((due.hour, due.minute, all_day), (14, 30, False))
        self.assertEqual(due.utcoffset(), timedelta(hours=6))

    def test_date_only_is_end_of_day(self):
        due, all_day = dl.parse_due("2026-11-25")
        self.assertEqual((due.hour, due.minute, all_day), (23, 59, True))

    def test_garbage(self):
        self.assertIsNone(dl.parse_due("к пятнице"))
        self.assertIsNone(dl.parse_due("2026-13-40"))


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.store = dl.DeadlineStore(path="")

    def test_add_and_list_sorted(self):
        c = self.store.apply_extraction({"new": [
            new("Java", "Лаба 5", "2026-11-26T09:30", kind="lab"),
            new("Calculus", "Задачи 1-10", "2026-11-24"),
        ], "updates": []}, NOW)
        self.assertEqual(c["added"], 2)
        active = self.store.active(NOW)
        self.assertEqual([it["subject"] for it in active], ["Calculus", "Java"])

    def test_duplicate_not_added(self):
        self.store.apply_extraction({"new": [new("Java", "Лабораторная работа 5", "2026-11-26T09:30")], "updates": []}, NOW)
        c = self.store.apply_extraction({"new": [new("Java", "Лабораторная работа №5", "2026-11-26")], "updates": []}, NOW)
        self.assertEqual((c["added"], c["skipped"]), (0, 1))
        self.assertEqual(len(self.store.items), 1)

    def test_different_subject_same_day_is_not_duplicate(self):
        self.store.apply_extraction({"new": [new("Java", "Лаба 5", "2026-11-26")], "updates": []}, NOW)
        c = self.store.apply_extraction({"new": [new("Linear Algebra", "Лаба 5", "2026-11-26")], "updates": []}, NOW)
        self.assertEqual(c["added"], 1)

    def test_update_due_resets_reminders(self):
        self.store.apply_extraction({"new": [new("Java", "Лаба 5", "2026-11-22T10:00")], "updates": []}, NOW)
        item = self.store.items[0]
        item["reminded"] = ["24h"]
        c = self.store.apply_extraction({"new": [], "updates": [{"id": item["id"], "due": "2026-11-28T10:00"}]}, NOW)
        self.assertEqual(c["updated"], 1)
        self.assertTrue(item["due"].startswith("2026-11-28T10:00"))
        self.assertEqual(item["reminded"], [])

    def test_cancel(self):
        self.store.apply_extraction({"new": [new("Java", "Квиз", "2026-11-25", kind="quiz")], "updates": []}, NOW)
        item_id = self.store.items[0]["id"]
        c = self.store.apply_extraction({"new": [], "updates": [{"id": item_id, "cancelled": True}]}, NOW)
        self.assertEqual(c["cancelled"], 1)
        self.assertEqual(self.store.active(NOW), [])

    def test_unknown_update_id_and_bad_items_skipped(self):
        c = self.store.apply_extraction({"new": [
            new("Java", "", "2026-11-25"),           # нет названия
            new("Java", "Лаба", "когда-нибудь"),     # нет даты
            new("Java", "Лаба", "2031-01-01"),       # слишком далеко
            new("Java", "Лаба", "2026-10-01"),       # слишком давно
        ], "updates": [{"id": "nope", "due": "2026-11-30"}]}, NOW)
        self.assertEqual((c["added"], c["skipped"]), (0, 5))

    def test_unknown_kind_becomes_other(self):
        self.store.apply_extraction({"new": [new("Java", "Что-то", "2026-11-25", kind="essay")], "updates": []}, NOW)
        self.assertEqual(self.store.items[0]["kind"], "other")

    def test_old_items_purged(self):
        self.store.items.append({"id": "old", "subject": "X", "title": "Y", "due": (NOW - timedelta(days=40)).isoformat(),
                                 "status": "active", "reminded": []})
        self.store.apply_extraction({"new": [], "updates": []}, NOW)
        self.assertEqual(self.store.items, [])

    def test_persistence_roundtrip(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "deadlines.json")
            s = dl.DeadlineStore(path)
            s.apply_extraction({"new": [new("Java", "Лаба", "2026-11-25")], "updates": []}, NOW)
            s.cursor["-100"] = 42
            s.last_run = NOW.isoformat()
            s.save()
            s2 = dl.DeadlineStore(path)
            self.assertEqual(len(s2.items), 1)
            self.assertEqual(s2.cursor, {"-100": 42})
            self.assertEqual(s2.last_run, NOW.isoformat())


class ReminderTests(unittest.TestCase):
    def setUp(self):
        self.store = dl.DeadlineStore(path="")
        self.store.apply_extraction({"new": [new("Java", "Лаба 5", "2026-11-23T12:00")], "updates": []}, NOW)
        self.item = self.store.items[0]

    def test_no_reminder_far_away(self):
        self.assertEqual(self.store.due_reminders(NOW), [])

    def test_24h_then_3h(self):
        t = datetime(2026, 11, 22, 11, 30, tzinfo=BISHKEK_TZ)  # осталось больше суток
        self.assertEqual(self.store.due_reminders(t), [])
        t = datetime(2026, 11, 22, 13, 0, tzinfo=BISHKEK_TZ)  # осталось 23 ч
        self.assertEqual([tag for _, tag in self.store.due_reminders(t)], ["24h"])
        self.store.mark_reminded(self.item["id"], "24h")
        self.assertEqual(self.store.due_reminders(t), [])
        t = datetime(2026, 11, 23, 9, 30, tzinfo=BISHKEK_TZ)  # осталось 2.5 ч
        self.assertEqual([tag for _, tag in self.store.due_reminders(t)], ["3h"])
        self.store.mark_reminded(self.item["id"], "3h")
        self.assertEqual(self.store.due_reminders(t), [])

    def test_only_most_urgent_when_both_due(self):
        t = datetime(2026, 11, 23, 10, 0, tzinfo=BISHKEK_TZ)  # осталось 2 ч, напоминаний ещё не было
        self.assertEqual([tag for _, tag in self.store.due_reminders(t)], ["3h"])
        self.store.mark_reminded(self.item["id"], "3h")
        self.assertEqual(sorted(self.item["reminded"]), ["24h", "3h"])

    def test_quiet_hours(self):
        t = datetime(2026, 11, 22, 23, 30, tzinfo=BISHKEK_TZ)  # 24h-напоминание уже положено, но тихие часы
        self.assertEqual(self.store.due_reminders(t), [])
        t = datetime(2026, 11, 23, 6, 59, tzinfo=BISHKEK_TZ)
        self.assertEqual(self.store.due_reminders(t), [])
        t = datetime(2026, 11, 23, 7, 0, tzinfo=BISHKEK_TZ)
        self.assertEqual([tag for _, tag in self.store.due_reminders(t)], ["24h"])

    def test_past_due_never_reminded(self):
        store = dl.DeadlineStore(path="")
        store.apply_extraction({"new": [new("Java", "Прошедшая", "2026-11-20T10:00")], "updates": []}, NOW)
        self.assertEqual(store.due_reminders(NOW), [])


class RenderTests(unittest.TestCase):
    def test_render_list_and_exams(self):
        store = dl.DeadlineStore(path="")
        store.apply_extraction({"new": [
            new("Java", "Лаба 5", "2026-11-22T10:00", kind="lab", details="сдать в LMS"),
            new("Calculus", "Мидтерм", "2026-12-01T09:30", kind="midterm"),
        ], "updates": []}, NOW)
        text = dl.render_list(store.active(NOW), NOW, "пусто")
        self.assertIn("**Java** — Лаба 5", text)
        self.assertIn("завтра в 10:00", text)
        self.assertIn("в календарь", text)
        self.assertIn("сдать в LMS", text)
        exams = dl.render_exams(store, NOW)
        self.assertIn("Мидтерм", exams)
        self.assertIn("через 10 дн.", exams)
        self.assertNotIn("Лаба", exams)
        self.assertEqual(dl.render_list([], NOW, "пусто"), "пусто")

    def test_reminder_text(self):
        store = dl.DeadlineStore(path="")
        store.apply_extraction({"new": [new("Java", "Лаба 5", "2026-11-21T17:00")], "updates": []}, NOW)
        self.assertIn("ЧЕРЕЗ 3 ЧАСА", dl.render_reminder(store.items[0], "3h", NOW))
        self.assertIn("СЕГОДНЯ", dl.render_reminder(store.items[0], "24h", NOW))

    def test_extraction_prompt_contains_known_ids(self):
        store = dl.DeadlineStore(path="")
        store.apply_extraction({"new": [new("Java", "Лаба 5", "2026-11-25")], "updates": []}, NOW)
        prompt = dl.build_extraction_prompt(store, ["[10:00] msg"], NOW, "Пн: 08:00 Java")
        self.assertIn(f"id={store.items[0]['id']}", prompt)
        self.assertIn("2026-11-21 14:00", prompt)
        self.assertIn("[10:00] msg", prompt)


if __name__ == "__main__":
    unittest.main()
