"""Тесты: срок «к паре» берётся из расписания, а не из догадки модели."""

import os
import sys
import unittest
from datetime import date, datetime
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import deadlines as dl  # noqa: E402
import schedule_data as sd  # noqa: E402
from timeutil import BISHKEK_TZ  # noqa: E402

# Ключи дней: 0 — понедельник. 30.11.2026 — понедельник.
LIVE = {
    "0": [{"time": "08.00-08.40", "subject": "★ Russian language", "room": "B104", "details": ""}],
    "2": [
        {"time": "08.00-08.40", "subject": "Introduction to Eng & CS", "room": "B101", "details": ""},
        {"time": "09.30-10.10", "subject": "CALCULUS I", "room": "B101", "details": ""},
        {"time": "11.00-11.40", "subject": "Programming language (Java)", "room": "B111", "details": ""},
    ],
    "3": [
        {"time": "08.00-08.40", "subject": "LINEAR ALGEBRA", "room": "B101", "details": ""},
        {"time": "09.30-10.10", "subject": "CALCULUS I", "room": "B101", "details": ""},
        {"time": "13.15-13.55", "subject": "LINEAR ALGEBRA", "room": "B101", "details": ""},
    ],
    "5": [
        {"time": "10.15-10.55", "subject": "Manas Studies", "room": "web", "details": ""},
        {"time": "12.25-13.05", "subject": "LUNCH TIME", "room": "", "details": ""},
    ],
}
NOW = datetime(2026, 11, 30, 0, 30, tzinfo=BISHKEK_TZ)


def at(y, mo, d, h, mi):
    return datetime(y, mo, d, h, mi, tzinfo=BISHKEK_TZ)


class SubjectKeyTests(unittest.TestCase):
    def test_mapping(self):
        cases = {
            "CALCULUS I": "matan", "Calculus": "matan", "LINEAR ALGEBRA": "linal", "Линал": "linal",
            "Programming language (Java)": "java", "Introduction to Eng & CS": "cs",
            "★ English language": "english", "★ Russian language": "russian", "Manas Studies": "manas",
            "★ Geography of Kyrgyzstan": "geo", "★ Physical Education": "pe", "Advisor hour": None,
        }
        for text, key in cases.items():
            with self.subTest(text=text):
                self.assertEqual(sd.subject_key_for(text), key)

    def test_lunch_is_not_a_lesson(self):
        lessons, _ = sd.get_day_lessons(5, LIVE)
        self.assertEqual([l["subject"] for l in lessons], ["Manas Studies"])


class LessonStartTests(unittest.TestCase):
    def test_lesson_on_that_day(self):
        self.assertEqual(sd.lesson_start("matan", date(2026, 12, 2), live=LIVE), at(2026, 12, 2, 9, 30))
        self.assertEqual(sd.lesson_start("russian", date(2026, 11, 30), live=LIVE), at(2026, 11, 30, 8, 0))

    def test_first_of_two_lessons(self):
        self.assertEqual(sd.lesson_start("linal", date(2026, 12, 3), live=LIVE), at(2026, 12, 3, 8, 0))

    def test_no_lesson_that_day_takes_next_one(self):
        # В понедельник Calculus нет — ближайшая пара в среду
        self.assertEqual(sd.lesson_start("matan", date(2026, 11, 30), live=LIVE), at(2026, 12, 2, 9, 30))

    def test_not_before_skips_started_lesson(self):
        start = sd.lesson_start("linal", date(2026, 12, 3), not_before=at(2026, 12, 3, 9, 0), live=LIVE)
        self.assertEqual(start, at(2026, 12, 3, 13, 15))

    def test_unknown_subject(self):
        self.assertIsNone(sd.lesson_start(None, date(2026, 12, 2), live=LIVE))
        self.assertIsNone(sd.lesson_start("other", date(2026, 12, 2), live=LIVE))


def resolver(key, text, day, not_before=None):
    return sd.lesson_start(key or sd.subject_key_for(text), day, live=LIVE)


def new(subject, due, due_type, key="other", title="Задание"):
    return {"subject": subject, "subject_key": key, "title": title, "due": due, "due_type": due_type,
            "kind": "homework", "link": "https://t.me/c/1/2"}


class ApplyExtractionTests(unittest.TestCase):
    def add(self, item, with_resolver=True):
        store = dl.DeadlineStore(path="")
        store.apply_extraction({"new": [item], "updates": []}, NOW, lesson_resolver=resolver if with_resolver else None)
        return store.items[0]

    def test_model_guess_0800_replaced_by_real_lesson_time(self):
        it = self.add(new("Calculus", "2026-12-02T08:00", "lesson", key="matan"))
        self.assertEqual(it["due"], at(2026, 12, 2, 9, 30).isoformat())
        self.assertFalse(it["all_day"])
        self.assertEqual(it["due_type"], "lesson")

    def test_lesson_without_time(self):
        it = self.add(new("Linear Algebra", "2026-12-03", "lesson", key="linal"))
        self.assertEqual(it["due"], at(2026, 12, 3, 8, 0).isoformat())

    def test_subject_key_guessed_from_name(self):
        it = self.add(new("Calculus", "2026-12-02", "lesson", key="other"))
        self.assertEqual(it["due"], at(2026, 12, 2, 9, 30).isoformat())

    def test_exact_time_kept(self):
        it = self.add(new("Java", "2026-12-02T21:40", "exact", key="java"))
        self.assertEqual(it["due"], at(2026, 12, 2, 21, 40).isoformat())

    def test_end_of_day(self):
        it = self.add(new("Java", "2026-12-04T08:00", "end_of_day", key="java"))
        self.assertEqual(it["due"], at(2026, 12, 4, 23, 59).isoformat())
        self.assertTrue(it["all_day"])

    def test_without_resolver_time_unchanged(self):
        it = self.add(new("Calculus", "2026-12-02T08:00", "lesson", key="matan"), with_resolver=False)
        self.assertEqual(it["due"], at(2026, 12, 2, 8, 0).isoformat())

    def test_unknown_subject_keeps_model_value(self):
        it = self.add(new("Кураторский час", "2026-12-04T14:00", "lesson"))
        self.assertEqual(it["due"], at(2026, 12, 4, 14, 0).isoformat())

    def test_update_with_lesson_due_resnaps(self):
        store = dl.DeadlineStore(path="")
        store.apply_extraction({"new": [new("Calculus", "2026-12-02", "lesson", key="matan")], "updates": []},
                               NOW, lesson_resolver=resolver)
        item = store.items[0]
        store.apply_extraction({"new": [], "updates": [{"id": item["id"], "due": "2026-12-03T08:00", "due_type": "lesson"}]},
                               NOW, lesson_resolver=resolver)
        self.assertEqual(item["due"], at(2026, 12, 3, 9, 30).isoformat())

    def test_schema_requires_due_type(self):
        required = dl.EXTRACTION_SCHEMA["properties"]["new"]["items"]["required"]
        self.assertIn("due_type", required)
        self.assertIn("subject_key", required)
        self.assertIn("lesson", dl.EXTRACTION_SYSTEM_PROMPT)


class MainResolverTests(unittest.TestCase):
    def test_main_resolver_uses_live_schedule(self):
        try:
            import main
        except ImportError:  # pragma: no cover
            self.skipTest("нужны зависимости бота")
        with mock.patch.object(sd, "load_live_schedule", return_value=(LIVE, None)):
            self.assertEqual(main.resolve_lesson_due(None, "CALCULUS I", date(2026, 12, 2)), at(2026, 12, 2, 9, 30))


if __name__ == "__main__":
    unittest.main()
