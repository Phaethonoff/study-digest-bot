"""
Модуль инкрементального состояния (хранение ID последнего прочитанного сообщения).
Позволяет обрабатывать строго новые сообщения с момента прошлого запуска.
"""

import json
import logging
import os
from datetime import datetime
from typing import Optional, Union

from timeutil import atomic_write_json

logger = logging.getLogger("StateManager")

STATE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "last_read.json")


class StateManager:
    """Управляет сохранением и чтением курсора сообщений."""

    @staticmethod
    def _load_data() -> dict:
        if not os.path.exists(STATE_FILE):
            return {}
        try:
            with open(STATE_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception as e:
            logger.warning("Не удалось прочитать %s: %s", STATE_FILE, e)
            return {}

    @classmethod
    def get_last_read_id(cls, chat_id: Union[int, str]) -> Optional[int]:
        """Возвращает последний обработанный message_id для указанного чата."""
        data = cls._load_data()
        key = str(chat_id)
        chat_state = data.get(key)
        if isinstance(chat_state, dict):
            return chat_state.get("last_message_id")
        elif isinstance(chat_state, int):
            return chat_state
        return None

    @classmethod
    def save_last_read_id(cls, chat_id: Union[int, str], last_message_id: int) -> None:
        """Сохраняет последний обработанный message_id для указанного чата."""
        data = cls._load_data()
        key = str(chat_id)
        data[key] = {
            "last_message_id": last_message_id,
            "updated_at": datetime.now().isoformat(),
        }
        try:
            atomic_write_json(STATE_FILE, data)
            logger.info("Сохранено состояние: чат %s -> последнее сообщение ID: %d", key, last_message_id)
        except Exception as e:
            logger.error("Ошибка записи %s: %s", STATE_FILE, e)

    @classmethod
    def reset(cls, chat_id: Optional[Union[int, str]] = None) -> None:
        """Сбрасывает сохраненное состояние."""
        if chat_id is None:
            if os.path.exists(STATE_FILE):
                os.remove(STATE_FILE)
            logger.info("Состояние полностью сброшено.")
        else:
            data = cls._load_data()
            key = str(chat_id)
            if key in data:
                del data[key]
                atomic_write_json(STATE_FILE, data)
                logger.info("Состояние для чата %s сброшено.", key)
