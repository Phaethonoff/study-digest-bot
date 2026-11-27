"""Тесты классификации чатов: несколько чатов ДЗ, чаты предметов, настройка через .env."""

import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

try:
    import main  # noqa: E402
    HAVE_DEPS = True
except ImportError:  # pragma: no cover
    HAVE_DEPS = False

BASE_ENV = {
    "TELEGRAM_API_ID": "1", "TELEGRAM_API_HASH": "x", "GEMINI_API_KEY": "k",
    "TARGET_CHAT_IDENTIFIER": "-1001000000001",
    "HW_CHAT_IDENTIFIER": "-1001000000003",
    "NOTES_CHAT_IDENTIFIER": "-1001000000004",
    "COMSE_CHAT_IDENTIFIER": "-5000000002",
    "EXTRA_HW_CHATS": "-1001000000005,-1001000000006",
    "SUBJECT_CHATS": "matan:-1001000000007,linal:-1001000000008,cs:-1001000000009,manas:-5000000010",
}


@unittest.skipUnless(HAVE_DEPS, "нужны зависимости бота (запускайте из venv)")
class ChatKindTests(unittest.TestCase):
    def setUp(self):
        # Изолируем глобальные реестры чатов от других тестов
        for name in ("NOTES_CHAT_IDS", "HW_CHAT_IDS", "COMSE_CHAT_IDS", "SUBJECT_CHAT_MAP"):
            patcher = mock.patch.object(main, name, type(getattr(main, name))(getattr(main, name)))
            patcher.start()
            self.addCleanup(patcher.stop)

    def load(self, **extra):
        env = dict(BASE_ENV, **extra)
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(main, "load_dotenv", lambda *a, **k: None):
            return main.Config.load()

    def test_id_variants(self):
        self.assertEqual(main.chat_id_variants(-1001000000007), ["-1001000000007", "1000000007", "1001000000007"])
        self.assertEqual(main.chat_id_variants(-5000000010), ["-5000000010", "5000000010"])

    def test_parse_subject_chats(self):
        self.assertEqual(
            main.parse_subject_chats(" matan:-100123 , Linal:-100456,broken, :x"),
            [("matan", "-100123"), ("linal", "-100456")],
        )

    def test_env_chats_added(self):
        cfg = self.load()
        ids = [str(c) for c in cfg.target_chats]
        for chat in ("-1001000000005", "-1001000000006"):  # дополнительные чаты ДЗ
            self.assertIn(chat, ids)
            self.assertEqual(main.chat_kind(int(chat)), "hw")
        self.assertEqual(main.chat_kind(-1001000000003), "hw")  # прежний чат ДЗ остался
        expected = {"-1001000000007": "matan", "-1001000000008": "linal", "-1001000000009": "cs", "-5000000010": "manas"}
        for chat, subject in expected.items():
            self.assertIn(chat, ids)
            self.assertEqual(main.chat_kind(int(chat)), "subject")
            self.assertEqual(main.chat_subject(int(chat)), subject)
            # Telethon может отдать ID без -100 — тип всё равно определяется
            self.assertEqual(main.chat_subject(main.chat_id_variants(chat)[1]), subject)
        # Чаты, которые просили НЕ добавлять
        for skipped in ("-1001000000011", "-1001000000012", "-5000000013", "-5000000014", "-5000000015"):
            self.assertNotIn(skipped, ids)
        self.assertEqual(len(ids), len(set(ids)), "чаты не дублируются")

    def test_no_chats_without_env(self):
        env = {"TELEGRAM_API_ID": "1", "TELEGRAM_API_HASH": "x", "GEMINI_API_KEY": "k"}
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(main, "load_dotenv", lambda *a, **k: None):
            cfg = main.Config.load()
        self.assertEqual(cfg.target_chats, [], "в коде нет зашитых ID чатов")

    def test_env_overrides_and_disable(self):
        cfg = self.load(EXTRA_HW_CHATS="none", SUBJECT_CHATS="java:-100777")
        ids = [str(c) for c in cfg.target_chats]
        self.assertNotIn("-1001000000005", ids)
        self.assertNotIn("-1001000000007", ids)
        self.assertIn("-100777", ids)
        self.assertEqual(main.chat_subject(-100777), "java")

    def test_kinds_routing(self):
        self.load()
        kinds = {main.chat_kind(c) for c in (-1001000000001, -5000000002, -1001000000003, -1001000000004, -1001000000007)}
        self.assertEqual(kinds, {"student", "comse", "hw", "notes", "subject"})
        self.assertIn("subject", main.KINDS_FOR_DEADLINES)
        self.assertIn("hw", main.KINDS_FOR_DEADLINES)


if __name__ == "__main__":
    unittest.main()
