"""
Сквозная проверка обработчика команд на поддельном Telegram и поддельном Gemini.

Нужны установленные зависимости (telethon, google-genai): тест запускается из venv.
Без них тест пропускается. Реальные файлы проекта (last_read.json, deadlines.json,
usage_stats.json) не трогаются: всё пишется во временную папку.
"""

import json
import os
import sys
import tempfile
import unittest
from datetime import timedelta
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

try:
    import main  # noqa: E402
    import deadlines as dl  # noqa: E402
    import state_manager  # noqa: E402
    from ai_engine import GeminiEngine, QuotaTracker, ResponseCache  # noqa: E402
    from timeutil import bishkek_now  # noqa: E402
    HAVE_DEPS = True
except ImportError:  # pragma: no cover
    HAVE_DEPS = False

OWNER, MEMBER, MEMBER2, STRANGER = 1, 11, 12, 999
STUDENT_CHAT, COMSE, HW, NOTES = -1001000000001, -5000000002, -1001000000003, -1001000000004


class Entity:
    def __init__(self, key, username=None, title=None):
        self.key = key
        self.id = abs(int(key)) if str(key).lstrip("-").isdigit() else 4242
        self.username = username
        self.title = title or str(key)
        self.first_name, self.last_name = "Имя", str(key)


class Msg:
    def __init__(self, mid, date, text, sender_id):
        self.id, self.date, self.text, self.raw_text, self.message = mid, date, text, text, text
        self.sender_id, self.sender = sender_id, None
        self.photo = self.document = self.sticker = self.action = None
        self.reply_to = self.fwd_from = self.voice = self.video_note = self.audio = self.file = None
        self.is_reply = False


class Sent:
    def __init__(self, log, dest, text, buttons):
        self.log, self.dest = log, dest
        self.log.append({"kind": "send", "dest": dest, "text": text, "buttons": buttons})

    async def edit(self, text, buttons=None, **_):
        self.log.append({"kind": "edit", "dest": self.dest, "text": text, "buttons": buttons})

    async def delete(self):
        pass


class FakeClient:
    instances = []

    def __init__(self, session, api_id=0, api_hash="", uid=5000, chats=None, members=None):
        self.session, self.uid = session, uid
        self.chats = chats or {}
        self.members = members or {}
        self.handlers = []
        self.log = []
        FakeClient.instances.append(self)

    def on(self, ev):
        def deco(fn):
            self.handlers.append((type(ev).__name__, fn))
            return fn
        return deco

    async def start(self, bot_token=None):
        return self

    async def get_me(self):
        return Entity(self.uid, username="fake_bot")

    async def get_entity(self, x):
        return Entity(x)

    def iter_messages(self, entity, limit=100, offset_id=0, min_id=0, offset_date=None):
        msgs = sorted(self.chats.get(entity.key, []), key=lambda m: m.id, reverse=True)

        async def gen():
            n = 0
            for m in msgs:
                if min_id and m.id <= min_id:
                    continue
                if offset_id and m.id >= offset_id:
                    continue
                if offset_date and m.date > offset_date:
                    continue
                if n >= limit:
                    return
                n += 1
                yield m
        return gen()

    def iter_participants(self, chat):
        async def gen():
            for uid in self.members.get(chat, ()):
                yield Entity(uid)
        return gen()

    async def send_message(self, dest, text, parse_mode=None, buttons=None, **_):
        return Sent(self.log, dest, text, buttons)

    async def download_media(self, *a, **k):
        return b""

    async def __call__(self, request):
        return None

    async def run_until_disconnected(self):
        return None


class Event:
    def __init__(self, bot, text, sender, chat=None, private=True):
        self.bot = bot
        self.raw_text, self.sender_id = text, sender
        self.chat_id = chat if chat is not None else sender
        self.is_private, self.out, self.id = private, False, 1
        self.photo = self.media = None
        self.message = Msg(1, bishkek_now(), text, sender)

    async def reply(self, text, buttons=None, **_):
        return Sent(self.bot.log, self.chat_id, text, buttons)


class CallbackEvent:
    def __init__(self, bot, data, sender, chat=None):
        self.bot, self.data = bot, data.encode()
        self.sender_id = sender
        self.chat_id = chat if chat is not None else sender
        self.is_private = chat is None

    async def answer(self, *a, **k):
        pass

    async def respond(self, text, buttons=None, **_):
        return Sent(self.bot.log, self.chat_id, text, buttons)


class FakeGemini:
    """Отвечает по назначению запроса и считает вызовы."""

    def __init__(self):
        self.calls = []

    async def __call__(self, model, contents, system_instruction, json_schema, use_thinking):
        kind = "extract" if json_schema else ("ask" if system_instruction == main.GeminiSummarizer.ASK_SYSTEM_PROMPT else "digest")
        self.calls.append(kind)
        if kind == "extract":
            due = (bishkek_now() + timedelta(days=5)).strftime("%Y-%m-%dT09:30")
            return json.dumps({"new": [{"subject": "Calculus", "title": "Мидтерм 1", "due": due,
                                        "kind": "midterm", "link": "https://t.me/c/5000000002/3"}],
                               "updates": []})
        if kind == "ask":
            return "• Мидтерм по матану через 5 дней ([источник](https://t.me/c/5000000002/3))"
        return "📌 **ВАЖНЫЕ ОБЪЯВЛЕНИЯ**\n• Тестовое объявление ([источник](https://t.me/c/1000000001/2))"


