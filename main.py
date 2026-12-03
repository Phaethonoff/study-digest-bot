"""
Автономный Python-пайплайн для сбора сообщений из университетского Telegram-чата
и генерации структурированных дайджестов с помощью Google GenAI SDK (Версия 2.1).

Новые возможности:
  1. Вывод в отдельный Telegram-канал (OUTPUT_CHAT_IDENTIFIER).
  2. Красивые разделительные линии (━━━━━━━━ и ────────) и точное время формирования.
  3. Полная очистка от сырых ## и ** (идеальное форматирование без мусора).
  4. Кликабельные ссылки на источники ([источник](URL)).
  5. Мультимодальность (Gemini Vision): распознавание фото досок и расписаний.
  6. Инкрементальная память (StateManager): сбор только новых сообщений.
  7. Интерактивный слушатель (--listen): отправка команд прямо из Telegram.
"""

import argparse
import asyncio
import json
import logging
import os
import re
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone, timedelta
from typing import Any, Dict, List, Optional, Tuple, Union

from dotenv import load_dotenv
from google.genai import types
from telethon import Button, TelegramClient, events, utils as tg_utils
from telethon.errors import FloodWaitError
from telethon.tl.types import (
    Channel,
    Chat,
    Message,
    MessageService,
    User,
)

import deadlines as dl
import server_triggers
from access_control import AccessControl, parse_id_list
from ai_engine import (
    DEFAULT_MAX_INPUT_TOKENS,
    DEFAULT_TEXT_MODELS,
    DEFAULT_THINKING_LEVEL,
    DEFAULT_VOICE_MODELS,
    PHOTO_TOKEN_ESTIMATE,
    AllModelsFailed,
    GeminiEngine,
    QuotaTracker,
    ResponseCache,
    build_genai_caller,
    parse_model_list,
    trim_to_budget,
)
from date_parser import parse_date_period
from state_manager import StateManager
from calendar_helper import enrich_with_calendar_links
from schedule_data import (
    get_schedule_for_day,
    find_subject_and_postfix,
    get_next_lesson_info,
    get_now_text,
    lesson_start,
    subject_key_for,
    extract_group,
    get_all_commands_menu,
    get_guide_text,
    get_postfix_memo,
    guess_command,
    parse_schedule_query,
    schedule_prompt_text,
    WEEKDAY_SCHEDULE_MAP,
    SUBJECT_REGISTRY,
)
from schedule_sync import sync_schedule_data
from timeutil import atomic_write_json, bishkek_now, to_bishkek



# ==============================================================================
# 0. Настройка кодировки и логирования
# ==============================================================================
if sys.platform == "win32":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
    handlers=[
        logging.StreamHandler(sys.stdout)
    ]
)
logger = logging.getLogger("TGDegestPipeline")

# Автоопределение локального WARP/SOCKS5-прокси для обхода гео-блокировок Google GenAI на европейских VPS
def _configure_proxy_if_needed():
    if os.environ.get("HTTPS_PROXY") or os.environ.get("ALL_PROXY"):
        return
    import socket
    try:
        with socket.create_connection(("127.0.0.1", 40000), timeout=0.5):
            os.environ["HTTPS_PROXY"] = "socks5h://127.0.0.1:40000"
            os.environ["HTTP_PROXY"] = "socks5h://127.0.0.1:40000"
            os.environ["ALL_PROXY"] = "socks5h://127.0.0.1:40000"
            logger.info("🛡 Подключен локальный WARP-прокси (socks5h://127.0.0.1:40000) для Google GenAI")
    except Exception:
        pass

_configure_proxy_if_needed()

DIVIDER_HEAVY = "━━━━━━━━━━━━━━━━━━━━"
DIVIDER_LIGHT = "────────────────────"

# Классификация чатов: заметки / ДЗ / официальный COMSE / чат предмета / студчат.
# ID чатов задаются только в .env и заполняются в Config.load.
NOTES_CHAT_IDS: set = set()
HW_CHAT_IDS: set = set()
COMSE_CHAT_IDS: set = set()
# Чаты предметов: вариант ID → ключ предмета из SUBJECT_REGISTRY (matan, linal, cs, manas...)
SUBJECT_CHAT_MAP: Dict[str, str] = {}

KINDS_FOR_DEADLINES = ("hw", "notes", "comse", "subject")


def chat_id_variants(chat: Union[int, str]) -> List[str]:
    """Все формы записи ID чата: '-1001234', '1234', '1001234' (Telegram и Telethon пишут их по-разному)."""
    s = str(chat).strip()
    variants = [s]
    if s.startswith("-100"):
        variants += [s[4:], s[1:]]
    elif s.startswith("-"):
        variants.append(s[1:])
    return variants


def chat_kind(chat: Union[int, str]) -> str:
    """Возвращает тип чата: notes / hw / comse / subject / student."""
    s = str(chat)
    if s in NOTES_CHAT_IDS:
        return "notes"
    if s in HW_CHAT_IDS:
        return "hw"
    if s in COMSE_CHAT_IDS:
        return "comse"
    if s in SUBJECT_CHAT_MAP:
        return "subject"
    return "student"


def chat_subject(chat: Union[int, str]) -> Optional[str]:
    """Ключ предмета для чата предмета (например 'matan'), иначе None."""
    return SUBJECT_CHAT_MAP.get(str(chat))


def register_hw_chat(chat: Union[int, str]) -> None:
    HW_CHAT_IDS.update(chat_id_variants(chat))


def register_comse_chat(chat: Union[int, str]) -> None:
    COMSE_CHAT_IDS.update(chat_id_variants(chat))


def register_subject_chat(subject_key: str, chat: Union[int, str]) -> None:
    for v in chat_id_variants(chat):
        SUBJECT_CHAT_MAP[v] = subject_key


def parse_subject_chats(raw: str) -> List[Tuple[str, str]]:
    """'matan:-100123, linal:-100456' → [('matan', '-100123'), ('linal', '-100456')]; ошибки пропускаются."""
    result = []
    for part in (raw or "").split(","):
        if ":" not in part:
            continue
        key, chat = part.split(":", 1)
        key, chat = key.strip().lower(), chat.strip()
        if key and chat:
            result.append((key, chat))
    return result


# ==============================================================================
# 0.1. Голосовые заметки: расшифровка через Gemini (аудио передаётся напрямую)
# ==============================================================================
VOICE_CACHE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "voice_cache.json")
VOICE_KINDS = {"notes", "hw", "comse"}   # где расшифровываем голосовые (в студчате — нет, слишком много)
VOICE_MAX_SECONDS = 600                  # длиннее 10 минут не расшифровываем
VOICE_MAX_BYTES = 20 * 1024 * 1024       # файл скачивается в память целиком: больше 20 МБ не берём
VOICE_PER_CHAT_LIMIT = 15                # максимум новых расшифровок на чат за один сбор
VOICE_PREFIX = "🎙 Расшифровка"          # префикс ответа бота (такие ответы не дублируются в сводках)
_voice_cache: Optional[Dict[str, str]] = None

# Единый движок Gemini (модели, квота, кэш); создаётся в init_engine() после загрузки .env
_ENGINE: Optional[GeminiEngine] = None


def get_engine() -> GeminiEngine:
    if _ENGINE is None:
        raise RuntimeError("Движок Gemini не инициализирован: вызовите init_engine(config)")
    return _ENGINE


def init_engine(config: "Config") -> GeminiEngine:
    global _ENGINE
    _ENGINE = GeminiEngine(
        call_model=build_genai_caller(config.gemini_api_key, config.thinking_level),
        text_models=config.text_models,
        voice_models=config.voice_models,
        quota=QuotaTracker(),
        cache=ResponseCache(),
        max_input_tokens=config.max_input_tokens,
    )
    logger.info(
        "🧠 Gemini: текст %s | голос %s | размышления: %s | бюджет входа: %d токенов",
        " → ".join(config.text_models), " → ".join(config.voice_models),
        config.thinking_level or "по умолчанию", config.max_input_tokens,
    )
    return _ENGINE


def _get_voice_cache() -> Dict[str, str]:
    global _voice_cache
    if _voice_cache is None:
        try:
            with open(VOICE_CACHE_FILE, "r", encoding="utf-8") as f:
                _voice_cache = json.load(f)
        except Exception:
            _voice_cache = {}
    return _voice_cache


def _save_voice_cache() -> None:
    try:
        atomic_write_json(VOICE_CACHE_FILE, _get_voice_cache())
    except Exception as e:
        logger.warning("Не удалось сохранить voice_cache.json: %s", e)


def voice_media_info(msg: Any) -> Optional[Tuple[str, int]]:
    """Возвращает (mime_type, длительность сек) для голосового / кружка / аудио, иначе None."""
    if not (getattr(msg, "voice", None) or getattr(msg, "video_note", None) or getattr(msg, "audio", None)):
        return None
    f = getattr(msg, "file", None)
    mime = (getattr(f, "mime_type", None) or "audio/ogg") if f else "audio/ogg"
    duration = int(getattr(f, "duration", 0) or 0) if f else 0
    return mime, duration


def _voice_cache_key(msg: Any) -> str:
    return f"{tg_utils.get_peer_id(msg.peer_id)}:{msg.id}"


async def transcribe_voice(client: TelegramClient, msg: Any) -> Optional[str]:
    """Расшифровывает голосовое сообщение через Gemini. Результат кэшируется в voice_cache.json."""
    info = voice_media_info(msg)
    if not info:
        return None
    mime, duration = info
    key = _voice_cache_key(msg)
    cache = _get_voice_cache()
    if key in cache:
        return cache[key]
    if _ENGINE is None:
        return None
    if duration > VOICE_MAX_SECONDS:
        logger.info("Голосовое %s слишком длинное (%d сек), пропускаю", key, duration)
        return None
    doc = msg.voice or msg.video_note or msg.audio
    size = int(getattr(doc, "size", 0) or 0)
    if size > VOICE_MAX_BYTES or (duration <= 0 and not size):
        logger.info("Аудио %s пропускаю: %.1f МБ, %d сек", key, size / 1048576, duration)
        return None

    try:
        data = await client.download_media(doc, file=bytes)
    except Exception as e:
        logger.warning("Не удалось скачать голосовое %s: %s", key, e)
        return None
    if not data:
        return None

    prompt = (
        "Дословно расшифруй это голосовое сообщение студента (язык может быть русским, английским или кыргызским). "
        "Верни только текст расшифровки, без комментариев и пояснений. Сохраняй даты, номера, названия предметов. "
        "Если речи нет — верни пустую строку."
    )
    try:
        text = await get_engine().generate(
            [prompt, types.Part.from_bytes(data=data, mime_type=mime)],
            purpose="voice",
        )
    except AllModelsFailed as e:
        logger.warning("Расшифровка голосового %s не удалась: %s", key, e)
        return None
    text = (text or "").strip()
    cache[key] = text
    _save_voice_cache()
    logger.info("🎙 Голосовое %s расшифровано (%d сек, %d симв.)", key, duration, len(text))
    return text


