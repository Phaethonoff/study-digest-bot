"""Тесты расписания из Google Sheets, команды /now и времени (Бишкек, тихоокеанские сутки квоты)."""

import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import schedule_data as sd  # noqa: E402
from timeutil import BISHKEK_TZ, next_pacific_midnight, pacific_day, to_bishkek  # noqa: E402

LIVE = {
    "4": [  # пятница
        {"time": "09.30-10.10", "subject": "Programming language (Java)", "room": "LAB3", "details": "Ms. Azhar"},
        {"time": "11.00-11.40", "subject": "LINEAR ALGEBRA", "room": "B101", "details": ""},
        {"time": "14.00-14.40", "subject": "Advisor hour", "room": "B113", "details": ""},
    ],
    "5": [],  # суббота: в таблице пар нет
}


def at(day, h, m):
    return datetime(2026, 11, day, h, m, tzinfo=BISHKEK_TZ)  # 16.11.2026 — понедельник


class LiveScheduleTests(unittest.TestCase):
    def test_sheets_override_builtin_times(self):
        lessons, source = sd.get_day_lessons(4, LIVE)
        self.assertEqual(source, "sheets")
        self.assertEqual([l["subject"] for l in lessons], ["Programming language (Java)", "LINEAR ALGEBRA", "Advisor hour"])
        # Java: начало совпадает со встроенным — берём полную длительность оттуда
        self.assertEqual(lessons[0]["time"], "09:30–10:10 • 10:15–10:55")
        # Линал в 11:00 — во встроенном расписании такая же пара, берём её полное время
        self.assertEqual(lessons[1]["time"], "11:00–11:40 • 11:45–12:25")
        # Кураторский час — 40 минут
        self.assertEqual(lessons[2]["time"], "14:00–14:40")

    def test_sheets_lesson_without_builtin_twin_gets_standard_length(self):
        live = {"4": [{"time": "15.00-15.40", "subject": "Extra lecture", "room": "B300", "details": ""}]}
        lessons, _ = sd.get_day_lessons(4, live)
        self.assertEqual(lessons[0]["time"], "15:00–16:25")

    def test_group_a_uses_builtin_even_if_sheets_has_data(self):
        lessons, source = sd.get_day_lessons(4, LIVE, group="A")
        self.assertEqual(source, "builtin")
        self.assertEqual([l["subject"] for l in lessons][-2:], ["Programming language (Java)", "Кураторский час (Advisor hour)"])
        self.assertEqual(lessons[-2]["room"], "LAB4 211")

    def test_empty_day_in_sheets_means_no_lessons(self):
        lessons, source = sd.get_day_lessons(5, LIVE)
        self.assertEqual((lessons, source), ([], "sheets"))

    def test_missing_day_falls_back_to_builtin(self):
        lessons, source = sd.get_day_lessons(0, LIVE)
        self.assertEqual(source, "builtin")
        self.assertTrue(lessons)

    def test_no_cache_falls_back_to_builtin(self):
        lessons, source = sd.get_day_lessons(4, {})
        self.assertEqual(source, "builtin")

    def test_load_live_schedule_from_file(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "schedule_cache.json")
            with open(path, "w", encoding="utf-8") as f:
                json.dump({"comse26b_schedule": LIVE, "last_check": "2026-11-20T07:00:00"}, f)
            days, last = sd.load_live_schedule(path)
            self.assertEqual(days, LIVE)
            self.assertEqual(last, "2026-11-20T07:00:00")


