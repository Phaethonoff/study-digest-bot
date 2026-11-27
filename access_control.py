"""
Контроль доступа к боту.

Кому бот отвечает:
  - владельцу (аккаунт userbot + OWNER_IDS из .env) — всё, включая личные заметки;
  - участникам учебных чатов (студчат, COMSE-2026) — всё, кроме личных заметок;
  - людям из ALLOWED_USER_IDS — как участникам чатов;
  - всем остальным — отказ.

Список участников берётся через пользовательский аккаунт (userbot) и кэшируется.
Модуль намеренно не импортирует telethon: клиент передаётся снаружи, поэтому логику
можно проверять тестами без сети и без установленных зависимостей.
"""

import asyncio
import logging
import time
from typing import Any, Callable, Dict, Iterable, List, Optional, Set, Union

logger = logging.getLogger("AccessControl")

ChatRef = Union[int, str]

# Как часто перечитывать список участников (чтобы вышедшие из чата теряли доступ)
MEMBERS_REFRESH_SECONDS = 6 * 3600
# Если человека нет в списке — перечитать список, но не чаще этого интервала
# (новый одногруппник получает доступ без перезапуска бота)
MISS_REFRESH_COOLDOWN_SECONDS = 10 * 60
# Как часто одному и тому же постороннему можно отвечать отказом (защита от флуда)
DENY_NOTICE_COOLDOWN_SECONDS = 3600


def parse_id_list(raw: Optional[str]) -> Set[int]:
    """Разбирает строку вида '123, 456;789' в множество числовых Telegram ID."""
    ids: Set[int] = set()
    if not raw:
        return ids
    for part in raw.replace(";", ",").split(","):
        part = part.strip()
        if not part:
            continue
        try:
            ids.add(int(part))
        except ValueError:
            logger.warning("Пропускаю некорректный ID в списке доступа: '%s'", part)
    return ids


class AccessControl:
    """Решает, можно ли отвечать пользователю, по членству в учебных чатах."""

    def __init__(
        self,
        data_client: Any,
        member_chats: Iterable[ChatRef],
        owner_ids: Iterable[int],
        extra_allowed_ids: Iterable[int] = (),
        clock: Callable[[], float] = time.monotonic,
    ):
        self._client = data_client
        self._member_chats: List[ChatRef] = list(member_chats)
        self._owner_ids: Set[int] = {int(i) for i in owner_ids}
        self._extra_allowed: Set[int] = {int(i) for i in extra_allowed_ids}
        self._clock = clock

        self._members_by_chat: Dict[str, Set[int]] = {}
        self._last_refresh: Optional[float] = None
        self._refresh_lock = asyncio.Lock()
        self._last_deny_notice: Dict[int, float] = {}

    # ------------------------------------------------------------------ участники
    @property
    def member_count(self) -> int:
        return len(self._all_members())

    def _all_members(self) -> Set[int]:
        merged: Set[int] = set()
        for ids in self._members_by_chat.values():
            merged |= ids
        return merged

    def _seconds_since_refresh(self) -> Optional[float]:
        if self._last_refresh is None:
            return None
        return self._clock() - self._last_refresh

    async def refresh_members(self) -> bool:
        """
        Перечитывает участников всех учебных чатов.
        Если чат прочитать не удалось, для него остаётся прежний список.
        Возвращает True, если удалось прочитать хотя бы один чат.
        """
        async with self._refresh_lock:
            any_ok = False
            for chat in self._member_chats:
                try:
                    ids: Set[int] = set()
                    async for participant in self._client.iter_participants(chat):
                        pid = getattr(participant, "id", None)
                        if pid is not None:
                            ids.add(int(pid))
                    self._members_by_chat[str(chat)] = ids
                    any_ok = True
                    logger.info("Доступ: чат %s — %d участников", chat, len(ids))
                except Exception as e:
                    logger.warning(
                        "Доступ: не удалось получить участников чата %s (%s). "
                        "Для этого чата остаётся прежний список; при необходимости "
                        "добавьте людей вручную в ALLOWED_USER_IDS.",
                        chat, e,
                    )
            self._last_refresh = self._clock()
            return any_ok

    # ------------------------------------------------------------------ проверки
    def is_owner(self, user_id: Optional[int]) -> bool:
        return user_id is not None and int(user_id) in self._owner_ids

    async def is_allowed(self, user_id: Optional[int]) -> bool:
        """True, если пользователю можно отвечать на команды."""
        if user_id is None:
            return False
        user_id = int(user_id)
        if user_id in self._owner_ids or user_id in self._extra_allowed:
            return True

        since = self._seconds_since_refresh()
        if since is None or since >= MEMBERS_REFRESH_SECONDS:
            await self.refresh_members()
            since = 0.0

        if user_id in self._all_members():
            return True

        # Не нашли: возможно, человек вступил в чат недавно — перечитываем, но редко
        if since >= MISS_REFRESH_COOLDOWN_SECONDS:
            await self.refresh_members()
            return user_id in self._all_members()
        return False

    def should_notify_denied(self, user_id: Optional[int]) -> bool:
        """
        Нужно ли ответить постороннему текстом отказа.
        Одному человеку — не чаще раза в DENY_NOTICE_COOLDOWN_SECONDS, остальное игнорируем молча.
        """
        if user_id is None:
            return False
        user_id = int(user_id)
        now = self._clock()
        last = self._last_deny_notice.get(user_id)
        if last is not None and now - last < DENY_NOTICE_COOLDOWN_SECONDS:
            return False
        if len(self._last_deny_notice) > 5000:
            self._last_deny_notice.clear()
        self._last_deny_notice[user_id] = now
        return True
