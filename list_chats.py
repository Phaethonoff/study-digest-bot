"""
Вспомогательный скрипт для быстрого поиска ID групп и каналов аккаунта.
"""

import asyncio
import os
import sys
from dotenv import load_dotenv
from telethon import TelegramClient


async def main() -> None:
    load_dotenv()
    api_id_raw = os.getenv("TELEGRAM_API_ID")
    api_hash = os.getenv("TELEGRAM_API_HASH")
    session_name = os.getenv("TELEGRAM_SESSION_NAME", "digest_user_session")

    if not api_id_raw or not api_hash:
        print("Ошибка: Сначала укажите TELEGRAM_API_ID и TELEGRAM_API_HASH в файле .env!")
        sys.exit(1)

    try:
        api_id = int(api_id_raw.strip())
    except ValueError:
        print(f"Ошибка: TELEGRAM_API_ID должен быть числом, получено '{api_id_raw}'")
        sys.exit(1)

    client = TelegramClient(session_name, api_id, api_hash.strip())

    async with client:
        print("=" * 60)
        print("Ваши группы и каналы (используйте ID для TARGET_CHAT_IDENTIFIER):")
        print("=" * 60)
        count = 0
        async for dialog in client.iter_dialogs(limit=100):
            if dialog.is_group or dialog.is_channel:
                count += 1
                username_info = f" (@{dialog.entity.username})" if getattr(dialog.entity, "username", None) else ""
                print(f"ID: {dialog.id:<18} | Название: {dialog.name}{username_info}")

        if count == 0:
            print("Группы не найдены.")
        print("=" * 60)


if __name__ == "__main__":
    asyncio.run(main())