@unittest.skipUnless(HAVE_DEPS, "нужны зависимости бота (запускайте из venv)")
class BotFlowTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        tmp = self.tmp.name
        now = bishkek_now()
        chats = {
            STUDENT_CHAT: [Msg(1, now - timedelta(hours=30), "старое сообщение студчата", MEMBER),
                        Msg(2, now - timedelta(hours=2), "завтра пара в другой аудитории", MEMBER)],
            COMSE: [Msg(3, now - timedelta(hours=1), "Мидтерм по Calculus через пять дней", OWNER)],
            HW: [Msg(4, now - timedelta(hours=3), "ДЗ по Java: лаба 5", OWNER)],
            NOTES: [Msg(5, now - timedelta(hours=4), "личная заметка", OWNER)],
        }
        members = {STUDENT_CHAT: [MEMBER, MEMBER2], COMSE: [MEMBER]}

        FakeClient.instances = []
        self.user = FakeClient("user", uid=OWNER, chats=chats, members=members)
        self.gemini = FakeGemini()

        orig_store = dl.DeadlineStore
        patches = [
            # ID чатов теперь задаются только в .env — регистрируем тестовые чаты напрямую
            mock.patch.object(main, "NOTES_CHAT_IDS", set(main.chat_id_variants(NOTES))),
            mock.patch.object(main, "HW_CHAT_IDS", set(main.chat_id_variants(HW))),
            mock.patch.object(main, "COMSE_CHAT_IDS", set(main.chat_id_variants(COMSE))),
            mock.patch.object(main, "TelegramClient", lambda *a, **k: FakeClient(a[0] if a else "bot", chats=chats, members=members)),
            mock.patch.object(main, "schedule_watcher_loop", self._noop_loop),
            mock.patch.object(dl, "DeadlineStore", lambda path=None: orig_store(os.path.join(tmp, "deadlines.json"))),
            mock.patch.object(state_manager, "STATE_FILE", os.path.join(tmp, "last_read.json")),
            mock.patch.object(main, "_ENGINE", GeminiEngine(
                self.gemini, ["m1"], ["v1"], QuotaTracker(path=""), ResponseCache(), retry_delay=0,
            )),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

        self.config = main.Config(
            telegram_api_id=1, telegram_api_hash="x", telegram_session_name="s", gemini_api_key="k",
            target_chats=[STUDENT_CHAT, COMSE, NOTES, HW], output_chat_identifier="@digest_channel",
            target_limit=100, telegram_bot_token="t", notes_chat=NOTES, hw_chat=HW, user_daily_ai_limit=4,
        )
        await main.run_listener(self.user, self.config)
        self.bot = [c for c in FakeClient.instances if c.session == "digest_bot_session"][0]
        self.on_message = [fn for kind, fn in self.bot.handlers if kind == "NewMessage"][0]
        self.on_button = [fn for kind, fn in self.bot.handlers if kind == "CallbackQuery"][0]

    async def asyncTearDown(self):
        self.tmp.cleanup()

    @staticmethod
    async def _noop_loop(*a, **k):
        return None

    async def say(self, text, sender, chat=None, private=True):
        start = len(self.bot.log)
        await self.on_message(Event(self.bot, text, sender, chat, private))
        return self.bot.log[start:]

    async def press(self, data, sender):
        start = len(self.bot.log)
        await self.on_button(CallbackEvent(self.bot, "c:" + data, sender))
        return self.bot.log[start:]

    @staticmethod
    def texts(out):
        return "\n".join(o["text"] for o in out)

    async def test_full_flow(self):
        # Уведомление владельцу о запуске
        self.assertTrue(any(o["dest"] == OWNER and "Бот запущен" in o["text"] for o in self.bot.log))

        # Посторонний — отказ
        out = await self.say("/hw", STRANGER)
        self.assertTrue(out[0]["text"].startswith("⛔"))

        # /now — мгновенно, с кнопками
        out = await self.say("/now", MEMBER)
        self.assertIn("Сейчас", out[0]["text"])
        self.assertIsNotNone(out[0]["buttons"])

        # /hw — из пустой базы, без Gemini
        out = await self.say("/hw", MEMBER)
        self.assertIn("ДЕДЛАЙНЫ НА 14 ДНЕЙ", self.texts(out))
        self.assertIn("дедлайнов не зафиксировано", self.texts(out))
        self.assertEqual(self.gemini.calls, [])

        # /hw обновить — извлечение дедлайнов (1 запрос), затем список
        out = await self.say("/hw обновить", MEMBER)
        self.assertEqual(self.gemini.calls, ["extract"])
        self.assertIn("новых 1", self.texts(out))
        self.assertIn("**Calculus** — Мидтерм 1", self.texts(out))

        # /hw перепроверить — только владелец; повторное извлечение не плодит дубли
        out = await self.say("/hw перепроверить", MEMBER2)
        self.assertTrue(any(o["text"].startswith("🔒") for o in out))
        out = await self.say("/hw перепроверить 2", OWNER)
        self.assertEqual(self.gemini.calls[-1], "extract")
        self.assertIn("за 2 дн. заново", self.texts(out))
        self.assertIn("новых 0", self.texts(out))

        # /exams — обратный отсчёт из базы
        out = await self.say("/exams", MEMBER)
        self.assertIn("через 5 дн.", self.texts(out))

        # /digest — личная отметка: первый раз за последние 24 часа
        out = await self.say("/digest", MEMBER)
        self.assertEqual(self.gemini.calls[-1], "digest")
        digest_text = self.texts(out)
        self.assertIn("ЗА ПОСЛЕДНИЕ 24 ЧАСА", digest_text)
        self.assertIn("Тестовое объявление", digest_text)
        self.assertIsNotNone(out[-1]["buttons"], "кнопки под статусом")
        with open(state_manager.STATE_FILE, encoding="utf-8") as f:
            saved = json.load(f)
        self.assertIn(f"u{MEMBER}:{STUDENT_CHAT}", saved)

        # Повторный /digest того же человека — ничего нового, Gemini не вызывается
        calls = len(self.gemini.calls)
        out = await self.say("/digest", MEMBER)
        self.assertIn("ничего нового", self.texts(out))
        self.assertEqual(len(self.gemini.calls), calls)

        # Другой одногруппник получает свою сводку; тот же набор сообщений — ответ из кэша
        out = await self.say("/digest", MEMBER2)
        self.assertIn("Тестовое объявление", self.texts(out))
        self.assertEqual(len(self.gemini.calls), calls, "ответ из кэша, квота не потрачена")

        # /ask — вопрос по переписке (4-й запрос MEMBER к ИИ — ещё в лимите)
        out = await self.say("/ask когда мидтерм по матану?", MEMBER)
        self.assertEqual(self.gemini.calls[-1], "ask")
        self.assertIn("Мидтерм по матану через 5 дней", self.texts(out))

        # Лимит MEMBER исчерпан (4 в сутки): вопрос в личке со «?» больше не идёт в Gemini
        calls = len(self.gemini.calls)
        out = await self.say("а где будет мидтерм?", MEMBER)
        self.assertIn("лимит запросов к ИИ", self.texts(out))
        self.assertEqual(len(self.gemini.calls), calls)
        # ...но мгновенные команды работают
        out = await self.say("/today", MEMBER)
        self.assertIn("РАСПИСАНИЕ", self.texts(out))
        self.assertIn("[COMSE-26B]", self.texts(out))
        out = await self.say("пары а", MEMBER)
        self.assertIn("[COMSE-26A]", self.texts(out))
        self.assertIn("COMSE-26A", self.texts(out))
        out = await self.say("/now a", MEMBER)
        self.assertIn("COMSE-26A", self.texts(out))

        # /notes — только владелец
        out = await self.say("/notes", MEMBER2)
        self.assertTrue(any(o["text"].startswith("🔒") for o in out))

        # /stats — только владелец
        out = await self.say("/stats", MEMBER2)
        self.assertIn("только владельцу", self.texts(out))
        out = await self.say("/stats", OWNER)
        self.assertIn("СТАТИСТИКА", self.texts(out))
        self.assertIn("Ответов из кэша", self.texts(out))

        # /missed 2 у владельца (без лимита): сводка + дедлайны вперёд
        out = await self.say("/missed 2", OWNER)
        self.assertIn("ЗА ПОСЛЕДНИЕ 2 ДН.", self.texts(out))
        self.assertIn("А ВПЕРЕДИ", self.texts(out))

        # /morning — из базы, без запроса к Gemini
        calls = len(self.gemini.calls)
        out = await self.say("/morning", MEMBER2)
        self.assertIn("ДОБРОЕ УТРО", self.texts(out))
        self.assertIn("Calculus", self.texts(out))
        self.assertEqual(len(self.gemini.calls), calls)

        # Кнопка: «Пара сейчас»
        out = await self.press("/now", MEMBER2)
        self.assertIn("Сейчас", self.texts(out))
        # Кнопка от постороннего — отказ
        out = await self.press("/digest вчера", STRANGER + 1)
        self.assertTrue(out and out[0]["text"].startswith("⛔"))

        # Чат публикаций: админ пишет анонимно (отправителя нет или он равен самому чату) — права владельца
        output_chat = -1004242  # FakeClient.get_entity("@digest_channel") → id 4242
        out = await self.say("/now@digest_test_bot", None, chat=output_chat, private=False)
        self.assertIn("Сейчас", self.texts(out))
        out = await self.say("/stats", output_chat, chat=output_chat, private=False)
        self.assertIn("СТАТИСТИКА", self.texts(out))
        # ...а обычный посторонний участник того же чата — нет
        out = await self.say("/now", STRANGER + 2, chat=output_chat, private=False)
        self.assertTrue(out and out[0]["text"].startswith("⛔"))


if __name__ == "__main__":
    unittest.main()