class NowTests(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(sd, "load_live_schedule", return_value=(LIVE, None))
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_during_lesson(self):
        text = sd.get_now_text(at(20, 9, 40))
        self.assertIn("Идёт:** Programming language (Java)", text)
        self.assertIn("осталось 75 мин", text)
        self.assertIn("Следующая:** LINEAR ALGEBRA", text)

    def test_between_lessons(self):
        text = sd.get_now_text(at(20, 12, 30))
        self.assertNotIn("Идёт", text)
        self.assertIn("Следующая:** Advisor hour", text)
        self.assertIn("через 1 ч 30 мин", text)

    def test_after_last_lesson_shows_next_school_day(self):
        text = sd.get_now_text(at(20, 16, 0))
        self.assertIn("пары закончились", text)
        # суббота в таблице пустая, воскресенье пустое — следующий учебный день понедельник (встроенное)
        self.assertIn("Понедельник первая пара", text)

    def test_schedule_text_has_source(self):
        _, text = sd.get_schedule_for_day(4)
        self.assertIn("Google Sheets", text)
        self.assertIn("LINEAR ALGEBRA", text)


class GroupTests(unittest.TestCase):
    REF = datetime(2026, 11, 21, 10, 0, tzinfo=BISHKEK_TZ)  # суббота

    def test_parse_group_variants(self):
        cases = {
            "/today": (5, "сегодня", "B"),
            "/today a": (5, "сегодня", "A"),
            "пары а": (5, "сегодня", "A"),            # кириллическая «а»
            "пары b": (5, "сегодня", "B"),
            "пары завтра a": (6, "завтра", "A"),
            "пары в пятницу": (4, "пятницу", "B"),    # «в» — предлог, а не группа
            "пары в пятницу a": (4, "пятницу", "A"),
            "расписание на понедельник группа а": (0, "понедельник", "A"),
            "пары 09.10 a": (4, "09.10", "A"),
            "/tomorrow b": (6, "завтра", "B"),
        }
        for query, expected in cases.items():
            with self.subTest(query=query):
                self.assertEqual(sd.parse_schedule_query(query, ref_dt=self.REF), expected)

    def test_unparseable_returns_none_with_group(self):
        self.assertEqual(sd.parse_schedule_query("пары когда-нибудь a", ref_dt=self.REF), (None, None, "A"))

    def test_extract_group(self):
        self.assertEqual(sd.extract_group(""), ("B", ""))
        self.assertEqual(sd.extract_group("a"), ("A", ""))
        self.assertEqual(sd.extract_group("group b"), ("B", ""))
        self.assertEqual(sd.extract_group("завтра"), ("B", "завтра"))

    def test_schedule_text_for_group_a(self):
        _, text = sd.get_schedule_for_day(2, group="a")
        self.assertIn("COMSE-26A", text)
        self.assertIn("B110 LAB", text)
        self.assertIn("встроенное расписание COMSE-26A", text)

    def test_now_for_group_a(self):
        with mock.patch.object(sd, "load_live_schedule", return_value=(LIVE, None)):
            text = sd.get_now_text(at(20, 12, 40), group="A")  # пятница, у группы A Java с 12:30
        self.assertIn("COMSE-26A", text)
        self.assertIn("Идёт:** Programming language (Java)", text)
        self.assertIn("LAB4 211", text)


class TimeTests(unittest.TestCase):
    def test_to_bishkek(self):
        utc = datetime(2026, 11, 21, 20, 30, tzinfo=timezone.utc)
        self.assertEqual(to_bishkek(utc).strftime("%d %H:%M"), "22 02:30")
        self.assertEqual(to_bishkek(datetime(2026, 11, 21, 20, 30)).hour, 2, "наивное время считается UTC")

    def test_pacific_day_winter_and_summer(self):
        # Зима (PST, UTC−8): 07:59 UTC — ещё вчера, 08:00 UTC — уже сегодня
        self.assertEqual(pacific_day(datetime(2026, 11, 22, 7, 59, tzinfo=timezone.utc)), "2026-11-21")
        self.assertEqual(pacific_day(datetime(2026, 11, 22, 8, 0, tzinfo=timezone.utc)), "2026-11-22")
        # Лето (PDT, UTC−7)
        self.assertEqual(pacific_day(datetime(2026, 7, 1, 6, 59, tzinfo=timezone.utc)), "2026-06-30")
        self.assertEqual(pacific_day(datetime(2026, 7, 1, 7, 0, tzinfo=timezone.utc)), "2026-07-01")

    def test_next_pacific_midnight(self):
        self.assertEqual(
            next_pacific_midnight(datetime(2026, 11, 21, 12, 0, tzinfo=timezone.utc)),
            datetime(2026, 11, 22, 8, 0, tzinfo=timezone.utc),
        )
        self.assertEqual(
            next_pacific_midnight(datetime(2026, 7, 1, 12, 0, tzinfo=timezone.utc)),
            datetime(2026, 7, 2, 7, 0, tzinfo=timezone.utc),
        )


if __name__ == "__main__":
    unittest.main()