# ==============================================================================
# 1. Конфигурация и валидация окружения
# ==============================================================================
@dataclass
class Config:
    telegram_api_id: int
    telegram_api_hash: str
    telegram_session_name: str
    gemini_api_key: str
    target_chats: List[Union[int, str]]
    output_chat_identifier: Union[int, str]
    target_limit: int
    max_vision_photos: int = 10
    telegram_bot_token: Optional[str] = None
    notes_chat: Optional[Union[int, str]] = None
    hw_chat: Optional[Union[int, str]] = None
    # Доступ: дополнительные владельцы (кроме аккаунта userbot) и люди, допущенные вручную
    owner_ids: set = field(default_factory=set)
    allowed_user_ids: set = field(default_factory=set)
    # Gemini: цепочки моделей, уровень размышлений, бюджет входных токенов
    text_models: List[str] = field(default_factory=lambda: list(DEFAULT_TEXT_MODELS))
    voice_models: List[str] = field(default_factory=lambda: list(DEFAULT_VOICE_MODELS))
    thinking_level: str = DEFAULT_THINKING_LEVEL
    max_input_tokens: int = DEFAULT_MAX_INPUT_TOKENS
    # Сколько запросов к ИИ в сутки может сделать один пользователь (владелец — без лимита; 0 — без лимита)
    user_daily_ai_limit: int = 10

    @property
    def target_chat_identifier(self) -> Union[int, str]:
        return self.target_chats[0] if self.target_chats else "me"

    @classmethod
    def load(cls) -> "Config":
        """Загружает и валидирует конфигурацию из файла .env"""
        load_dotenv()

        api_id_raw = os.getenv("TELEGRAM_API_ID")
        api_hash = os.getenv("TELEGRAM_API_HASH")
        gemini_key = os.getenv("GEMINI_API_KEY")
        chat_raw = os.getenv("TARGET_CHAT_IDENTIFIER", "")
        output_raw = os.getenv("OUTPUT_CHAT_IDENTIFIER", "me")
        limit_raw = os.getenv("TARGET_LIMIT", "3000")
        session_name = os.getenv("TELEGRAM_SESSION_NAME", "digest_user_session")
        bot_token_raw = os.getenv("TELEGRAM_BOT_TOKEN")
        bot_token = bot_token_raw.strip() if bot_token_raw and bot_token_raw.strip() else None

        missing = []
        if not api_id_raw:
            missing.append("TELEGRAM_API_ID")
        if not api_hash:
            missing.append("TELEGRAM_API_HASH")
        if not gemini_key:
            missing.append("GEMINI_API_KEY")

        if missing:
            raise ValueError(
                f"Отсутствуют обязательные переменные окружения в .env: {', '.join(missing)}. "
                "Пожалуйста, заполните их по образцу в .env.example"
            )

        try:
            api_id = int(api_id_raw.strip())
        except ValueError:
            raise ValueError(f"TELEGRAM_API_ID должен быть целым числом, получено: '{api_id_raw}'")

        try:
            limit = int(limit_raw.strip())
        except ValueError:
            logger.warning("Некорректный TARGET_LIMIT ('%s'). Используется значение по умолчанию: 3000", limit_raw)
            limit = 3000

        # Парсим список чатов (студчат + COMSE-2026)
        target_chats: List[Union[int, str]] = []
        if chat_raw:
            for part in chat_raw.split(","):
                part = part.strip()
                if part:
                    target_chats.append(cls._parse_chat_identifier(part))

        # Официальный чат курса (COMSE_CHAT_IDENTIFIER): читается вместе с основным
        comse_raw = (os.getenv("COMSE_CHAT_IDENTIFIER") or "").strip()
        if comse_raw:
            comse_chat = cls._parse_chat_identifier(comse_raw)
            register_comse_chat(comse_chat)
            if str(comse_chat) not in [str(c) for c in target_chats]:
                target_chats.append(comse_chat)

        # Отдельный чат/группа для личных заметок и материалов
        notes_chat: Optional[Union[int, str]] = None
        notes_raw = (os.getenv("NOTES_CHAT_IDENTIFIER") or "").strip()
        if notes_raw:
            notes_chat = cls._parse_chat_identifier(notes_raw)
            NOTES_CHAT_IDS.add(str(notes_chat))
            s_n = str(notes_chat)
            if s_n.startswith("-100"):
                NOTES_CHAT_IDS.add(s_n[4:])
            elif s_n.startswith("-"):
                NOTES_CHAT_IDS.add(s_n[1:])
            if str(notes_chat) not in [str(c) for c in target_chats]:
                target_chats.append(notes_chat)

        # Выделенный канал с домашними заданиями (Ho📖eWork)
        hw_chat: Optional[Union[int, str]] = None
        hw_raw = (os.getenv("HW_CHAT_IDENTIFIER") or "").strip()
        if hw_raw:
            hw_chat = cls._parse_chat_identifier(hw_raw)
            HW_CHAT_IDS.add(str(hw_chat))
            s_h = str(hw_chat)
            if s_h.startswith("-100"):
                HW_CHAT_IDS.add(s_h[4:])
            elif s_h.startswith("-"):
                HW_CHAT_IDS.add(s_h[1:])
            if str(hw_chat) not in [str(c) for c in target_chats]:
                target_chats.append(hw_chat)

        def _add_chat(chat: Union[int, str]) -> None:
            if str(chat) not in [str(c) for c in target_chats]:
                target_chats.append(chat)

        # Дополнительные чаты ДЗ (EXTRA_HW_CHATS, через запятую; "none" — отключить)
        extra_hw_raw = os.getenv("EXTRA_HW_CHATS", "")
        if extra_hw_raw.strip().lower() != "none":
            for part in extra_hw_raw.split(","):
                if part.strip():
                    chat = cls._parse_chat_identifier(part.strip())
                    register_hw_chat(chat)
                    _add_chat(chat)

        # Чаты предметов (SUBJECT_CHATS="matan:-100...,linal:-100..."; "none" — отключить)
        subject_raw = os.getenv("SUBJECT_CHATS", "")
        if subject_raw.strip().lower() != "none":
            for key, chat_raw in parse_subject_chats(subject_raw):
                chat = cls._parse_chat_identifier(chat_raw)
                register_subject_chat(key, chat)
                _add_chat(chat)

        # Модели: GEMINI_TEXT_MODELS / GEMINI_VOICE_MODELS (через запятую).
        # Старая переменная GEMINI_MODEL, если задана, ставится первой в цепочку текста.
        text_models = parse_model_list(os.getenv("GEMINI_TEXT_MODELS"), DEFAULT_TEXT_MODELS)
        legacy_model = (os.getenv("GEMINI_MODEL") or "").strip()
        if legacy_model and legacy_model not in text_models:
            text_models.insert(0, legacy_model)
        voice_models = parse_model_list(os.getenv("GEMINI_VOICE_MODELS"), DEFAULT_VOICE_MODELS)
        thinking_level = (os.getenv("GEMINI_THINKING_LEVEL") or DEFAULT_THINKING_LEVEL).strip().lower()
        if thinking_level in ("", "default", "off", "none"):
            thinking_level = ""

        def _int_env(name: str, default: int) -> int:
            try:
                return int((os.getenv(name) or str(default)).strip())
            except ValueError:
                logger.warning("Некорректное значение %s, использую %d", name, default)
                return default

        output_clean = output_raw.strip()
        if output_clean.lower() == "me" or not output_clean:
            output_identifier = "me"
        else:
            output_identifier = cls._parse_chat_identifier(output_clean)

        return cls(
            telegram_api_id=api_id,
            telegram_api_hash=api_hash.strip(),
            telegram_session_name=session_name.strip(),
            gemini_api_key=gemini_key.strip(),
            target_chats=target_chats,
            output_chat_identifier=output_identifier,
            target_limit=limit,
            telegram_bot_token=bot_token,
            text_models=text_models,
            voice_models=voice_models,
            thinking_level=thinking_level,
            max_input_tokens=_int_env("GEMINI_MAX_INPUT_TOKENS", DEFAULT_MAX_INPUT_TOKENS),
            user_daily_ai_limit=_int_env("USER_DAILY_AI_LIMIT", 10),
            notes_chat=notes_chat,
            hw_chat=hw_chat,
            owner_ids=parse_id_list(os.getenv("OWNER_IDS")),
            allowed_user_ids=parse_id_list(os.getenv("ALLOWED_USER_IDS")),
        )


    @staticmethod
    def _parse_chat_identifier(raw: str) -> Union[int, str]:
        """Парсит юзернейм, ссылку t.me или числовой chat_id."""
        if raw.startswith("https://t.me/") or raw.startswith("http://t.me/"):
            raw = raw.split("t.me/")[-1].strip("/")
            if not raw.startswith("+"):
                raw = "@" + raw
        elif raw.startswith("t.me/"):
            raw = raw.split("t.me/")[-1].strip("/")
            if not raw.startswith("+"):
                raw = "@" + raw

        if raw.startswith("-") and raw[1:].isdigit():
            return int(raw)
        if raw.isdigit():
            return int(raw)

        return raw


# ==============================================================================
# 2. Очистка и санитайзинг Markdown для Telegram
# ==============================================================================
def sanitize_telegram_markdown(text: str) -> str:
    """
    Полная очистка и подготовка Markdown для Telegram:
    - Убирает сырые Markdown-заголовки ##, ###, превращая их в жирный текст с разделителями.
    - Убирает пробелы между ** и словами (** текст ** -> **текст**).
    - Убирает тройные звездочки ***.
    - Заменяет сырые markdown-разделители (---) на аккуратные Unicode-линии ───.
    - Защищает от непарных звездочек, ломающих разметку в клиенте.
    """
    # 1. Убираем решетки заголовков (#, ##, ###) в начале строк
    def replace_heading(m):
        title = m.group(1).strip()
        return f"\n{DIVIDER_LIGHT}\n**{title}**\n"

    text = re.sub(r"^[ \t]*#{1,6}\s*(.+)$", replace_heading, text, flags=re.MULTILINE)

    # 2. Исправляем пробелы внутри жирного шрифта: ** текст ** -> **текст**
    text = re.sub(r"\*\*\s+([^\*\n]+?)\s+\*\*", r"**\1**", text)
    text = re.sub(r"\*\*\s+([^\*\n]+?)\*\*", r"**\1**", text)
    text = re.sub(r"\*\*([^\*\n]+?)\s+\*\*", r"**\1**", text)

    # 3. Убираем тройные звездочки ***текст*** -> **текст**
    text = re.sub(r"\*{3,}([^\*\n]+?)\*{3,}", r"**\1**", text)

    # 4. Заменяем длинные линии и разделители на аккуратную мобильную черту
    text = re.sub(r"[━]{12,}", DIVIDER_HEAVY, text)
    text = re.sub(r"[─]{12,}", DIVIDER_LIGHT, text)
    text = re.sub(r"^[ \t]*[-*_]{3,}[ \t]*$", DIVIDER_LIGHT, text, flags=re.MULTILINE)

    # 5. Убираем дублирующиеся подряд разделители
    divider_pattern = re.escape(DIVIDER_LIGHT)
    text = re.sub(rf"(?:{divider_pattern}\s*){{2,}}", f"{DIVIDER_LIGHT}\n", text)

    # 6. Защита от непарных звездочек (нечетное количество ** в строке ломает парсер Telegram)
    cleaned_lines = []
    for line in text.split("\n"):
        count = line.count("**")
        if count % 2 != 0:
            # Находим последнюю одиночную ** и удаляем
            last_idx = line.rfind("**")
            if last_idx != -1:
                line = line[:last_idx] + line[last_idx + 2:]
        cleaned_lines.append(line)
    text = "\n".join(cleaned_lines).strip()

    # 7. Убираем любые разделительные линии в самом начале и в самом конце текста
    div_strip_start = rf"(?:^[ \t]*(?:{re.escape(DIVIDER_HEAVY)}|{re.escape(DIVIDER_LIGHT)}|[-*_━─]{{3,}})[ \t]*(?:\n|$))+"
    div_strip_end = rf"(?:(?:\n|^)[ \t]*(?:{re.escape(DIVIDER_HEAVY)}|{re.escape(DIVIDER_LIGHT)}|[-*_━─]{{3,}})[ \t]*$)+"
    text = re.sub(div_strip_start, "", text)
    text = re.sub(div_strip_end, "", text)

    # 8. Двойной отступ между категориями: 2 пустые строки до разделителя, 1 после
    text = re.sub(rf"\n*[ \t]*{divider_pattern}[ \t]*\n*", f"\n\n\n{DIVIDER_LIGHT}\n\n", text)

    return text.strip()


def build_message_link(chat_entity: Any, chat_identifier: Union[int, str], msg_id: int) -> str:
    """Генерирует прямую кликабельную ссылку на сообщение в Telegram."""
    username = getattr(chat_entity, "username", None)
    if username:
        return f"https://t.me/{username}/{msg_id}"

    raw_id = str(chat_identifier)
    if raw_id.startswith("-100"):
        clean_id = raw_id[4:]
    elif raw_id.startswith("-"):
        clean_id = raw_id[1:]
    else:
        clean_id = raw_id

    return f"https://t.me/c/{clean_id}/{msg_id}"


class MessagePreprocessor:
    """Фильтрует междометия, служебные сообщения и форматирует строки для LLM."""

    _ALNUM_PATTERN = re.compile(r"\w", re.UNICODE)

    @classmethod
    def is_noise(cls, msg: Message) -> bool:
        """
        Проверяет, является ли сообщение шумом.
        ВАЖНО: Если к сообщению прикреплено фото или документ (доска, слайды, лаба), оно НЕ считается шумом!
        """
        if isinstance(msg, MessageService) or getattr(msg, "action", None) is not None:
            return True

        has_photo = bool(msg.photo and not getattr(msg, "sticker", None))
        has_doc = bool(getattr(msg, "document", None) and not getattr(msg, "sticker", None))
        text = getattr(msg, "text", None)

        if not text and not has_photo and not has_doc:
            return True

        if has_photo or has_doc:
            return False

        cleaned_text = text.strip()
        # Короткие «да»/«нет» оставляем: в переписке это подтверждение задания («Тесты OCS?» — «Да»)
        if len(cleaned_text) <= 2 and cleaned_text.lower().strip("!.?") not in ("да", "не", "no"):
            return True

        if not cls._ALNUM_PATTERN.search(cleaned_text):
            return True

        return False

    @classmethod
    def format_message_line(
        cls, msg: Message, sender_name: str, msg_link: str, reply_text: Optional[str] = None
    ) -> str:
        """
        Форматирует сообщение строго с фиксацией ID и кликабельной ссылки.
        reply_text — текст сообщения, на которое отвечают: без него короткие ответы
        вроде «Их тоже да» непонятны модели.
        """
        local_date = to_bishkek(msg.date) if msg.date else bishkek_now()
        time_str = local_date.strftime("%d.%m %H:%M")

        context_tags = []
        if getattr(msg, "is_reply", False):
            reply_id = None
            if msg.reply_to and hasattr(msg.reply_to, "reply_to_msg_id"):
                reply_id = msg.reply_to.reply_to_msg_id
            if reply_id and reply_text:
                excerpt = " ".join(reply_text.split())
                excerpt = excerpt[:100] + ("…" if len(excerpt) > 100 else "")
                context_tags.append(f"[Ответ на #{reply_id}: «{excerpt}»]")
            elif reply_id:
                context_tags.append(f"[Ответ на #{reply_id}]")
            else:
                context_tags.append("[В ответ]")

        if getattr(msg, "fwd_from", None):
            fwd = msg.fwd_from
            fwd_name = getattr(fwd, "from_name", None)
            if not fwd_name and getattr(fwd, "from_id", None):
                fwd_name = "канала/сообщения"
            context_tags.append(f"[Переслано: {fwd_name or 'источник'}]")

        has_photo = bool(msg.photo and not getattr(msg, "sticker", None))
        if has_photo:
            context_tags.append("[Прикреплено фото]")

        doc = getattr(msg, "document", None)
        if doc and not getattr(msg, "sticker", None):
            filename = None
            if hasattr(doc, "attributes"):
                for attr in doc.attributes:
                    if hasattr(attr, "file_name"):
                        filename = attr.file_name
                        break
            if filename:
                context_tags.append(f"[Файл: {filename}]")
            else:
                context_tags.append("[Прикреплен документ]")

        text_body = (msg.text or "").strip().replace("\r\n", "\n").replace("\n", " ")
        if not text_body and (has_photo or doc):
            text_body = "(Медиа/документ без текста)"

        if context_tags:
            content = f"{' '.join(context_tags)} {text_body}".strip()
        else:
            content = text_body

        return f"[{time_str}] [{sender_name}] [ID:{msg.id} | Ссылка: {msg_link}]: {content}"


# ==============================================================================
# 3. Сборщик сообщений и медиафайлов (Telethon MTProto)
# ==============================================================================
def source_labels(chat: Union[int, str], chat_title: str) -> Tuple[str, str]:
    """Метка источника для строки сообщения и подпись для фото: (тег, источник)."""
    kind = chat_kind(chat)
    if kind == "notes":
        return "📝 [Мои заметки]", "Заметки"
    if kind == "hw":
        return f"📚 [Канал ДЗ: {chat_title}]", "ДЗ"
    if kind == "subject":
        return f"🎓 [Чат предмета: {chat_title}]", f"Чат предмета {chat_title}"
    is_official = kind == "comse" or "comse" in chat_title.lower()
    return ("🏛 [Официально: COMSE-26]", "COMSE-26") if is_official else ("👥 [Студчат]", "Студчат")


