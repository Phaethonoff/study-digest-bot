"""Тесты: задания из переписки — текст сообщения, на которое отвечают, контекст и преподаватели в промпте."""

import os
import sys
import unittest
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import deadlines as dl  # noqa: E402
from timeutil import BISHKEK_TZ  # noqa: E402

try:
    import main  # noqa: E402
    HAVE_DEPS = True
except ImportError:  # pragma: no cover
    HAVE_DEPS = False


class Reply:
    def __init__(self, mid):
        self.reply_to_msg_id = mid


class Msg:
    def __init__(self, mid, text, reply_to=None):
        self.id, self.text = mid, text
        self.date = datetime(2026, 11, 22, 13, 39, tzinfo=timezone.utc)  # 19:39 по Бишкеку
        self.reply_to = Reply(reply_to) if reply_to else None
        self.is_reply = bool(reply_to)
        self.photo = self.document = self.sticker = self.action = self.fwd_from = None


@unittest.skipUnless(HAVE_DEPS, "нужны зависимости бота (запускайте из venv)")
class MessageFormatTests(unittest.TestCase):
    def test_reply_shows_quoted_text_and_date(self):
        line = main.MessagePreprocessor.format_message_line(
            Msg(451, "Их тоже да", reply_to=449), "⚭", "https://t.me/c/1/451", reply_text="Тесты   OCS?"
        )
        self.assertIn("[22.11 19:39]", line)
        self.assertIn("[Ответ на #449: «Тесты OCS?»]", line)
        self.assertIn("Их тоже да", line)

    def test_long_quote_is_shortened(self):
        line = main.MessagePreprocessor.format_message_line(
            Msg(2, "ок", reply_to=1), "x", "link", reply_text="а" * 300
        )
        self.assertIn("…»]", line)
        self.assertLess(len(line), 250)

    def test_reply_without_known_text(self):
        line = main.MessagePreprocessor.format_message_line(Msg(2, "Да", reply_to=1), "x", "link")
        self.assertIn("[Ответ на #1]", line)

    def test_short_confirmations_are_not_noise(self):
        self.assertFalse(main.MessagePreprocessor.is_noise(Msg(1, "Да")))
        self.assertFalse(main.MessagePreprocessor.is_noise(Msg(1, "да!")))
        self.assertTrue(main.MessagePreprocessor.is_noise(Msg(1, "ок")))
        self.assertTrue(main.MessagePreprocessor.is_noise(Msg(1, "))")))

    def test_source_labels(self):
        from unittest import mock
        patches = [
            mock.patch.object(main, "NOTES_CHAT_IDS", set(main.chat_id_variants(-1001000000004))),
            mock.patch.object(main, "HW_CHAT_IDS", set(main.chat_id_variants(-1001000000003))),
            mock.patch.object(main, "COMSE_CHAT_IDS", set(main.chat_id_variants(-5000000002))),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.assertEqual(main.source_labels(-1001000000004, "Заметки")[0], "📝 [Мои заметки]")
        self.assertEqual(main.source_labels(-1001000000003, "Ho📖eWork")[0], "📚 [Канал ДЗ: Ho📖eWork]")
        self.assertEqual(main.source_labels(-5000000002, "COMSE-2026")[0], "🏛 [Официально: COMSE-26]")
        self.assertEqual(main.source_labels(-1001000000001, "Студенческий чат")[0], "👥 [Студчат]")


class PromptTests(unittest.TestCase):
    NOW = datetime(2026, 11, 22, 20, 0, tzinfo=BISHKEK_TZ)

    def test_context_and_teachers_in_prompt(self):
        store = dl.DeadlineStore(path="")
        prompt = dl.build_extraction_prompt(
            store, ["[22.11 19:39] Их тоже да"], self.NOW, "Пн: 08:00 Русский",
            context_lines=["[22.11 19:39] Тесты OCS?"], teachers_text="Русский язык — Ms. Ivanova",
        )
        self.assertIn("Контекст", prompt)
        self.assertIn("Тесты OCS?", prompt)
        self.assertIn("Ms. Ivanova", prompt)
        self.assertLess(prompt.index("Тесты OCS?"), prompt.index("Новые сообщения"))
        self.assertGreater(prompt.index("Их тоже да"), prompt.index("Новые сообщения"))

    def test_no_context_section_when_empty(self):
        prompt = dl.build_extraction_prompt(dl.DeadlineStore(path=""), ["x"], self.NOW, "")
        self.assertNotIn("Контекст", prompt)

    def test_system_prompt_mentions_conversation_rules(self):
        for phrase in ("Их тоже да", "OCS", "реферат", "Контекст", "по преподавателю"):
            self.assertIn(phrase, dl.EXTRACTION_SYSTEM_PROMPT)


if __name__ == "__main__":
    unittest.main()
