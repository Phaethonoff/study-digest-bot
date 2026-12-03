"""
Тесты локальных команд с сервера (файлы в triggers/). Сеть и Telegram не нужны.
"""

import asyncio
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import server_triggers as st  # noqa: E402

try:
    import main  # noqa: E402
    HAVE_DEPS = True
except ImportError:  # pragma: no cover
    HAVE_DEPS = False


def touch(path, content=""):
    with open(path, "w", encoding="utf-8") as f:
        f.write(content)


class TakeTriggersTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = os.path.join(self.tmp.name, "triggers")

    def tearDown(self):
        self.tmp.cleanup()

    def test_creates_dir_and_returns_nothing(self):
        self.assertEqual(st.take_triggers(self.dir), [])
        self.assertTrue(os.path.isdir(self.dir))

    def test_takes_and_removes_known_commands(self):
        os.makedirs(self.dir)
        touch(os.path.join(self.dir, "hw"))
        touch(os.path.join(self.dir, "hw_rescan"), "5\n")
        touch(os.path.join(self.dir, "other"))
        self.assertEqual(st.take_triggers(self.dir), [("hw", None), ("hw_rescan", 5)])
        self.assertEqual(sorted(os.listdir(self.dir)), ["other"])
        self.assertEqual(st.take_triggers(self.dir), [])

    def test_rescan_days_bounds(self):
        self.assertEqual(st._rescan_days(""), 3)
        self.assertEqual(st._rescan_days("0"), 1)
        self.assertEqual(st._rescan_days("100"), 14)
        self.assertEqual(st._rescan_days("за 7 дней"), 7)

    def test_write_result(self):
        os.makedirs(self.dir)
        st.write_result("hw", "2026-12-01T12:00:00+06:00", counts={"added": 1}, trigger_dir=self.dir)
        with open(os.path.join(self.dir, st.RESULT_FILE), encoding="utf-8") as f:
            data = json.load(f)
        self.assertTrue(data["ok"])
        self.assertEqual(data["command"], "hw")
        self.assertEqual(data["counts"], {"added": 1})
        st.write_result("hw", "x", error="boom", trigger_dir=self.dir)
        with open(os.path.join(self.dir, st.RESULT_FILE), encoding="utf-8") as f:
            data = json.load(f)
        self.assertFalse(data["ok"])
        self.assertEqual(data["error"], "boom")


@unittest.skipUnless(HAVE_DEPS, "нужны зависимости из requirements.txt")
class ProcessServerTriggersTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = os.path.join(self.tmp.name, "triggers")
        os.makedirs(self.dir)

    def tearDown(self):
        self.tmp.cleanup()

    def run_process(self, extraction):
        reports = []

        async def report(key, text):
            reports.append((key, text))

        with mock.patch.object(main, "run_deadline_extraction", extraction):
            results = asyncio.run(main.process_server_triggers(None, None, None, report, trigger_dir=self.dir))
        return results, reports

    def test_runs_refresh_and_rescan(self):
        touch(os.path.join(self.dir, "hw"))
        touch(os.path.join(self.dir, "hw_rescan"), "2")
        calls = []

        async def extraction(client, config, store, rescan_days=None):
            calls.append(rescan_days)
            return {"added": 0, "messages": 0}

        results, reports = self.run_process(extraction)
        self.assertEqual(calls, [None, 2])
        self.assertEqual([r["command"] for r in results], ["hw", "hw_rescan"])
        self.assertTrue(all(r["ok"] for r in results))
        self.assertEqual(reports, [])

    def test_error_is_written_and_reported(self):
        touch(os.path.join(self.dir, "hw"))

        async def extraction(client, config, store, rescan_days=None):
            raise RuntimeError("нет сети")

        results, reports = self.run_process(extraction)
        self.assertFalse(results[0]["ok"])
        self.assertIn("нет сети", results[0]["error"])
        self.assertEqual(len(reports), 1)


if __name__ == "__main__":
    unittest.main()