class TelegramCollector:
    """Асинхронно собирает сообщения и прикрепленные изображения через MTProto."""

    def __init__(self, client: TelegramClient, target_chats: Union[Union[int, str], List[Union[int, str]]]):
        self.client = client
        if isinstance(target_chats, list):
            self.target_chats = target_chats
        else:
            self.target_chats = [target_chats]
        self._sender_cache: Dict[int, str] = {}

    async def get_sender_display_name(self, msg: Message) -> str:
        """Извлекает и кэширует имя автора сообщения."""
        sender_id = msg.sender_id
        if not sender_id:
            return "Аноним"

        if sender_id in self._sender_cache:
            return self._sender_cache[sender_id]

        name = "Участник"
        try:
            sender = getattr(msg, "sender", None)
            if sender is None:
                sender = await self.client.get_entity(sender_id)

            if isinstance(sender, User):
                full_name = f"{sender.first_name or ''} {sender.last_name or ''}".strip()
                name = full_name or sender.username or f"User_{sender_id}"
            elif isinstance(sender, (Channel, Chat)):
                name = sender.title or f"Chat_{sender_id}"
            elif hasattr(sender, "username") and sender.username:
                name = sender.username
        except Exception:
            name = f"ID_{sender_id}"

        self._sender_cache[sender_id] = name
        return name

    async def recent_context(self, chat: Union[int, str], up_to_id: int, limit: int = 15) -> List[str]:
        """
        Последние уже обработанные сообщения чата (ID ≤ up_to_id) в том же формате, что и сбор.
        Нужны как контекст: новое «Их тоже да» отвечает на вопрос, заданный до прошлого сбора.
        """
        try:
            entity = await self.client.get_entity(chat)
            batch = await self.client.get_messages(entity, limit=limit, max_id=up_to_id + 1)
        except Exception as e:
            logger.warning("Не удалось получить контекст чата %s: %s", chat, e)
            return []
        msgs = [m for m in reversed(list(batch or [])) if getattr(m, "date", None)]
        texts_by_id = {m.id: (m.text or "") for m in msgs}
        source_tag, _ = source_labels(chat, getattr(entity, "title", str(chat)))
        lines = []
        for m in msgs:
            if MessagePreprocessor.is_noise(m) or (m.text or "").startswith(VOICE_PREFIX):
                continue
            sender_name = await self.get_sender_display_name(m)
            reply_id = getattr(getattr(m, "reply_to", None), "reply_to_msg_id", None)
            line = MessagePreprocessor.format_message_line(
                m, sender_name, build_message_link(entity, chat, m.id),
                reply_text=texts_by_id.get(reply_id) if reply_id else None,
            )
            lines.append(f"{source_tag} {line}")
        return lines

    async def collect_messages(
        self,
        limit: int = 3000,
        start_dt: Optional[datetime] = None,
        end_dt: Optional[datetime] = None,
        min_ids: Optional[Dict[Union[int, str], int]] = None,
        max_photos: int = 10,
    ) -> Tuple[List[str], List[Dict[str, Any]], Dict[Union[int, str], int]]:
        """
        Выгружает сообщения из всех целевых чатов (COMSE-26 и студчат).
        Возвращает: (formatted_messages, downloaded_photos, max_msg_ids_dict)
        """
        combined_formatted: List[Tuple[datetime, str]] = []
        combined_photos: List[Dict[str, Any]] = []
        max_msg_ids: Dict[Union[int, str], int] = {}

        limit_per_chat = max(100, limit // max(1, len(self.target_chats)))
        photos_per_chat = max(2, max_photos // max(1, len(self.target_chats)))

        for chat in self.target_chats:
            logger.info("Поиск целевого чата: %s...", chat)
            try:
                entity = await self.client.get_entity(chat)
            except Exception as e:
                logger.error("Не удалось найти чат '%s': %s", chat, e)
                continue

            chat_title = getattr(entity, "title", str(chat))
            kind = chat_kind(chat)
            source_tag, photo_source = source_labels(chat, chat_title)

            chat_min_id = (min_ids.get(chat) or min_ids.get(str(chat))) if min_ids else None
            if chat_min_id:
                logger.info("[%s] Инкрементальный режим: выгрузка сообщений новее ID %d...", chat_title, chat_min_id)
            elif start_dt and end_dt:
                logger.info(
                    "[%s] Выгрузка за период: %s — %s...",
                    chat_title,
                    start_dt.strftime("%Y-%m-%d %H:%M"),
                    end_dt.strftime("%Y-%m-%d %H:%M"),
                )
            else:
                logger.info("[%s] Выгрузка последних %d сообщений...", chat_title, limit_per_chat)

            raw_messages: List[Message] = []
            offset_id = 0
            iter_kwargs: Dict[str, Any] = {}
            if chat_min_id:
                iter_kwargs["min_id"] = chat_min_id
            elif end_dt:
                iter_kwargs["offset_date"] = end_dt.astimezone(timezone.utc)

            while len(raw_messages) < limit_per_chat:
                remaining = limit_per_chat - len(raw_messages)
                try:
                    batch_count = 0
                    async for msg in self.client.iter_messages(
                        entity,
                        limit=remaining,
                        offset_id=offset_id,
                        **iter_kwargs
                    ):
                        if not msg.date:
                            continue

                        if start_dt and msg.date < start_dt:
                            batch_count = 0
                            break

                        if end_dt and msg.date > end_dt:
                            continue

                        raw_messages.append(msg)
                        offset_id = msg.id
                        batch_count += 1

                    if batch_count == 0:
                        break

                except FloodWaitError as e:
                    logger.warning("Telegram FloodWaitError: ожидание %d сек...", e.seconds)
                    await asyncio.sleep(e.seconds + 1)
                except Exception as e:
                    logger.error("[%s] Ошибка при сборе сообщений: %s", chat_title, e)
                    break

            if raw_messages:
                max_msg_ids[chat] = max(m.id for m in raw_messages)
                raw_messages.reverse()

            chat_photos_count = 0
            voice_budget = VOICE_PER_CHAT_LIMIT
            texts_by_id = {m.id: (m.text or "") for m in raw_messages}
            for msg in raw_messages:
                if MessagePreprocessor.is_noise(msg):
                    continue
                # Ответы бота с расшифровкой не дублируем — текст подставляется к самому голосовому
                if (msg.text or "").startswith(VOICE_PREFIX):
                    continue

                msg_link = build_message_link(entity, chat, msg.id)
                sender_name = await self.get_sender_display_name(msg)
                reply_id = getattr(getattr(msg, "reply_to", None), "reply_to_msg_id", None)
                line = MessagePreprocessor.format_message_line(
                    msg, sender_name, msg_link, reply_text=texts_by_id.get(reply_id) if reply_id else None
                )
                if kind in VOICE_KINDS and voice_media_info(msg):
                    cached = _get_voice_cache().get(_voice_cache_key(msg))
                    voice_text = cached
                    if cached is None and voice_budget > 0:
                        voice_budget -= 1
                        voice_text = await transcribe_voice(self.client, msg)
                    if voice_text:
                        line += f" 🎙 [Голосовое — расшифровка]: {voice_text}"
                combined_formatted.append((msg.date, f"{source_tag} {line}"))

                if msg.photo and not getattr(msg, "sticker", None):
                    if len(combined_photos) < max_photos and chat_photos_count < photos_per_chat:
                        try:
                            photo_bytes = await self.client.download_media(msg.photo, file=bytes)
                            if photo_bytes:
                                mime = getattr(msg.file, "mime_type", "image/jpeg") or "image/jpeg"
                                combined_photos.append({
                                    "msg_id": msg.id,
                                    "link": msg_link,
                                    "bytes": photo_bytes,
                                    "mime_type": mime,
                                    "source": photo_source,
                                })
                                chat_photos_count += 1
                        except Exception as err:
                            logger.warning("Не удалось скачать фото для сообщения ID:%d: %s", msg.id, err)

        # Сортируем все сообщения по времени (хронологически)
        combined_formatted.sort(key=lambda x: x[0])
        final_messages = [item[1] for item in combined_formatted]

        logger.info(
            "Мультичат сводка: собрано %d сообщений и %d фото из %d чатов.",
            len(final_messages),
            len(combined_photos),
            len(self.target_chats),
        )
        return final_messages, combined_photos, max_msg_ids


# ==============================================================================
# 4. Мультимодальный генератор дайджестов (Google GenAI SDK)
# ==============================================================================
class GeminiSummarizer:
    """Генерирует структурированный дайджест с кликабельными ссылками на источники и Vision."""

    HOMEWORK_SYSTEM_PROMPT = """Ты — высокоточный академический ассистент студентов Международного университета «Ала-Тоо» (AIU, г. Бишкек, Кыргызстан) направления COMSE (группа COMSE-26B).
Твоя задача — проанализировать сообщения и прикрепленные фото досок и извлечь СТРОГО домашние задания, лабораторные работы (labs), квизы, мидтермы, проекты и дедлайны по всем предметам (Java / OOP, Calculus, Linear Algebra, Introduction to Eng & CS, Manas Studies, Russian, English и др.).

СТРОЖАЙШИЕ ПРАВИЛА:
1. КАТЕГОРИЧЕСКИ ЗАПРЕЩЕНО писать один большой связный текст, введения, обобщения или водянистые абзацы!
2. Выводи четкий список пунктов (bullet points). Под КАЖДЫМ заданием ОБЯЗАТЕЛЬНО добавляй тег предпросмотра для Google Календаря:
   • **Предмет**: суть задания / номер лабы — точный срок сдачи ([источник](URL))
     [CALENDAR_EVENT: [COMSE] Предмет: Название | ГГГГММДДTHHMMSS | Суть задания и ссылка: URL | Аудитория или AIU]
3. Для КАЖДОГО пункта в конце строки ОБЯЗАТЕЛЬНО ставь кликабельную ссылку:
   `([источник](URL))`
   URL бери из поля "Ссылка: https://..." соответствующего сообщения или фото!
4. В теге [CALENDAR_EVENT: ...] дату пиши в формате ГГГГММДДTHHMMSS (например, 20261010T235900) в часовом поясе Бишкека (UTC+6). Если точное время не оговорено, ставь T235900.
5. Учитывай расписание COMSE-26B — оно приведено в начале запроса.
6. Если срок сдачи «к следующей паре», вычисляй дату ближайшей следующей пары по расписанию!
7. ОБЯЗАТЕЛЬНО разделяй каждый пункт ПУСТОЙ СТРОКОЙ (\n\n), чтобы текст не слипался на экранах смартфонов!
8. Если домашних заданий или дедлайнов в сообщениях нет, напиши строго одну строку:
   • Домашних заданий и дедлайнов не найдено.
"""

    GENERAL_SYSTEM_PROMPT = """Ты — высокоточный академический ассистент студентов Международного университета «Ала-Тоо» (AIU, г. Бишкек, Кыргызстан) направления COMSE (группа COMSE-26B).
Твоя задача — составить четкий, лаконичный дайджест сообщений и фото досок СТРОГО в виде пунктов (bullet points).

СТРОЖАЙШИЕ ПРАВИЛА ОФОРМЛЕНИЯ:
1. КАТЕГОРИЧЕСКИ ЗАПРЕЩЕНО писать один большой обобщающий текст, вводные слова, резюме периода или длинные абзацы! Сразу переходи к пунктам.
2. Не используй решетки (#, ##, ###) для заголовков! Telegram их не поддерживает.
3. Между разделами ставь короткую черту:
   ────────────────────
4. Для жирного шрифта используй строго `**Текст**` без пробелов у звездочек.
5. ОБЯЗАТЕЛЬНО разделяй каждый пункт ПУСТОЙ СТРОКОЙ (\n\n), чтобы текст не слипался!
6. Выводи только разделы, где действительно есть информация (если в разделе нет данных — пропусти его целиком!):

📌 **ВАЖНЫЕ ОБЪЯВЛЕНИЯ**
• Суть объявления или новости ([источник](URL))

────────────────────
⏰ **ДЕДЛАЙНЫ И ДОМАШНИЕ ЗАДАНИЯ**
• **Предмет**: суть задания/лабы — срок сдачи ([источник](URL))
  [CALENDAR_EVENT: [COMSE] Предмет: Название | ГГГГММДДTHHMMSS | Суть задания и ссылка: URL | Аудитория или AIU]

────────────────────
🏛 **РАСПИСАНИЕ И АУДИТОРИИ**
• **Предмет**: аудитория, перенос или отмена пары ([источник](URL))

────────────────────
📂 **МАТЕРИАЛЫ И ССЫЛКИ**
• Название материала / ссылка на ресурс или слайды ([источник](URL))

────────────────────
📝 **ПЛАНЫ И ДОГОВОРЕННОСТИ**
• Встречи, поездки, совместные планы, кто что собирается делать ([источник](URL))

────────────────────
💬 **О ЧЁМ БОЛТАЛИ**
• Коротко, 1 строкой на тему: о чём шла неформальная болтовня, шутки, мемы, обсуждения (не пропускай, пользователь хочет быть в курсе) ([источник](URL))

────────────────────
🗒 **МОИ ЗАМЕТКИ**
• Сообщения с тегом [Мои заметки] — передавай дословно и кратко, сохраняя даты и сроки (например «3 tasks practice fri 09.10») ([источник](URL))

7. КЛИКАБЕЛЬНЫЕ ССЫЛКИ:
   Для КАЖДОГО пункта в конце строки ОБЯЗАТЕЛЬНО ставь:
   `([источник](URL))`
   URL бери из поля "Ссылка: https://..." соответствующего сообщения или фото!

8. Считывай записи с прикрепленных фото досок и включай их в соответствующие пункты со ссылкой на фото.
"""

    SUBJECT_SYSTEM_PROMPT = """Ты — академический ассистент студентов группы COMSE-26B Международного университета «Ала-Тоо» (AIU, Бишкек).
Твоя задача — найти в сообщениях чата и фото ВСЮ информацию, касающуюся ТОЛЬКО одного конкретного предмета и его преподавателя.

СТРОЖАЙШИЕ ПРАВИЛА ОФОРМЛЕНИЯ:
1. Выводи информацию СТРОГО в виде разделов с пунктами (bullet points `• `):

⏰ **АКТУАЛЬНЫЕ ЗАДАНИЯ И ДЕДЛАЙНЫ**
• **Суть задания/лабы** — точный срок сдачи ([источник](URL))
  [CALENDAR_EVENT: [COMSE] Предмет: Название | ГГГГММДДTHHMMSS | Суть задания и ссылка: URL | Аудитория или AIU]

💬 **ПОСЛЕДНИЕ СООБЩЕНИЯ И ОБЪЯВЛЕНИЯ**
• Важное объявление преподавателя или одногруппников по этому предмету ([источник](URL))

2. МЕЖДУ КАЖДЫМ ПУНКТОМ ОБЯЗАТЕЛЬНО ОСТАВЛЯЙ ПУСТУЮ СТРОКУ (\\n\\n)!
3. Если заданий или лаб в сообщениях нет, напиши:
• Актуальных домашних заданий и дедлайнов не найдено.
4. В конце каждого пункта ОБЯЗАТЕЛЬНО ставь кликабельную ссылку `([источник](URL))`.
5. НЕ ПИШИ ВВОДНЫЙ ИЛИ ЗАКЛЮЧИТЕЛЬНЫЙ ТЕКСТ! Сразу переходи к разделам.
"""

    ASK_SYSTEM_PROMPT = """Ты — помощник студентов группы COMSE-26B (университет «Ала-Тоо», Бишкек).
Отвечай на вопрос студента ТОЛЬКО по приведённой переписке чатов группы и списку дедлайнов.

Правила:
1. Ответ — 1–5 коротких пунктов `• `, без вступлений.
2. К каждому факту ставь ссылку `([источник](URL))`, URL бери из поля «Ссылка» сообщения.
3. Если сообщения противоречат друг другу, укажи самое свежее и отметь, что раньше говорили иначе.
4. Если ответа в переписке нет — честно напиши одну строку: «В переписке за этот период ответа не нашёл.» Не выдумывай.
5. Для жирного шрифта используй `**Текст**`, решётки (#) не используй.
"""

    def __init__(self, engine: Optional[GeminiEngine] = None):
        self.engine = engine or get_engine()

    def _fit(self, formatted_messages: List[str], photos: List[Dict[str, Any]]) -> Tuple[List[str], int]:
        """Обрезает выгрузку до бюджета токенов (оставляя самые новые сообщения)."""
        reserved = 6_000 + len(photos) * PHOTO_TOKEN_ESTIMATE
        kept, dropped = trim_to_budget(formatted_messages, self.engine.max_input_tokens, reserved)
        if dropped:
            logger.warning("Выгрузка слишком большая: отброшено %d старых сообщений из %d", dropped, len(formatted_messages))
        return kept, dropped

    @staticmethod
    def _photo_parts(photos: List[Dict[str, Any]]) -> List[Any]:
        parts: List[Any] = []
        for p in photos:
            parts.append(f"\n[Фото к сообщению ID:{p['msg_id']} | Ссылка: {p['link']}]:")
            parts.append(types.Part.from_bytes(data=p["bytes"], mime_type=p["mime_type"]))
        return parts

    @staticmethod
    def _trim_note(dropped: int) -> str:
        if not dropped:
            return ""
        return f"\n\n**__(Сообщений было слишком много: самые старые {dropped} не вошли в сводку.)__**"

    async def _generate_with_photo_fallback(
        self, base: List[Any], photos: List[Dict[str, Any]], tail: str, system_prompt: str, cache_key: str
    ) -> str:
        """Запрос с фото; если Gemini не справился — повтор только по тексту."""
        try:
            return await self.engine.generate(
                base + (self._photo_parts(photos) if photos else []) + [tail],
                system_instruction=system_prompt,
                cache_key=cache_key,
            )
        except AllModelsFailed:
            if not photos:
                raise
            logger.warning("Повтор запроса без фото...")
            text = await self.engine.generate(base + [tail], system_instruction=system_prompt, cache_key=cache_key + ":nophoto")
            return text + "\n\n**__(Примечание: фото досок пропущены из-за нагрузки на сервера Google)__**"

    async def generate_digest(
        self,
        formatted_messages: List[str],
        photos: List[Dict[str, Any]],
        period_label: str = "за последние сутки",
        only_homework: bool = False,
    ) -> str:
        """Формирует мультимодальный контекст и отправляет запрос в Gemini."""
        if not formatted_messages and not photos:
            empty_title = "ДОМАШНИЕ ЗАДАНИЯ И ДЕДЛАЙНЫ" if only_homework else f"ДАЙДЖЕСТ: {period_label.upper()}"
            return f"📅 **{empty_title}**\n\nЗа указанный период сообщений и учебных материалов не найдено."

        messages, dropped = self._fit(formatted_messages, photos)
        system_prompt = self.HOMEWORK_SYSTEM_PROMPT if only_homework else self.GENERAL_SYSTEM_PROMPT
        base: List[Any] = [
            f"Университет: «Ала-Тоо» (AIU), направление COMSE\n"
            f"Сегодня: {bishkek_now().strftime('%Y-%m-%d %H:%M')} (Бишкек)\n"
            f"Расписание группы: {schedule_prompt_text()}\n"
            f"Период анализа: {period_label}\n"
            f"Режим: {'ТОЛЬКО ДОМАШНИЕ ЗАДАНИЯ И ДЕДЛАЙНЫ' if only_homework else 'ОБЩИЙ ДАЙДЖЕСТ'}\n\n"
            f"Вот хронологическая выгрузка сообщений из чата:\n\n```text\n" + "\n".join(messages) + "\n```\n\n"
        ]
        if photos:
            base.append(
                f"\n📸 К сообщениям также прикреплены следующие {len(photos)} фотографий (доски с записями, расписания, слайды):\n"
                "Распознай рукописный текст на них и включи данные в пункты со ссылками на соответствующие фото:\n"
            )
        if only_homework:
            tail = ("\nСформируй список СТРОГО домашних заданий, лаб и дедлайнов в виде четких пунктов (bullet points `• `) "
                    "со ссылками `([источник](URL))` у каждого пункта. НЕ ПИШИ ВВОДНЫЙ АБЗАЦ ИЛИ ОБОБЩЕНИЯ!")
        else:
            tail = ("\nСформируй лаконичный дайджест СТРОГО в виде пунктов (bullet points `• `) "
                    "с обязательными кликабельными ссылками `([источник](URL))` у каждого пункта. "
                    "НЕ ПИШИ ВВОДНЫЙ ТЕКСТ ИЛИ ОБОБЩЕНИЯ! Сразу переходи к пунктам.")

        cache_key = ResponseCache.make_key(
            "digest", only_homework, period_label, messages, [p["link"] for p in photos]
        )
        logger.info("Запрос сводки в Gemini (строк: %d, фото: %d, режим: %s)",
                    len(messages), len(photos), "homework" if only_homework else "general")
        text = await self._generate_with_photo_fallback(base, photos, tail, system_prompt, cache_key)
        return (text or "Пустой ответ от модели.") + self._trim_note(dropped)

    async def generate_subject_summary(
        self,
        subject_title: str,
        teacher: str,
        formatted_messages: List[str],
        photos: List[Dict[str, Any]],
    ) -> str:
        """Формирует узконаправленную сводку по одному предмету (задания, дедлайны, объявления препода)."""
        if not formatted_messages and not photos:
            return (
                "⏰ **АКТУАЛЬНЫЕ ЗАДАНИЯ И ДЕДЛАЙНЫ**\n"
                "• За последнюю неделю заданий в чатах не зафиксировано.\n\n"
                "💬 **ПОСЛЕДНИЕ СООБЩЕНИЯ И ОБЪЯВЛЕНИЯ**\n"
                "• Новых сообщений от преподавателя не найдено."
            )

        messages, dropped = self._fit(formatted_messages, photos)
        base: List[Any] = [
            f"Предмет: {subject_title}\n"
            f"Преподаватель: {teacher}\n"
            f"Сегодня: {bishkek_now().strftime('%Y-%m-%d %H:%M')} (Бишкек)\n\n"
            f"Вот хронологическая выгрузка сообщений из чатов группы COMSE-26:\n\n```text\n" + "\n".join(messages) + "\n```\n\n"
        ]
        if photos:
            base.append(f"\n📸 Фотографии из чата ({len(photos)} шт.):\n")
        tail = (f"\nНайди и собери ВСЕ задания, лабораторные работы, дедлайны и объявления строго по предмету '{subject_title}'. "
                "Разделяй пункты пустыми строками! Не пиши вводных слов!")
        cache_key = ResponseCache.make_key("subject", subject_title, messages, [p["link"] for p in photos])
        try:
            text = await self._generate_with_photo_fallback(base, photos, tail, self.SUBJECT_SYSTEM_PROMPT, cache_key)
        except AllModelsFailed:
            return "Не удалось связаться с Gemini для формирования карточки предмета."
        return (text or "Пустой ответ от модели.") + self._trim_note(dropped)

    async def answer_question(
        self, question: str, formatted_messages: List[str], deadlines_text: str, period_label: str
    ) -> str:
        """Ответ на вопрос студента по переписке (команда /ask)."""
        messages, dropped = self._fit(formatted_messages, [])
        contents = [
            f"Сегодня: {bishkek_now().strftime('%Y-%m-%d %H:%M')} (Бишкек)\n"
            f"Расписание группы: {schedule_prompt_text()}\n\n"
            f"Известные дедлайны:\n{deadlines_text or '(нет)'}\n\n"
            f"Переписка чатов ({period_label}), от старых к новым:\n```text\n" + "\n".join(messages) + "\n```\n\n"
            f"Вопрос студента: {question}"
        ]
        cache_key = ResponseCache.make_key("ask", question.strip().lower(), messages, deadlines_text)
        text = await self.engine.generate(contents, system_instruction=self.ASK_SYSTEM_PROMPT, cache_key=cache_key)
        return (text or "В переписке за этот период ответа не нашёл.") + self._trim_note(dropped)



# ==============================================================================
# 5. Доставка результата в канал (ТГК) или Saved Messages
# ==============================================================================
class TelegramDispatcher:
    """Обеспечивает безопасную отправку дайджеста в целевой канал или Избранное."""

    TELEGRAM_MAX_LENGTH = 4096
    SAFE_CHUNK_LIMIT = 3900

    @classmethod
    def split_message(cls, text: str) -> List[str]:
        """Безопасно разбивает длинный текст по абзацам (\n\n) или строкам (\n)."""
        if len(text) <= cls.SAFE_CHUNK_LIMIT:
            return [text]

        chunks: List[str] = []
        paragraphs = text.split("\n\n")
        current_chunk: List[str] = []
        current_length = 0

        for para in paragraphs:
            para_len = len(para) + 2
            if para_len > cls.SAFE_CHUNK_LIMIT:
                if current_chunk:
                    chunks.append("\n\n".join(current_chunk).strip())
                    current_chunk = []
                    current_length = 0

                lines = para.split("\n")
                for line in lines:
                    line_len = len(line) + 1
                    if current_length + line_len > cls.SAFE_CHUNK_LIMIT:
                        if current_chunk:
                            chunks.append("\n".join(current_chunk).strip())
                            current_chunk = []
                            current_length = 0

                    if line_len > cls.SAFE_CHUNK_LIMIT:
                        for i in range(0, len(line), cls.SAFE_CHUNK_LIMIT):
                            chunks.append(line[i : i + cls.SAFE_CHUNK_LIMIT])
                    else:
                        current_chunk.append(line)
                        current_length += line_len
            elif current_length + para_len > cls.SAFE_CHUNK_LIMIT:
                chunks.append("\n\n".join(current_chunk).strip())
                current_chunk = [para]
                current_length = para_len
            else:
                current_chunk.append(para)
                current_length += para_len

        if current_chunk:
            chunks.append("\n\n".join(current_chunk).strip())

        return [c for c in chunks if c.strip()]

    @classmethod
    async def send_digest(
        cls,
        client: TelegramClient,
        text: str,
        destination: Union[int, str] = "me",
        buttons: Any = None,
    ) -> None:
        """Отправляет готовый дайджест в целевой канал или Saved Messages ('me'). Кнопки — под последней частью."""
        try:
            dest_entity = await client.get_entity(destination)
            dest_name = getattr(dest_entity, "title", str(destination))
        except Exception:
            dest_entity = destination
            dest_name = str(destination)

        # Выполняем санитайзинг и проверку разметки перед отправкой
        cleaned_full_text = sanitize_telegram_markdown(text)
        chunks = cls.split_message(cleaned_full_text)
        total_chunks = len(chunks)

        logger.info("Отправка дайджеста в назначение: %s (частей: %d)...", dest_name, total_chunks)

        for idx, chunk in enumerate(chunks, 1):
            formatted_chunk = chunk
            if total_chunks > 1:
                header = f"📄 **Часть {idx} из {total_chunks}**\n\n"
                formatted_chunk = header + chunk

            extra = {"buttons": buttons} if (buttons and idx == total_chunks) else {}
            try:
                await client.send_message(dest_entity, formatted_chunk, parse_mode="md", **extra)
            except Exception as e:
                logger.warning("Ошибка Markdown при отправке части %d (%s). Очищаем спецсимволы...", idx, e)
                # Безопасная очистка звездочек, если Telegram все еще отклоняет разметку
                plain_chunk = re.sub(r"\*\*|\_\_", "", formatted_chunk)
                await client.send_message(dest_entity, plain_chunk, **extra)

            if idx < total_chunks:
                await asyncio.sleep(0.7)

        logger.info("Дайджест успешно доставлен в %s!", dest_name)


# ==============================================================================
# 6. Основная логика генерации сводки
# ==============================================================================
async def process_digest(
    client: TelegramClient,
    config: Config,
    period_query: Optional[str] = None,
    destination_override: Optional[Union[int, str]] = None,
    force_all: bool = False,
    only_homework: bool = False,
    send_client: Optional[TelegramClient] = None,
    source: Optional[str] = None,
    user_id: Optional[int] = None,
) -> Tuple[str, bool]:
    """
    Выполняет полный цикл генерации сводки.
    source: None — общий дайджест (студчат + COMSE), "student" / "comse" / "notes" — один источник,
    "hw" — домашние задания (чаты ДЗ + чаты предметов + заметки + COMSE, окно 7 дней).
    user_id: чья отметка «прочитано» используется для режима «новые сообщения». У каждого
    пользователя своя отметка; без user_id (CLI, канал) используется общая.
    """
    destination = destination_override or config.output_chat_identifier

    # Фильтр источника: hw / student / comse / notes (None = все чаты)
    if source == "hw":
        chats = [c for c in config.target_chats if chat_kind(c) in KINDS_FOR_DEADLINES]
        if not chats:
            chats = config.target_chats
        source_suffix = " — ДОМАШНИЕ ЗАДАНИЯ"
        only_homework = True
    elif source:
        chats = [c for c in config.target_chats if chat_kind(c) == source]
        if not chats:
            raise ValueError(f"Источник '{source}' не настроен в .env")
        source_titles = {"student": " — СТУДЧАТ", "comse": " — COMSE-2026", "notes": " — ЗАМЕТКИ"}
        source_suffix = source_titles.get(source, "")
    else:
        # Общий дайджест собирает из студчата и COMSE-2026
        chats = [c for c in config.target_chats if chat_kind(c) in ["student", "comse"]]
        if not chats:
            chats = config.target_chats
        source_suffix = ""

    collector = TelegramCollector(client, chats)
    now = bishkek_now()

    def cursor_key(ch: Union[int, str]) -> Union[int, str]:
        return f"u{user_id}:{ch}" if user_id else ch

    start_dt, end_dt = None, None
    min_ids: Dict[Union[int, str], int] = {}
    is_incremental = False
    is_new_query = not period_query or period_query.strip().lower() in ["новые", "new"]

    if (source in ["notes", "hw"] or only_homework) and is_new_query:
        start_dt = now - timedelta(days=7)
        end_dt = now
        label = "последние 7 дней"
    elif not is_new_query:
        start_dt, end_dt, label = parse_date_period(period_query, ref_dt=now)
        logger.info("Исторический режим: период '%s' -> %s", period_query, label)
    else:
        is_incremental = True
        label = "новые сообщения"
        if not force_all:
            for ch in chats:
                saved_id = StateManager.get_last_read_id(cursor_key(ch))
                if saved_id:
                    min_ids[ch] = saved_id
        if user_id:
            if len(min_ids) < len(chats):
                # Первый запрос пользователя: не вываливаем тысячи старых сообщений, берём последние сутки
                start_dt = now - timedelta(hours=24)
                if not min_ids:
                    label = "новые сообщения (за последние 24 часа)"
            else:
                # Давно не заходил — показываем не больше недели
                start_dt = now - timedelta(days=7)

    messages, photos, max_msg_ids = await collector.collect_messages(
        limit=config.target_limit,
        start_dt=start_dt,
        end_dt=end_dt,
        min_ids=min_ids if is_incremental else None,
        max_photos=config.max_vision_photos,
    )

    current_timestamp = now.strftime("%d.%m.%Y в %H:%M")
    sender = send_client or client

    if not messages and not photos:
        logger.info("Нет содержательных сообщений для дайджеста (%s).", label)
        if only_homework:
            notice = (
                f"⏰ **ДОМАШНИЕ ЗАДАНИЯ И ДЕДЛАЙНЫ (COMSE-26B)**\n"
                f"⏱ **Сформирован:** {current_timestamp}\n\n"
                f"ℹ️ За выбранный период ({label}) домашних заданий не найдено."
            )
        else:
            notice = (
                f"📅 **СВОДКА{source_suffix}: {label.upper()}**\n"
                f"⏱ **Сформирован:** {current_timestamp}\n\n"
                f"ℹ️ Новых сообщений с учебной информацией не найдено."
            )
        await TelegramDispatcher.send_digest(sender, notice, destination)
        return label, False

    digest_body = await GeminiSummarizer().generate_digest(
        formatted_messages=messages,
        photos=photos,
        period_label=label,
        only_homework=only_homework,
    )

    # Очищаем ответ от сырых решеток и нормализуем линии
    cleaned_body = sanitize_telegram_markdown(digest_body)
    cleaned_body = enrich_with_calendar_links(cleaned_body)

    if only_homework:
        header = (
            f"⏰ **ДОМАШНИЕ ЗАДАНИЯ И ДЕДЛАЙНЫ (COMSE-26B)**\n"
            f"⏱ **Сформирован:** {current_timestamp}\n\n"
        )
    else:
        header = (
            f"📰 **ИНФО-СВОДКА (COMSE-26B){source_suffix}: {label.upper()}**\n"
            f"⏱ **Сформирован:** {current_timestamp}\n\n"
        )

    disclaimer = (
        "\n\n────────────────────\n"
        "**__Примечание: Данная информация сформирована на основе переписки в чатах. "
        "Она может меняться, так как бот не сидит на парах оффлайн.__**"
    )
    await TelegramDispatcher.send_digest(sender, header + cleaned_body + disclaimer, destination)

    if is_incremental and max_msg_ids:
        for ch, m_id in max_msg_ids.items():
            if m_id:
                StateManager.save_last_read_id(cursor_key(ch), m_id)

    return label, True


# ==============================================================================
# 6.1. Карточка отдельного предмета (/matan, /java и др.)
# ==============================================================================
async def process_subject_digest(
    client: TelegramClient,
    config: Config,
    subject_key: str,
    subject_data: Dict[str, Any],
    destination_override: Optional[Union[int, str]] = None,
    send_client: Optional[TelegramClient] = None,
    period_query: Optional[str] = None,
) -> bool:
    """Генерирует карточку по конкретному предмету (ближайшая пара, дз, новости препода) с учетом периода."""
    destination = destination_override or config.output_chat_identifier
    # Общие чаты + чат именно этого предмета (чаты других предметов не нужны и только тратят токены)
    chats = [c for c in config.target_chats if chat_kind(c) != "subject" or chat_subject(c) == subject_key]
    collector = TelegramCollector(client, chats)

    now_dt = bishkek_now()
    if period_query:
        start_dt, end_dt, period_label = parse_date_period(period_query, ref_dt=now_dt)
        if start_dt is None and end_dt is None:
            start_dt = now_dt - timedelta(days=7)
            end_dt = now_dt
    else:
        start_dt = now_dt - timedelta(days=7)
        end_dt = now_dt
        period_label = "последние 7 дней"

    messages, photos, _ = await collector.collect_messages(
        limit=min(config.target_limit, 2000),
        start_dt=start_dt,
        end_dt=end_dt,
        max_photos=config.max_vision_photos,
    )

    next_lesson_str = get_next_lesson_info(subject_data, now_dt)

    ai_body = await GeminiSummarizer().generate_subject_summary(
        subject_title=subject_data["title"],
        teacher=subject_data["teacher"],
        formatted_messages=messages,
        photos=photos,
    )

    cleaned_body = sanitize_telegram_markdown(ai_body)
    cleaned_body = enrich_with_calendar_links(cleaned_body)

    current_timestamp = now_dt.strftime("%d.%m.%Y в %H:%M")

    card = (
        f"🎓 **{subject_data['title']}**\n"
        + (f"👨‍🏫 Преподаватель: {subject_data['teacher']}\n" if subject_data.get("teacher") else "")
        + f"⏱ **Период:** {period_label} (сформирован: {current_timestamp})\n\n"
        f"🏛 **Ближайшая пара:**\n"
        f"{next_lesson_str}\n\n"
        f"────────────────────\n"
        f"{cleaned_body}\n\n"
        f"────────────────────\n"
        f"**__Примечание: Данная информация может меняться, так как бот не сидит на парах оффлайн.__**"
    )

    sender = send_client or client
    await TelegramDispatcher.send_digest(sender, card, destination)
    return True


# ==============================================================================
# 6.2. База дедлайнов: извлечение из новых сообщений (один небольшой запрос к Gemini)
# ==============================================================================
_extraction_lock = asyncio.Lock()


def _parse_json_reply(text: str) -> Dict[str, Any]:
    text = (text or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
    return json.loads(text) if text else {"new": [], "updates": []}


def resolve_lesson_due(subject_key, subject_text, day, not_before=None):
    """
    Срок «к паре»: начало первой пары предмета в этот день по расписанию (Google Sheets),
    а если в этот день пары нет — ближайшей следующей. Ключ предмета берётся из ответа модели,
    а если его нет — по названию предмета.
    """
    key = subject_key or subject_key_for(subject_text)
    return lesson_start(key, day)


async def run_deadline_extraction(
    client: TelegramClient,
    config: Config,
    store: dl.DeadlineStore,
    max_photos: int = 4,
    rescan_days: Optional[int] = None,
) -> Dict[str, int]:
    """
    Читает новые сообщения из чатов ДЗ, чатов предметов, заметок и COMSE (с прошлого прогона, не старше 14 дней)
    и обновляет базу дедлайнов. Если новых сообщений нет — Gemini не вызывается.
    К новым сообщениям добавляется контекст — по 15 последних уже обработанных сообщений из чатов,
    где появилось новое, чтобы задания из переписки («Тесты OCS?» — «Их тоже да») не терялись.
    rescan_days: перечитать последние N дней заново, не глядя на отметку прошлого сбора
    (дубли отсекаются по списку известных дедлайнов).
    """
    async with _extraction_lock:
        chats = [c for c in config.target_chats if chat_kind(c) in KINDS_FOR_DEADLINES]
        now = bishkek_now()
        if rescan_days:
            min_ids = {}
            start_dt = now - timedelta(days=rescan_days)
        else:
            min_ids = {c: store.cursor[str(c)] for c in chats if store.cursor.get(str(c))}
            start_dt = now - timedelta(days=14)
        collector = TelegramCollector(client, chats)
        messages, photos, max_ids = await collector.collect_messages(
            limit=1500,
            start_dt=start_dt,
            min_ids=min_ids or None,
            max_photos=max_photos,
        )
        counts = {"added": 0, "updated": 0, "cancelled": 0, "skipped": 0, "messages": len(messages)}

        if messages or photos:
            engine = get_engine()
            context_lines: List[str] = []
            for ch, cursor in min_ids.items():
                if ch in max_ids:  # контекст нужен только там, где есть новые сообщения
                    context_lines += await collector.recent_context(ch, cursor)
            context_lines, _ = trim_to_budget(context_lines, 8_000)
            messages, dropped = trim_to_budget(
                messages, engine.max_input_tokens, reserved=18_000 + len(photos) * PHOTO_TOKEN_ESTIMATE
            )
            teachers_text = "; ".join(f"{s['title']} — {s['teacher']}" for s in SUBJECT_REGISTRY.values())
            prompt = dl.build_extraction_prompt(
                store, messages, now, schedule_prompt_text(),
                context_lines=context_lines, teachers_text=teachers_text,
            )
            contents: List[Any] = [prompt] + GeminiSummarizer._photo_parts(photos)
            reply = await engine.generate(
                contents,
                system_instruction=dl.EXTRACTION_SYSTEM_PROMPT,
                json_schema=dl.EXTRACTION_SCHEMA,
            )
            try:
                result = _parse_json_reply(reply)
            except ValueError as e:
                raise RuntimeError(f"Gemini вернул некорректный JSON дедлайнов: {e}") from e
            counts.update(store.apply_extraction(result, now, source="auto", lesson_resolver=resolve_lesson_due))
            logger.info(
                "📚 Дедлайны: +%d новых, %d изменено, %d отменено (сообщений: %d, отброшено старых: %d)",
                counts["added"], counts["updated"], counts["cancelled"], len(messages), dropped,
            )

        for ch, m_id in max_ids.items():
            store.cursor[str(ch)] = max(m_id, store.cursor.get(str(ch), 0))
        store.last_run = now.isoformat()
        store.save()
        return counts


def render_deadlines_message(store: dl.DeadlineStore, horizon_days: int = 14) -> str:
    now = bishkek_now()
    items = store.active(now, horizon_days=horizon_days, include_overdue_hours=6)
    updated = ""
    if store.last_run:
        updated = f"⏱ **Обновлено:** {datetime.fromisoformat(store.last_run).strftime('%d.%m в %H:%M')}\n\n"
    body = dl.render_list(items, now, f"ℹ️ На ближайшие {horizon_days} дней дедлайнов не зафиксировано.")
    return (
        f"⏰ **ДЕДЛАЙНЫ НА {horizon_days} ДНЕЙ (COMSE-26B)**\n{updated}{body}\n\n"
        f"────────────────────\n"
        f"**__Список собирается автоматически из чатов ДЗ, чатов предметов, заметок и COMSE. "
        f"Задания за прошлые даты: `/hw вчера`, `/hw за неделю`.__**"
    )


# ==============================================================================
# 6.3. Утренний пуш (Daily Morning Push) и фоновый мониторинг
# ==============================================================================
async def send_morning_push(
    poster_client: TelegramClient,
    config: Config,
    destination: Union[int, str],
    store: dl.DeadlineStore,
) -> bool:
    """
    Утренний брифинг: расписание на сегодня, дедлайны на неделю и ближайшие экзамены.
    Берётся из базы дедлайнов — квота Gemini не тратится.
    """
    logger.info("🌅 Формирование утреннего брифинга для %s...", destination)
    now = bishkek_now()
    day_name, sched_text = get_schedule_for_day(now.weekday())

    upcoming = store.active(now, horizon_days=7)
    hw_display = dl.render_list(upcoming, now, "ℹ️ На ближайшую неделю дедлайнов не зафиксировано.", with_calendar=False)
    exams = [it for it in store.active(now, horizon_days=14) if it.get("kind") in dl.EXAM_KINDS]
    exams_line = ""
    if exams:
        first = exams[0]
        days = (datetime.fromisoformat(first["due"]).date() - now.date()).days
        when = "сегодня" if days == 0 else ("завтра" if days == 1 else f"через {days} дн.")
        exams_line = (
            f"\n\n🎓 **Ближайшая проверка:** {first['subject']} — {first['title']} ({when}). "
            f"Все экзамены: `/exams`"
        )

    briefing = (
        f"🌅 **ДОБРОЕ УТРО, COMSE-26B!**\n"
        f"📅 **{day_name.upper()} ({now.strftime('%d.%m.%Y')})**\n"
        f"{DIVIDER_HEAVY}\n\n"
        f"🏛 **РАСПИСАНИЕ НА СЕГОДНЯ:**\n"
        f"{sched_text}\n\n"
        f"{DIVIDER_LIGHT}\n"
        f"⏰ **ДЕДЛАЙНЫ НА НЕДЕЛЮ:**\n"
        f"{hw_display}{exams_line}\n\n"
        f"{DIVIDER_LIGHT}\n"
        f"💡 Меню команд: `/help` | Что сейчас: `/now` | Дедлайны: `/hw`\n"
        f"Хорошего и продуктивного дня! 🚀"
    )

    await TelegramDispatcher.send_digest(poster_client, briefing, destination)
    logger.info("✅ Утренний брифинг успешно опубликован в %s", destination)
    return True


SHEETS_CHECK_TIMES = ["07:00", "07:45", "09:15", "10:45", "13:00"]
MORNING_PUSH_TIME = "07:30"
DEFAULT_DEADLINE_SCAN_TIMES = "07:20,12:00,16:00,20:00,22:30"
SLOT_WINDOW_MINUTES = 20  # если бот был перезапущен, слот срабатывает с опозданием до 20 минут


def _slot_is_due(now: datetime, slot: str) -> bool:
    hh, mm = (int(x) for x in slot.split(":"))
    slot_dt = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
    return timedelta(0) <= now - slot_dt < timedelta(minutes=SLOT_WINDOW_MINUTES)


def _parse_times_env(raw: Optional[str], default: str) -> List[str]:
    times = []
    for part in (raw or default).split(","):
        part = part.strip()
        if re.fullmatch(r"\d{1,2}:\d{2}", part):
            hh, mm = part.split(":")
            times.append(f"{int(hh):02d}:{mm}")
    return times or _parse_times_env(default, default)


async def process_server_triggers(
    data_client: TelegramClient,
    config: Config,
    store: dl.DeadlineStore,
    report: Optional[Any] = None,
    trigger_dir: str = server_triggers.TRIGGER_DIR,
) -> List[Dict[str, Any]]:
    """Выполняет команды из файлов в triggers/ (hw, hw_rescan). В чаты ничего не отправляет."""
    results = []
    for command, rescan_days in server_triggers.take_triggers(trigger_dir):
        started = bishkek_now().isoformat(timespec="seconds")
        logger.info("📥 Локальная команда с сервера: %s%s", command, f" ({rescan_days} дн.)" if rescan_days else "")
        try:
            counts = await run_deadline_extraction(data_client, config, store, rescan_days=rescan_days)
            results.append(server_triggers.write_result(command, started, counts=counts, trigger_dir=trigger_dir))
        except Exception as e:
            results.append(server_triggers.write_result(command, started, error=str(e), trigger_dir=trigger_dir))
            if report:
                await report("extraction", f"Ошибка локальной команды {command}: {e}")
    return results


async def schedule_watcher_loop(
    poster_client: TelegramClient,
    output_chat: Union[int, str],
    data_client: TelegramClient,
    config: Config,
    store: dl.DeadlineStore,
    notify_owner: Optional[Any] = None,
):
    """
    Фоновый цикл (время Бишкека):
    - сбор дедлайнов из новых сообщений (DEADLINE_SCAN_TIMES, по умолчанию 07:20, 12:00, 16:00, 20:00, 22:30);
    - 07:30 — утренний брифинг в канал;
    - 07:00, 07:45, 09:15, 10:45, 13:00 — проверка Google Sheets;
    - каждые 25 секунд — локальные команды из triggers/ и напоминания о дедлайнах (за сутки и за 3 часа, кроме 23:00–07:00).
    """
    scan_times = _parse_times_env(os.getenv("DEADLINE_SCAN_TIMES"), DEFAULT_DEADLINE_SCAN_TIMES)
    logger.info(
        "Запущен фоновый мониторинг (Google Sheets: %s | Утренний пуш: %s | Сбор дедлайнов: %s)",
        ", ".join(SHEETS_CHECK_TIMES), MORNING_PUSH_TIME, ", ".join(scan_times),
    )
    fired: set = set()
    fired_day: Optional[str] = None

    async def report(key: str, text: str) -> None:
        logger.error(text)
        if notify_owner:
            await notify_owner(key, f"⚠️ {text}")

    # При запуске: если база дедлайнов пустая или давно не обновлялась — обновляем сразу
    stale = not store.last_run or bishkek_now() - datetime.fromisoformat(store.last_run) > timedelta(hours=6)
    if stale:
        try:
            await run_deadline_extraction(data_client, config, store)
        except Exception as e:
            await report("extraction", f"Не удалось обновить базу дедлайнов при запуске: {e}")

    while True:
        try:
            now = bishkek_now()
            day = now.date().isoformat()
            if day != fired_day:
                fired, fired_day = set(), day

            # 1. Сбор дедлайнов
            for slot in scan_times:
                if f"scan:{slot}" not in fired and _slot_is_due(now, slot):
                    fired.add(f"scan:{slot}")
                    try:
                        await run_deadline_extraction(data_client, config, store)
                    except Exception as e:
                        await report("extraction", f"Ошибка сбора дедлайнов ({slot}): {e}")

            # 2. Утренний брифинг
            if "morning" not in fired and _slot_is_due(now, MORNING_PUSH_TIME):
                fired.add("morning")
                try:
                    await send_morning_push(poster_client, config, output_chat, store)
                except Exception as e:
                    await report("morning", f"Ошибка при отправке утреннего брифинга: {e}")

            # 3. Проверка Google Sheets
            for slot in SHEETS_CHECK_TIMES:
                if f"sheets:{slot}" not in fired and _slot_is_due(now, slot):
                    fired.add(f"sheets:{slot}")
                    logger.info("Срабатывание таймера проверки Google Sheets: %s", slot)
                    loop = asyncio.get_running_loop()
                    changed, report_text = await loop.run_in_executor(None, sync_schedule_data)
                    if changed:
                        alert = (
                            f"📢 **ВНИМАНИЕ: ОБНОВЛЕНИЕ РАСПИСАНИЯ!**\n\n"
                            f"ℹ️ {report_text}\n\n"
                            f"Для просмотра актуального расписания отправьте `/today` или `/tomorrow`."
                        )
                        await TelegramDispatcher.send_digest(poster_client, alert, output_chat)
                    else:
                        logger.info("Проверка Google Sheets (%s): без изменений.", slot)

            # 4. Локальные команды с сервера (файлы в triggers/, см. server_triggers.py)
            await process_server_triggers(data_client, config, store, report)

            # 5. Напоминания о дедлайнах
            for item, tag in store.due_reminders(bishkek_now()):
                try:
                    await TelegramDispatcher.send_digest(poster_client, dl.render_reminder(item, tag, bishkek_now()), output_chat)
                    store.mark_reminded(item["id"], tag)
                    store.save()
                    logger.info("🔔 Напоминание (%s): %s — %s", tag, item["subject"], item["title"])
                except Exception as e:
                    await report("reminder", f"Не удалось отправить напоминание о дедлайне: {e}")
                    break

        except Exception as e:
            await report("watcher", f"Ошибка в фоновом цикле: {e}")

        await asyncio.sleep(25)


# ==============================================================================
# 7. Интерактивный фоновый слушатель команд (--listen)
# ==============================================================================
BOT_MENU_COMMANDS = [
    ("now", "Какая пара сейчас и где"),
    ("today", "Расписание на сегодня"),
    ("tomorrow", "Расписание на завтра"),
    ("hw", "Дедлайны на 2 недели (мгновенно)"),
    ("exams", "Обратный отсчёт до квизов и экзаменов"),
    ("ask", "Вопрос по переписке: /ask когда мидтерм?"),
    ("missed", "Что я пропустил: /missed 3"),
    ("digest", "Общая сводка: студчат + COMSE"),
    ("comse", "Официальные объявления COMSE-2026"),
    ("chat", "Сводка студенческого чата"),
    ("morning", "Утренний брифинг"),
    ("notes", "Личные заметки (только владелец)"),
    ("matan", "Calculus I (Матан)"),
    ("java", "Java Programming"),
    ("linal", "Linear Algebra (Линал)"),
    ("cs", "Intro to Eng & CS"),
    ("english", "English Language"),
    ("geo", "География Кыргызстана"),
    ("pe", "Физкультура"),
    ("manas", "Манасоведение"),
    ("russian", "Русский язык"),
    ("postfix", "Памятка: даты и периоды"),
    ("sync", "Обновить расписание из Google Sheets"),
    ("guide", "Руководство пользователя"),
    ("help", "Меню всех команд"),
]

ASK_LOOKBACK_DAYS = 7
OWNER_NOTICE_COOLDOWN = 1800  # одно и то же уведомление владельцу — не чаще раза в 30 минут


class ButtonCommandEvent:
    """Нажатие инлайн-кнопки, представленное как текстовая команда (для execute_command)."""

    def __init__(self, callback_event: Any, command: str):
        self._cb = callback_event
        self.raw_text = command
        self.chat_id = callback_event.chat_id
        self.sender_id = callback_event.sender_id
        self.is_private = bool(getattr(callback_event, "is_private", False))
        self.out = False

    async def reply(self, text: str, **kwargs: Any) -> Any:
        return await self._cb.respond(text, **kwargs)


def user_error_text(err: Exception) -> str:
    if isinstance(err, AllModelsFailed):
        return "❌ Gemini сейчас недоступен или дневной лимит исчерпан. Попробуйте позже — мгновенные команды (/today, /now, /hw, /exams) работают."
    return "❌ Не получилось сформировать ответ. Попробуйте позже."


def _first_arg(raw_lower: str, triggers: List[str]) -> Optional[str]:
    """Если текст — один из триггеров (с аргументом или без), возвращает аргумент ('' — без аргумента)."""
    for t in triggers:
        if raw_lower == t:
            return ""
        if raw_lower.startswith(t + " "):
            return raw_lower[len(t):].strip()
    return None


async def run_listener(client: TelegramClient, config: Config) -> None:
    """
    Фоновый режим:
    - Официальный Telegram-бот (токен в TELEGRAM_BOT_TOKEN) принимает все команды, вызовы меню и отправляет ответы.
    - Пользовательский аккаунт работает исключительно в скрытом режиме сбора данных (MTProto мост).
    - Оповещения в канал сводок отправляются строго от имени бота.
    """
    # Инициализация официального Telegram-бота
    bot_client = None
    bot_me = None
    if config.telegram_bot_token:
        try:
            bot_client = TelegramClient("digest_bot_session", config.telegram_api_id, config.telegram_api_hash)
            await bot_client.start(bot_token=config.telegram_bot_token)
            bot_me = await bot_client.get_me()
            logger.info("🤖 Официальный Telegram-бот успешно подключен: @%s (ID: %s)", bot_me.username, bot_me.id)

            # Синхронизируем выпадающее меню команд в Telegram
            try:
                from telethon.tl.functions.bots import SetBotCommandsRequest
                from telethon.tl.types import BotCommand, BotCommandScopeDefault
                await bot_client(SetBotCommandsRequest(
                    scope=BotCommandScopeDefault(),
                    lang_code="",
                    commands=[BotCommand(command=c, description=d) for c, d in BOT_MENU_COMMANDS],
                ))
                logger.info("✅ Команды официального бота успешно зарегистрированы в Telegram")
            except Exception as cmd_err:
                logger.warning("Не удалось обновить меню команд бота в Telegram: %s", cmd_err)
        except Exception as err:
            logger.error("Не удалось запустить официального бота: %s", err)
            bot_client = None

    active_poster = bot_client if bot_client else client

    logger.info("=" * 60)
    logger.info("🎧 Режим слушателя активен!")
    if bot_client:
        logger.info("🤖 Публикации и ответы: строго от @%s", bot_me.username)
        logger.info("🤫 Личный аккаунт: беззвучный мост данных (только чтение чатов)")
    else:
        logger.info("⚠️ Бот не подключен, активен резервный режим")
    logger.info("Целевой чат публикации: %s", config.output_chat_identifier)
    logger.info("=" * 60)

    me_entity = await client.get_me()
    my_id = me_entity.id
    dest_chat_ids = {my_id, "me"}
    if config.output_chat_identifier != "me":
        try:
            dest_ent = await client.get_entity(config.output_chat_identifier)
            if hasattr(dest_ent, "id"):
                dest_chat_ids.add(dest_ent.id)
                dest_chat_ids.add(-dest_ent.id)
                dest_chat_ids.add(int(f"-100{dest_ent.id}"))
            logger.info("Канал публикации: %s (ID: %s)", getattr(dest_ent, "title", ""), dest_ent.id if hasattr(dest_ent, "id") else "")
        except Exception as err:
            logger.warning("Ошибка определения чата %s: %s", config.output_chat_identifier, err)

    # Уведомления владельцу в личку (через бота; без бота — в «Избранное» userbot)
    last_notice: Dict[str, float] = {}

    async def notify_owner(key: str, text: str, cooldown: int = OWNER_NOTICE_COOLDOWN) -> None:
        now_m = time.monotonic()
        last = last_notice.get(key)
        if cooldown and last is not None and now_m - last < cooldown:
            return
        last_notice[key] = now_m
        try:
            if bot_client:
                await bot_client.send_message(my_id, text)
            else:
                await client.send_message("me", text)
        except Exception as e:
            logger.warning("Не удалось отправить уведомление владельцу (%s): %s", key, e)

    engine = get_engine()
    engine.notify = notify_owner
    store = dl.DeadlineStore()

    # Контроль доступа: команды выполняются только для владельца и участников учебных чатов
    access = AccessControl(
        data_client=client,
        member_chats=[c for c in config.target_chats if chat_kind(c) in ("student", "comse")],
        owner_ids={my_id} | config.owner_ids,
        extra_allowed_ids=config.allowed_user_ids,
    )
    if await access.refresh_members():
        logger.info("🔒 Доступ к боту: владелец + %d участников учебных чатов", access.member_count)
    else:
        logger.warning(
            "🔒 Не удалось получить участников ни одного учебного чата: "
            "бот отвечает только владельцу и людям из ALLOWED_USER_IDS."
        )
    channel_hint = (
        f" Сводки можно читать в канале {config.output_chat_identifier}."
        if isinstance(config.output_chat_identifier, str) and config.output_chat_identifier.startswith("@")
        else ""
    )
    access_denied_text = (
        "⛔ Этот бот отвечает только участникам учебных чатов курса."
        + channel_hint
    )

    # Фоновые задачи: дедлайны, утренний пуш, Google Sheets, напоминания
    asyncio.create_task(schedule_watcher_loop(
        active_poster, config.output_chat_identifier, client, config, store, notify_owner,
    ))

    # Слушатель срочных объявлений из COMSE-2026 на клиентском аккаунте (userbot)
    @client.on(events.NewMessage())
    async def urgent_comse_listener(event: events.NewMessage.Event):
        try:
            chat_id_str = str(event.chat_id)
            if chat_id_str not in COMSE_CHAT_IDS and chat_id_str.lstrip("-") not in [c.lstrip("-") for c in COMSE_CHAT_IDS]:
                return

            text = (event.raw_text or "").strip()
            if not text:
                return

            sender = await event.get_sender()
            sender_username = (getattr(sender, "username", "") or "").lower()
            sender_name = "Участник"
            if isinstance(sender, User):
                sender_name = f"{sender.first_name or ''} {sender.last_name or ''}".strip() or sender_username or f"User_{sender.id}"

            is_curator = "azhar" in sender_username or "azhar" in sender_name.lower() or "куратор" in sender_name.lower()

            urgent_keywords = [
                "отмен", "перенос", "кабинет", "аудитор", "срочно", "дедлайн", "внимание",
                "пара онлайн", "пары не будет", "не учимся", "дистант", "зум", "zoom", "meet"
            ]
            text_lower = text.lower()
            has_urgent_keyword = any(kw in text_lower for kw in urgent_keywords)

            if is_curator or has_urgent_keyword:
                logger.info("🚨 Обнаружено срочное сообщение в COMSE-2026 от %s: %s", sender_name, text[:60])
                chat_entity = await event.get_chat()
                msg_link = build_message_link(chat_entity, event.chat_id, event.id)
                prefix_icon = "🚨 **СРОЧНОЕ ОБЪЯВЛЕНИЕ ИЗ COMSE-2026**" if is_curator else "📢 **ВАЖНОЕ СООБЩЕНИЕ ИЗ COMSE-2026**"
                alert_text = (
                    f"{prefix_icon}\n"
                    f"{DIVIDER_HEAVY}\n"
                    f"👤 **От:** {sender_name}\n"
                    f"💬 {text}\n\n"
                    f"🔗 [Открыть в чате группы]({msg_link})"
                )
                await TelegramDispatcher.send_digest(active_poster, alert_text, config.output_chat_identifier)
        except Exception as alert_err:
            logger.error("Ошибка в urgent_comse_listener: %s", alert_err)

    lock = asyncio.Lock()

    def make_buttons(responder_client: TelegramClient, rows: List[List[Tuple[str, str]]]) -> Any:
        """Инлайн-кнопки (только у официального бота). Нажатие выполняет команду из второго элемента."""
        if not bot_client or responder_client is not bot_client:
            return None
        return [[Button.inline(title, f"c:{cmd}".encode("utf-8")[:64]) for title, cmd in row] for row in rows]

    async def safe_edit(msg: Any, text: str, buttons: Any = None) -> None:
        try:
            if buttons:
                await msg.edit(text, buttons=buttons)
            else:
                await msg.edit(text)
        except Exception as e:
            logger.warning("Не удалось обновить статусное сообщение: %s", e)

    def stats_text() -> str:
        snap = engine.quota.snapshot()
        lines = [f"📊 **СТАТИСТИКА БОТА** (сутки квоты Google: {snap['day']})\n"]
        lines.append("🧠 **Запросы к Gemini (успешно / ошибки):**")
        seen = []
        for m in engine.text_models + engine.voice_models + list(snap["models"]):
            if m in seen:
                continue
            seen.append(m)
            st = snap["models"].get(m, {"ok": 0, "fail": 0})
            mark = " ⛔ лимит исчерпан" if m in snap["exhausted"] else ""
            lines.append(f"• `{m}`: {st['ok']} / {st['fail']}{mark}")
        lines.append(f"\n♻️ Ответов из кэша (без расхода квоты): {snap['cache_hits']}")
        users = sorted(snap["users"].items(), key=lambda kv: kv[1], reverse=True)
        lines.append(f"👥 Пользователей с запросами к ИИ: {len(users)} (лимит {config.user_daily_ai_limit or '∞'} в сутки)")
        for uid, n in users[:5]:
            lines.append(f"   • `{uid}` — {n}")
        active = store.active(bishkek_now())
        last = datetime.fromisoformat(store.last_run).strftime("%d.%m %H:%M") if store.last_run else "ещё не было"
        lines.append(f"\n📚 Активных дедлайнов: {len(active)} (последний сбор: {last})")
        lines.append(f"🔒 Участников с доступом: {access.member_count}")
        return "\n".join(lines)

    async def execute_command(
        event: Any,
        data_client: TelegramClient,
        responder_client: TelegramClient,
        trusted: bool = False,
    ) -> None:
        """trusted=True — вызов из собственных чатов владельца (резервный режим без бота)."""
        if getattr(event, "out", False):
            return

        text = (event.raw_text or "").strip()
        if not text:
            return

        raw_lower = text.lower().strip()
        # Очищаем суффикс бота в группах (например, /today@my_bot -> /today)
        raw_lower = re.sub(r"@[a-zA-Z0-9_]+bot\b", "", raw_lower).strip()

        # Полностью игнорируем любые устаревшие команды через точку
        if raw_lower.startswith("."):
            return

        is_private = bool(getattr(event, "is_private", False))

        # В группах слушаем СТРОГО слэш-команды (/), чтобы бот не встревал в разговоры людей
        if not is_private and not raw_lower.startswith("/"):
            return

        # ПРОВЕРКА ДОСТУПА: посторонним не отвечаем (отказ — не чаще раза в час на человека).
        # Группа заметок — личное пространство владельца, там действуют права владельца.
        sender_id = getattr(event, "sender_id", None)
        # В чате публикаций админ пишет анонимно (от имени чата): отправителя нет или он равен самому чату.
        # Писать так может только админ — считаем это владельцем. Обычные участники проходят обычную проверку.
        anonymous_admin_in_output = (
            event.chat_id in dest_chat_ids and (sender_id is None or sender_id in dest_chat_ids)
        )
        owner_level = (
            trusted or str(event.chat_id) in NOTES_CHAT_IDS or access.is_owner(sender_id) or anonymous_admin_in_output
        )
        if not owner_level and not await access.is_allowed(sender_id):
            logger.info("⛔ Отказ в доступе: пользователь %s, чат %s, команда '%s'", sender_id, event.chat_id, text[:40])
            if access.should_notify_denied(sender_id):
                await event.reply(access_denied_text)
            return

        def ai_allowed() -> bool:
            """Учитывает запрос к ИИ в дневном лимите пользователя (владельцу — без лимита)."""
            if owner_level:
                return True
            return engine.quota.try_consume_user(sender_id or 0, config.user_daily_ai_limit)

        limit_text = (
            f"⏳ Ваш лимит запросов к ИИ на сегодня исчерпан ({config.user_daily_ai_limit} в сутки). "
            f"Мгновенные команды работают без ограничений: /now, /today, /hw, /exams.{channel_hint}"
        )

        def triggers(slash: List[str], private_words: List[str]) -> List[str]:
            return slash + (private_words if is_private else [])

        # 0. ГАЙД / РУКОВОДСТВО ПОЛЬЗОВАТЕЛЯ (/guide, гайд)
        if raw_lower in ["/guide", "/гайд"] or (is_private and raw_lower in ["guide", "гайд"]):
            await event.reply(get_guide_text())
            return

        # 0.1 ПАМЯТКА ПО ПОСТФИКСАМ
        if raw_lower in ["/postfix", "/постфиксы", "/постфикс", "/памятка", "/memo"] or (is_private and raw_lower in ["постфиксы", "постфикс", "памятка", "postfix"]):
            await event.reply(get_postfix_memo())
            return

        # 1. ПОМОЩЬ / МЕНЮ ВСЕХ КОМАНД
        if raw_lower in triggers(["/help", "/start", "/menu", "/команды"], ["помощь", "команды", "меню", "help", "?"]):
            await event.reply(get_all_commands_menu())
            return

        # 1.1 СТАТИСТИКА (только владелец)
        if raw_lower in ["/stats", "/статистика"]:
            if not owner_level:
                await event.reply("🔒 Статистика доступна только владельцу бота.")
                return
            await event.reply(stats_text())
            return

        # 2. СИНХРОНИЗАЦИЯ РАСПИСАНИЯ
        if raw_lower in triggers(["/sync", "/обновить", "/синхронизация", "/update"], ["sync", "обновить", "синхронизация", "update"]):
            status_msg = await event.reply("🔄 Проверяю обновления в Google Sheets...")
            loop = asyncio.get_running_loop()
            changed, report = await loop.run_in_executor(None, sync_schedule_data)
            await safe_edit(status_msg, f"✅ {report}" if changed else f"ℹ️ {report}")
            return

        # 2.1 УТРЕННИЙ БРИФИНГ (/morning) — из базы дедлайнов, без запроса к Gemini
        if _first_arg(raw_lower, triggers(["/morning", "/утро", "/брифинг"], ["morning", "утро", "брифинг"])) is not None:
            try:
                await send_morning_push(responder_client, config, event.chat_id, store)
            except Exception as m_err:
                logger.error("Ошибка при ручном вызове утреннего брифинга: %s", m_err, exc_info=True)
                await event.reply(user_error_text(m_err))
            return

        # 2.2 КАКАЯ ПАРА СЕЙЧАС (/now, /now a)
        now_arg = _first_arg(raw_lower, triggers(["/now", "/сейчас", "/пара"], ["сейчас", "now", "какая пара", "где пара"]))
        if now_arg is not None:
            now_group, leftover = extract_group(now_arg)
            if not leftover:
                suffix = " a" if now_group == "A" else ""
                await event.reply(
                    get_now_text(bishkek_now(), now_group),
                    **({"buttons": b} if (b := make_buttons(responder_client, [[("📅 Сегодня", f"/today{suffix}"), ("➡️ Завтра", f"/tomorrow{suffix}")]])) else {}),
                )
                return

        # 3. РАСПИСАНИЕ И ЗВОНКИ (Универсальный парсер: /today, /tomorrow, пары пятница, пары 09.10, пары а, пары b и т.д.)
        is_sched_query = False
        if raw_lower.startswith(("/today", "/tomorrow", "/пары", "/сегодня", "/завтра", "/расписание")):
            is_sched_query = True
        elif is_private and (any(raw_lower.startswith(w) for w in ["пары", "сегодня", "завтра", "расписание", "today", "tomorrow"]) or raw_lower in WEEKDAY_SCHEDULE_MAP):
            is_sched_query = True

        if is_sched_query:
            weekday_idx, sched_label, target_grp = parse_schedule_query(raw_lower, ref_dt=bishkek_now())
            if weekday_idx is not None:
                day_name, sched_text = get_schedule_for_day(weekday_idx, group=target_grp)
                group_tag = f"[COMSE-26{target_grp}]"
                header_title = (
                    f"{day_name.upper()} {group_tag}" if sched_label in ["сегодня", "завтра", "послезавтра"]
                    else f"{day_name.upper()} ({sched_label}) {group_tag}"
                )
                suffix = " a" if target_grp == "A" else ""
                other = ("🅱️ Группа B", "/today b") if target_grp == "A" else ("🅰️ Группа A", "/today a")
                buttons = make_buttons(responder_client, [
                    [("🕐 Сейчас", f"/now{suffix}"), ("➡️ Завтра", f"/tomorrow{suffix}"), ("⏰ Дедлайны", "/hw")],
                    [other],
                ])
                await TelegramDispatcher.send_digest(
                    responder_client, f"📅 **РАСПИСАНИЕ — {header_title}:**\n\n{sched_text}", event.chat_id, buttons=buttons
                )
                return

        # 3.1 ЭКЗАМЕНЫ: обратный отсчёт (/exams) — из базы дедлайнов
        if raw_lower in triggers(["/exams", "/экзамены", "/мидтермы"], ["экзамены", "мидтермы", "exams"]):
            now = bishkek_now()
            await TelegramDispatcher.send_digest(
                responder_client,
                f"🎓 **КВИЗЫ, МИДТЕРМЫ И ЭКЗАМЕНЫ**\n\n{dl.render_exams(store, now)}",
                event.chat_id,
                buttons=make_buttons(responder_client, [[("⏰ Все дедлайны", "/hw")]]),
            )
            return

        # 3.2 ВОПРОС ПО ПЕРЕПИСКЕ (/ask когда мидтерм по матану?)
        ask_arg = _first_arg(raw_lower, ["/ask", "/спроси", "/вопрос"] + (["спроси", "вопрос"] if is_private else []))
        if ask_arg is None and is_private and not raw_lower.startswith("/") and text.endswith("?") and len(text) > 8:
            ask_arg = raw_lower  # в личке любой вопрос со знаком «?» — это /ask
        if ask_arg is not None:
            question = text[len(text) - len(ask_arg):].strip() if ask_arg else ""
            if not question:
                await event.reply("❓ Напишите вопрос после команды, например:\n`/ask когда мидтерм по матану?`")
                return
            if lock.locked():
                await event.reply("⏳ Запрос уже обрабатывается, пожалуйста, подождите минутку...")
                return
            if not ai_allowed():
                await event.reply(limit_text)
                return
            async with lock:
                status_msg = await event.reply(f"🔎 Ищу ответ в переписке за {ASK_LOOKBACK_DAYS} дней...")
                try:
                    now = bishkek_now()
                    kinds = {"student", "comse", "hw", "subject"} | ({"notes"} if owner_level else set())
                    chats = [c for c in config.target_chats if chat_kind(c) in kinds]
                    messages, _, _ = await TelegramCollector(data_client, chats).collect_messages(
                        limit=config.target_limit, start_dt=now - timedelta(days=ASK_LOOKBACK_DAYS), end_dt=now, max_photos=0,
                    )
                    deadlines_text = "\n".join(
                        f"- {it['subject']}: {it['title']} — срок {it['due'][:16].replace('T', ' ')}"
                        for it in store.active(now, horizon_days=60)
                    )
                    answer = await GeminiSummarizer().answer_question(
                        question, messages, deadlines_text, f"последние {ASK_LOOKBACK_DAYS} дней"
                    )
                    await TelegramDispatcher.send_digest(
                        responder_client, f"❓ **{question}**\n\n{sanitize_telegram_markdown(answer)}", event.chat_id
                    )
                    await safe_edit(status_msg, "✅ Ответ ниже.")
                except Exception as err:
                    logger.error("Ошибка /ask: %s", err, exc_info=True)
                    await notify_owner("ask", f"⚠️ Ошибка /ask: {err}")
                    await safe_edit(status_msg, user_error_text(err))
            return

        # 3.3 ЧТО Я ПРОПУСТИЛ (/missed 3) — сводка за N дней + дедлайны вперёд
        missed_arg = _first_arg(raw_lower, ["/missed", "/пропустил", "/чтопропустил"] + (["что я пропустил", "пропустил"] if is_private else []))
        if missed_arg is not None:
            m_days = re.search(r"\d+", missed_arg or "")
            n_days = min(max(int(m_days.group()) if m_days else 3, 1), 14)
            if lock.locked():
                await event.reply("⏳ Запрос уже обрабатывается, пожалуйста, подождите минутку...")
                return
            if not ai_allowed():
                await event.reply(limit_text)
                return
            async with lock:
                status_msg = await event.reply(f"⏳ Собираю, что произошло за {n_days} дн. ...")
                try:
                    await process_digest(
                        data_client, config, period_query=f"за {n_days} дней",
                        destination_override=event.chat_id, send_client=responder_client,
                    )
                    now = bishkek_now()
                    upcoming = dl.render_list(store.active(now, horizon_days=7), now,
                                              "ℹ️ На ближайшую неделю дедлайнов не зафиксировано.", with_calendar=False)
                    await TelegramDispatcher.send_digest(
                        responder_client, f"⏰ **А ВПЕРЕДИ (7 ДНЕЙ):**\n\n{upcoming}", event.chat_id
                    )
                    await safe_edit(status_msg, f"✅ Готово: всё важное за {n_days} дн. ниже.")
                except Exception as err:
                    logger.error("Ошибка /missed: %s", err, exc_info=True)
                    await notify_owner("missed", f"⚠️ Ошибка /missed: {err}")
                    await safe_edit(status_msg, user_error_text(err))
            return

        # 4. ДЗ / ДЕДЛАЙНЫ (/hw — из базы мгновенно; /hw обновить; /hw <период> — сводка Gemini за период)
        hw_triggers = triggers(
            ["/hw", "/deadlines", "/дедлайны", "/календарь", "/дз", "/домашка"],
            ["дз", "hw", "дедлайны", "календарь", "домашка", "лабы"],
        )
        hw_arg = _first_arg(raw_lower, hw_triggers)
        hw_buttons = make_buttons(responder_client, [
            [("🔄 Обновить сейчас", "/hw обновить"), ("🎓 Экзамены", "/exams")],
            [("📜 Задания за неделю", "/hw за неделю")],
        ])
        if hw_arg is not None and hw_arg in ("", "новые", "new"):
            await TelegramDispatcher.send_digest(responder_client, render_deadlines_message(store), event.chat_id, buttons=hw_buttons)
            return
        rescan = hw_arg is not None and hw_arg.split(" ")[0] in ("перепроверить", "rescan")
        if rescan and not owner_level:
            await event.reply("🔒 `/hw перепроверить` доступна только владельцу бота. Для обновления списка: `/hw обновить`.")
            return
        if hw_arg in ("обновить", "update", "refresh") or rescan:
            rescan_days = None
            if rescan:
                m_days = re.search(r"\d+", hw_arg)
                rescan_days = min(max(int(m_days.group()) if m_days else 3, 1), 14)
            if lock.locked():
                await event.reply("⏳ Запрос уже обрабатывается, пожалуйста, подождите минутку...")
                return
            if not ai_allowed():
                await event.reply(limit_text)
                return
            async with lock:
                status_msg = await event.reply(
                    f"🔄 Перечитываю чаты ДЗ, чаты предметов, заметки и COMSE за {rescan_days} дн. заново..."
                    if rescan_days else
                    "🔄 Проверяю новые сообщения в чатах ДЗ, чатах предметов, заметках и COMSE..."
                )
                try:
                    counts = await run_deadline_extraction(data_client, config, store, rescan_days=rescan_days)
                    summary = (
                        f"✅ Обновлено: новых {counts['added']}, изменено {counts['updated']}, отменено {counts['cancelled']}."
                        if counts.get("messages") else "ℹ️ Новых сообщений нет — список актуален."
                    )
                    await safe_edit(status_msg, summary)
                    await TelegramDispatcher.send_digest(responder_client, render_deadlines_message(store), event.chat_id, buttons=hw_buttons)
                except Exception as err:
                    logger.error("Ошибка обновления дедлайнов: %s", err, exc_info=True)
                    await notify_owner("extraction", f"⚠️ Ошибка ручного обновления дедлайнов: {err}")
                    await safe_edit(status_msg, user_error_text(err))
            return
        is_hw = hw_arg is not None

        # 5. ИНФО / ДАЙДЖЕСТ (/digest или в ЛС: инфо, че там, сводка)
        info_sources = {
            "/digest": None, "/сводка": None, "/саммари": None,
            "/chat": "student", "/студчат": "student",
            "/comse": "comse", "/комсе": "comse",
            "/notes": "notes", "/заметки": "notes",
        }
        if is_private:
            info_sources.update({
                "инфо": None, "digest": None, "сводка": None, "саммари": None, "че там": None, "дайджест": None,
                "студчат": "student", "chat": "student",
                "comse": "comse", "комсе": "comse",
                "заметки": "notes", "notes": "notes",
            })
        info_triggers = list(info_sources.keys())
        is_info = any(raw_lower == i or raw_lower.startswith(i + " ") for i in info_triggers)

        # 6. КАРТОЧКА ПРЕДМЕТА (/matan, /java или в ЛС: матан, java) с поддержкой постфиксов (вчера, 20.09...)
        if not is_hw and not is_info:
            s_key, s_data, period_postfix, subj_suggestions = find_subject_and_postfix(raw_lower)
            if s_data:
                if lock.locked():
                    await event.reply("⏳ Запрос уже обрабатывается, пожалуйста, подождите минутку...")
                    return
                if not ai_allowed():
                    await event.reply(limit_text)
                    return

                async with lock:
                    status_period = f" ({period_postfix})" if period_postfix else ""
                    status_msg = await event.reply(f"🔍 Собираю информацию по предмету **{s_data['title']}**{status_period}...")
                    try:
                        await process_subject_digest(
                            data_client, config, s_key, s_data,
                            destination_override=event.chat_id,
                            send_client=responder_client,
                            period_query=period_postfix,
                        )
                        await safe_edit(status_msg, f"✅ Карточка **{s_data['title']}** опубликована ниже!")
                    except Exception as err:
                        logger.error("Ошибка при сборе предмета '%s': %s", s_key, err, exc_info=True)
                        await notify_owner("subject", f"⚠️ Ошибка карточки {s_key}: {err}")
                        await safe_edit(status_msg, user_error_text(err))
                return

            # Если команда начинается со слэша или введена неизвестная команда: умное догадывание
            suggestions = guess_command(raw_lower)
            if suggestions:
                sug_str = ", ".join(f"`{s}`" for s in suggestions)
                await event.reply(f"❓ Команда не распознана. Возможно, вы имели в виду: {sug_str}?\n\nИспользуйте `/help` для просмотра списка всех команд.")
                return
            elif raw_lower.startswith("/"):
                await event.reply(
                    "❓ Неизвестная команда. Используйте `/help` для просмотра списка всех команд:\n\n"
                    + get_all_commands_menu()
                )
                return
            else:
                return

        # 7. ОБРАБОТКА ДЗ ЗА ПЕРИОД И ДАЙДЖЕСТА С ПОСТФИКСАМИ
        query = None
        digest_source = None
        check_list = hw_triggers if is_hw else info_triggers
        for trig in check_list:
            if raw_lower == trig:
                query = None
                digest_source = "hw" if is_hw else info_sources.get(trig)
                break
            elif raw_lower.startswith(trig + " "):
                query = text[len(trig):].strip()
                digest_source = "hw" if is_hw else info_sources.get(trig)
                break

        # Личные заметки — только владельцу (или внутри самой группы заметок)
        if digest_source == "notes" and not owner_level:
            await event.reply("🔒 Команда /notes показывает личные заметки и доступна только владельцу бота.")
            return

        if lock.locked():
            await event.reply("⏳ Запрос уже обрабатывается, пожалуйста, подождите минутку...")
            return
        if not ai_allowed():
            await event.reply(limit_text)
            return

        async with lock:
            mode_name = "ДЗ за период" if is_hw else "Инфо-сводка"
            logger.info("Обработка команды: '%s' (режим: %s, период: %s)", text, mode_name, query or "новые")

            status_text = (
                "⏳ Собираю домашние задания из чатов ДЗ, чатов предметов, заметок и COMSE-26..." if is_hw
                else ("⏳ Собираю ваши заметки и материалы..." if digest_source == "notes"
                      else ("⏳ Собираю сводку только студенческого чата..." if digest_source == "student"
                            else ("⏳ Собираю официальные объявления только COMSE-2026..." if digest_source == "comse"
                                  else "⏳ Собираю общую сводку по всем чатам...")))
            )
            status_msg = await event.reply(status_text)

            try:
                label, ok = await process_digest(
                    data_client,
                    config,
                    period_query=query,
                    destination_override=event.chat_id,
                    only_homework=is_hw,
                    send_client=responder_client,
                    source=digest_source,
                    user_id=None if trusted else sender_id,
                )
                src_cmd = "/hw" if is_hw else (f"/{digest_source}" if digest_source else "/digest")
                buttons = make_buttons(responder_client, [
                    [("📅 Вчера", f"{src_cmd} вчера"), ("🗓 За неделю", f"{src_cmd} за неделю")],
                    [("⏰ Дедлайны", "/hw"), ("🕐 Пара сейчас", "/now")],
                ])
                if ok:
                    success_text = "✅ Готово! Список заданий опубликован ниже." if is_hw else f"✅ Готово! Сводка ({label}) опубликована ниже."
                    success_text += "\n💡 Другие периоды — кнопками ниже или через /postfix"
                    await safe_edit(status_msg, success_text, buttons)
                else:
                    await safe_edit(status_msg, f"ℹ️ Проверено ({label}): ничего нового не найдено.", buttons)
            except Exception as err:
                logger.error("Ошибка при обработке команды '%s': %s", text, err, exc_info=True)
                await notify_owner("digest", f"⚠️ Ошибка команды «{text[:40]}»: {err}")
                await safe_edit(status_msg, user_error_text(err))

    async def run_safely(event: Any, **kwargs: Any) -> None:
        try:
            await execute_command(event, **kwargs)
        except Exception as e:
            logger.error("Необработанная ошибка в обработчике команд: %s", e, exc_info=True)
            await notify_owner("handler", f"⚠️ Необработанная ошибка в обработчике команд: {e}")

    # Регистрация слушателей:
    # Если бот активен — команды слушает и отвечает ТОЛЬКО бот. Личный аккаунт молчит.
    if bot_client:
        @bot_client.on(events.NewMessage())
        async def bot_handler(event: events.NewMessage.Event):
            # В группе заметок:
            if str(event.chat_id) in NOTES_CHAT_IDS:
                raw_text = (event.raw_text or "").strip()
                # Если сообщение начинается со слэша (/), это команда — исполняем её!
                if raw_text.startswith("/"):
                    await run_safely(event, data_client=client, responder_client=bot_client)
                    return

                # Если это заметка (текст, файл, фото, пересылка) — подтверждаем реакцией 👍
                if event.out or not (event.raw_text or event.photo or event.media):
                    return
                try:
                    from telethon.tl.functions.messages import SendReactionRequest
                    from telethon.tl.types import ReactionEmoji
                    await bot_client(SendReactionRequest(
                        peer=await event.get_input_chat(),
                        msg_id=event.id,
                        reaction=[ReactionEmoji(emoticon="👍")],
                    ))
                except Exception as react_err:
                    logger.warning("Не удалось поставить реакцию на заметку: %s", react_err)

                # Голосовая заметка — сразу расшифровываем и отвечаем текстом
                if voice_media_info(event.message):
                    try:
                        voice_text = await transcribe_voice(bot_client, event.message)
                        if voice_text:
                            await event.reply(f"{VOICE_PREFIX}:\n{voice_text}")
                        elif voice_text == "":
                            await event.reply(f"{VOICE_PREFIX}: речь не распознана.")
                        else:
                            await event.reply(f"{VOICE_PREFIX}: не удалось расшифровать (слишком длинное или ошибка Gemini).")
                    except Exception as v_err:
                        logger.warning("Ошибка расшифровки голосовой заметки: %s", v_err)
                return

            await run_safely(event, data_client=client, responder_client=bot_client)

        @bot_client.on(events.CallbackQuery())
        async def button_handler(event: events.CallbackQuery.Event):
            data = (event.data or b"").decode("utf-8", errors="ignore")
            try:
                await event.answer()
            except Exception:
                pass
            if not data.startswith("c:"):
                return
            await run_safely(ButtonCommandEvent(event, data[2:]), data_client=client, responder_client=bot_client)

        logger.info("🤖 Слушатель событий привязан к @%s. Личный аккаунт отключен от отправки ответов.", bot_me.username)
    else:
        # Резервный режим (только если токен бота не настроен)
        @client.on(events.NewMessage())
        async def fallback_user_handler(event: events.NewMessage.Event):
            if event.chat_id not in dest_chat_ids and event.chat_id != my_id:
                return
            await run_safely(event, data_client=client, responder_client=client, trusted=True)

    await notify_owner(
        "startup",
        f"✅ Бот запущен ({bishkek_now().strftime('%d.%m %H:%M')}).\n"
        f"🧠 Модели: {' → '.join(engine.text_models)}\n"
        f"📚 Дедлайнов в базе: {len(store.active(bishkek_now()))} • 🔒 Участников с доступом: {access.member_count}\n"
        f"Статистика: /stats",
        cooldown=0,
    )

    if bot_client:
        await asyncio.gather(
            client.run_until_disconnected(),
            bot_client.run_until_disconnected(),
        )
    else:
        await client.run_until_disconnected()


# ==============================================================================
# 8. Точка входа (CLI)
# ==============================================================================
async def main() -> None:
    parser = argparse.ArgumentParser(description="Автономный Telegram-дайджест с Gemini V2.1")
    parser.add_argument(
        "-p", "--period",
        type=str,
        default=None,
        help="Период анализа: '21.09', '02.10', 'за прошлую неделю', 'вчера', 'сегодня'. Если не указан — инкрементальный сбор!"
    )
    parser.add_argument(
        "-l", "--listen",
        action="store_true",
        help="Запустить интерактивный фоновый режим (слушать команды из Избранного)"
    )
    parser.add_argument(
        "--hw", "--homework",
        action="store_true",
        help="Собрать только домашние задания и дедлайны"
    )
    parser.add_argument(
        "--to",
        type=str,
        default=None,
        help="Переопределить целевой канал (по умолчанию OUTPUT_CHAT_IDENTIFIER)"
    )
    parser.add_argument(
        "--all",
        action="store_true",
        help="Собрать последние N сообщений без учета сохраненного состояния"
    )
    parser.add_argument(
        "--reset",
        action="store_true",
        help="Сбросить сохраненное инкрементальное состояние"
    )

    args = parser.parse_args()
    config = Config.load()
    init_engine(config)

    if args.reset:
        StateManager.reset(config.target_chat_identifier)
        print("✅ Сохраненный курсор сообщений успешно сброшен.")
        return

    client = TelegramClient(
        config.telegram_session_name,
        config.telegram_api_id,
        config.telegram_api_hash,
    )

    async with client:
        if not await client.is_user_authorized():
            logger.info("Пользователь не авторизован. Запустите login_qr.py!")
            await client.start()

        me = await client.get_me()
        user_name = f"{me.first_name or ''} {me.last_name or ''}".strip() or me.username or str(me.id)
        logger.info("Авторизован как: %s (@%s)", user_name, me.username or "нет")

        if args.listen:
            await run_listener(client, config)
        else:
            dest_override = args.to or config.output_chat_identifier
            bot_client = None
            if config.telegram_bot_token:
                try:
                    bot_client = TelegramClient("digest_bot_session", config.telegram_api_id, config.telegram_api_hash)
                    await bot_client.start(bot_token=config.telegram_bot_token)
                except Exception as err:
                    logger.warning("Не удалось запустить бота для CLI-отправки: %s", err)
                    bot_client = None

            try:
                await process_digest(
                    client,
                    config,
                    period_query=args.period,
                    destination_override=dest_override,
                    force_all=args.all,
                    only_homework=args.hw,
                    send_client=bot_client or client,
                )
            finally:
                if bot_client:
                    await bot_client.disconnect()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logger.info("Работа прервана пользователем.")
    except Exception as exc:
        logger.critical("Фатальная ошибка: %s", exc, exc_info=True)
        sys.exit(1)
