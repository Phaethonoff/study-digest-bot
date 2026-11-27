"""
Тесты контроля доступа. Запуск из папки проекта:
    python -m unittest discover -s tests -v
Сеть и Telegram не нужны: вместо клиента используется подделка.
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from access_control import (  # noqa: E402
    DENY_NOTICE_COOLDOWN_SECONDS,
    MEMBERS_REFRESH_SECONDS,
    MISS_REFRESH_COOLDOWN_SECONDS,
    AccessControl,
    parse_id_list,
)

OWNER = 1
STUDENT_CHAT = -1001000000001
COMSE = -5000000002


class FakeUser:
    def __init__(self, uid):
        self.id = uid


class FakeClient:
    """Имитирует userbot: отдаёт участников чатов и считает обращения."""

    def __init__(self, members_by_chat, failing_chats=()):
        self.members_by_chat = {k: set(v) for k, v in members_by_chat.items()}
        self.failing_chats = set(failing_chats)
        self.calls = 0

    def iter_participants(self, chat):
        self.calls += 1
        client = self

        async def gen():
            if chat in client.failing_chats:
                raise RuntimeError("ChatAdminRequiredError")
            for uid in sorted(client.members_by_chat.get(chat, ())):
                yield FakeUser(uid)

        return gen()


class FakeClock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


def make(members=None, failing=(), extra=(), chats=(STUDENT_CHAT, COMSE)):
    client = FakeClient(members or {STUDENT_CHAT: {10, 11}, COMSE: {11, 12}}, failing)
    clock = FakeClock()
    access = AccessControl(client, chats, owner_ids={OWNER}, extra_allowed_ids=extra, clock=clock)
    return access, client, clock


class ParseIdListTests(unittest.TestCase):
    def test_parses_separators_and_skips_garbage(self):
        self.assertEqual(parse_id_list("1, 2;3 ,abc,, -5"), {1, 2, 3, -5})

    def test_empty(self):
        self.assertEqual(parse_id_list(None), set())
        self.assertEqual(parse_id_list("  "), set())


class AccessTests(unittest.IsolatedAsyncioTestCase):
    async def test_owner_allowed_without_reading_chats(self):
        access, client, _ = make()
        self.assertTrue(await access.is_allowed(OWNER))
        self.assertTrue(access.is_owner(OWNER))
        self.assertEqual(client.calls, 0)

    async def test_members_of_either_chat_allowed(self):
        access, _, _ = make()
        for uid in (10, 11, 12):
            self.assertTrue(await access.is_allowed(uid), uid)
            self.assertFalse(access.is_owner(uid))

    async def test_stranger_denied(self):
        access, _, _ = make()
        self.assertFalse(await access.is_allowed(999))

    async def test_unknown_sender_denied(self):
        access, _, _ = make()
        self.assertFalse(await access.is_allowed(None))
        self.assertFalse(access.is_owner(None))

    async def test_manual_allow_list(self):
        access, client, _ = make(extra={777})
        self.assertTrue(await access.is_allowed(777))
        self.assertEqual(client.calls, 0)

    async def test_stranger_spam_does_not_reread_chats(self):
        access, client, _ = make()
        await access.refresh_members()
        calls_after_start = client.calls
        for _ in range(50):
            self.assertFalse(await access.is_allowed(999))
        self.assertEqual(client.calls, calls_after_start)

    async def test_new_member_gets_access_after_cooldown(self):
        access, client, clock = make()
        await access.refresh_members()
        client.members_by_chat[COMSE].add(50)
        self.assertFalse(await access.is_allowed(50))  # список ещё свежий
        clock.advance(MISS_REFRESH_COOLDOWN_SECONDS + 1)
        self.assertTrue(await access.is_allowed(50))

    async def test_removed_member_loses_access_after_refresh_period(self):
        access, client, clock = make()
        self.assertTrue(await access.is_allowed(10))
        client.members_by_chat[STUDENT_CHAT].discard(10)
        self.assertTrue(await access.is_allowed(10))  # кэш ещё действует
        clock.advance(MEMBERS_REFRESH_SECONDS + 1)
        self.assertFalse(await access.is_allowed(10))

    async def test_failing_chat_keeps_other_chat_working(self):
        access, _, _ = make(failing={STUDENT_CHAT})
        self.assertTrue(await access.refresh_members())
        self.assertTrue(await access.is_allowed(12))   # участник COMSE
        self.assertFalse(await access.is_allowed(10))  # был только в недоступном студчате

    async def test_failing_chat_keeps_previous_list(self):
        access, client, clock = make()
        await access.refresh_members()
        client.failing_chats.add(STUDENT_CHAT)
        clock.advance(MEMBERS_REFRESH_SECONDS + 1)
        self.assertTrue(await access.is_allowed(10))  # прежний список студчата сохранён

    async def test_all_chats_failing_means_owner_only(self):
        access, _, _ = make(failing={STUDENT_CHAT, COMSE})
        self.assertFalse(await access.refresh_members())
        self.assertEqual(access.member_count, 0)
        self.assertFalse(await access.is_allowed(10))
        self.assertTrue(await access.is_allowed(OWNER))

    async def test_deny_notice_is_rate_limited_per_user(self):
        access, _, clock = make()
        self.assertTrue(access.should_notify_denied(999))
        self.assertFalse(access.should_notify_denied(999))
        self.assertTrue(access.should_notify_denied(998))  # другой человек — свой счётчик
        clock.advance(DENY_NOTICE_COOLDOWN_SECONDS + 1)
        self.assertTrue(access.should_notify_denied(999))
        self.assertFalse(access.should_notify_denied(None))


if __name__ == "__main__":
    unittest.main()
