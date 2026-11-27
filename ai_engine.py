"""
Единая точка обращения к Gemini.

Что делает:
  - один список моделей вместо трёх разных копий в коде (настраивается через .env);
  - перебор запасных моделей: сначала сильная Flash, затем более дешёвые;
  - учёт квоты: сколько запросов ушло в каждую модель за сутки Google (сброс в полночь
    по тихоокеанскому времени); модель с исчерпанным дневным лимитом до сброса пропускается;
  - кэш ответов: одинаковый запрос в течение нескольких часов не тратит квоту повторно;
  - бюджет токенов: слишком длинная выгрузка обрезается до новых сообщений, чтобы не
    упереться в лимит 250 тысяч токенов в минуту на бесплатном тарифе;
  - уведомления владельцу, когда квота кончилась или все модели отказали.

Модуль не импортирует google.genai на верхнем уровне: вызов модели передаётся снаружи,
поэтому логику можно проверять тестами без сети.
"""

import asyncio
import hashlib
import logging
import os
import time
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Dict, List, Optional, Sequence, Tuple

from timeutil import atomic_write_json, next_pacific_midnight, pacific_day, read_json, to_bishkek

logger = logging.getLogger("AIEngine")

DEFAULT_TEXT_MODELS = ["gemini-3.8-flash", "gemini-3.6-flash", "gemini-3.5-flash-lite"]
DEFAULT_VOICE_MODELS = ["gemini-3.5-flash-lite", "gemini-3.8-flash"]
DEFAULT_THINKING_LEVEL = "low"

# Бесплатный тариф: 250K токенов в минуту на модель. Оставляем запас на промпт и ответ.
DEFAULT_MAX_INPUT_TOKENS = 150_000
PHOTO_TOKEN_ESTIMATE = 1_100
# Сколько ждать ответа одной модели. Если не ответила — сразу пробуем следующую (без повтора),
# чтобы зависшая перегруженная модель не держала команду по 6 минут.
REQUEST_TIMEOUT_SECONDS = 120
MINUTE_COOLDOWN_SECONDS = 65

USAGE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "usage_stats.json")


class AllModelsFailed(Exception):
    """Ни одна модель из цепочки не ответила."""


def parse_model_list(raw: Optional[str], default: Sequence[str]) -> List[str]:
    models: List[str] = []
    for part in (raw or "").split(","):
        part = part.strip()
        if part and part not in models:
            models.append(part)
    return models or list(default)


def estimate_tokens(text: str) -> int:
    """Грубая оценка числа токенов. Кириллица дороже латиницы, поэтому делим с запасом."""
    return len(text) // 3 + 1


def trim_to_budget(lines: List[str], max_tokens: int, reserved: int = 0) -> Tuple[List[str], int]:
    """
    Оставляет самые новые строки (список идёт от старых к новым), пока они влезают в бюджет.
    Возвращает (оставленные строки, сколько старых строк отброшено).
    """
    budget = max_tokens - reserved
    kept: List[str] = []
    used = 0
    for line in reversed(lines):
        cost = estimate_tokens(line) + 1
        if used + cost > budget:
            break
        kept.append(line)
        used += cost
    kept.reverse()
    return kept, len(lines) - len(kept)


def classify_error(err: Exception) -> str:
    """
    Тип ошибки Gemini:
      'daily'     — исчерпан дневной лимит (ждать сброса);
      'minute'    — превышен поминутный лимит (переключиться на другую модель);
      'transient' — временная перегрузка, 503 (повторить один раз);
      'timeout'   — модель не ответила за отведённое время (сразу следующая модель, без повтора);
      'thinking'  — модель не поддерживает настройку размышлений (повторить без неё);
      'fatal'     — модель недоступна или запрос неверен (следующая модель).
    """
    if isinstance(err, asyncio.TimeoutError):
        return "timeout"
    text = str(err)
    low = text.lower()
    if "429" in text or "resource_exhausted" in low or "quota" in low:
        if "perday" in low or "per day" in low or "per_day" in low or "requestsperday" in low:
            return "daily"
        return "minute"
    if "thinking" in low and ("400" in text or "invalid" in low or "not supported" in low):
        return "thinking"
    if any(s in low for s in ("503", "500", "unavailable", "high demand", "overloaded", "deadline", "timeout", "internal")):
        return "transient"
    return "fatal"


class QuotaTracker:
    """Счётчики запросов за сутки Google и список моделей, временно исключённых из цепочки."""

    def __init__(self, path: str = USAGE_FILE, clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc)):
        self.path = path
        self._clock = clock
        self._data: Dict[str, Any] = read_json(path, {}) if path else {}
        self._minute_cooldown: Dict[str, float] = {}
        self._ensure_day()

    def _ensure_day(self) -> None:
        today = pacific_day(self._clock())
        if self._data.get("day") != today:
            exhausted = {
                m: until for m, until in (self._data.get("exhausted") or {}).items()
                if until > self._clock().isoformat()
            }
            self._data = {"day": today, "models": {}, "users": {}, "cache_hits": 0, "exhausted": exhausted}

    def _save(self) -> None:
        if not self.path:
            return
        try:
            atomic_write_json(self.path, self._data)
        except Exception as e:
            logger.warning("Не удалось сохранить статистику квоты: %s", e)

    def is_available(self, model: str) -> bool:
        self._ensure_day()
        until = (self._data.get("exhausted") or {}).get(model)
        if until and until > self._clock().isoformat():
            return False
        cooldown = self._minute_cooldown.get(model)
        return not (cooldown and time.monotonic() < cooldown)

    def record(self, model: str, ok: bool) -> None:
        self._ensure_day()
        stats = self._data["models"].setdefault(model, {"ok": 0, "fail": 0})
        stats["ok" if ok else "fail"] += 1
        self._save()

    def mark_exhausted(self, model: str) -> datetime:
        self._ensure_day()
        until = next_pacific_midnight(self._clock())
        self._data.setdefault("exhausted", {})[model] = until.isoformat()
        self._save()
        return until

    def mark_minute_limited(self, model: str) -> None:
        self._minute_cooldown[model] = time.monotonic() + MINUTE_COOLDOWN_SECONDS

    def record_cache_hit(self) -> None:
        self._ensure_day()
        self._data["cache_hits"] = self._data.get("cache_hits", 0) + 1
        self._save()

    # --- лимит запросов к ИИ на одного пользователя в сутки ---
    def user_requests(self, user_id: int) -> int:
        self._ensure_day()
        return int(self._data["users"].get(str(user_id), 0))

    def try_consume_user(self, user_id: int, limit: int) -> bool:
        """Учитывает запрос пользователя. False — дневной лимит пользователя исчерпан."""
        self._ensure_day()
        key = str(user_id)
        used = int(self._data["users"].get(key, 0))
        if limit > 0 and used >= limit:
            return False
        self._data["users"][key] = used + 1
        self._save()
        return True

    def snapshot(self) -> Dict[str, Any]:
        self._ensure_day()
        return {
            "day": self._data["day"],
            "models": dict(self._data["models"]),
            "users": dict(self._data["users"]),
            "cache_hits": self._data.get("cache_hits", 0),
            "exhausted": {
                m: u for m, u in (self._data.get("exhausted") or {}).items() if u > self._clock().isoformat()
            },
        }


class ResponseCache:
    """Кэш ответов Gemini в памяти: одинаковый вход → тот же ответ без нового запроса."""

    def __init__(self, ttl_seconds: int = 6 * 3600, max_items: int = 64, clock: Callable[[], float] = time.monotonic):
        self.ttl = ttl_seconds
        self.max_items = max_items
        self._clock = clock
        self._items: Dict[str, Tuple[float, str]] = {}

    @staticmethod
    def make_key(*parts: Any) -> str:
        h = hashlib.sha256()
        for p in parts:
            h.update(repr(p).encode("utf-8", errors="replace"))
            h.update(b"\x00")
        return h.hexdigest()

    def get(self, key: str) -> Optional[str]:
        item = self._items.get(key)
        if not item:
            return None
        ts, value = item
        if self._clock() - ts > self.ttl:
            self._items.pop(key, None)
            return None
        return value

    def put(self, key: str, value: str) -> None:
        if len(self._items) >= self.max_items:
            oldest = min(self._items, key=lambda k: self._items[k][0])
            self._items.pop(oldest, None)
        self._items[key] = (self._clock(), value)


# Сигнатура вызова модели: (model, contents, system_instruction, json_schema, use_thinking) -> text
ModelCall = Callable[[str, List[Any], Optional[str], Optional[dict], bool], Awaitable[str]]


class GeminiEngine:
    def __init__(
        self,
        call_model: ModelCall,
        text_models: Sequence[str],
        voice_models: Sequence[str],
        quota: QuotaTracker,
        cache: Optional[ResponseCache] = None,
        max_input_tokens: int = DEFAULT_MAX_INPUT_TOKENS,
        notify: Optional[Callable[[str, str], Awaitable[None]]] = None,
        retry_delay: float = 2.0,
    ):
        self._call = call_model
        self.text_models = list(text_models)
        self.voice_models = list(voice_models)
        self.quota = quota
        self.cache = cache or ResponseCache()
        self.max_input_tokens = max_input_tokens
        self.notify = notify
        self.retry_delay = retry_delay
        self._no_thinking: set = set()

    async def _notify(self, key: str, text: str) -> None:
        if self.notify:
            try:
                await self.notify(key, text)
            except Exception as e:
                logger.warning("Не удалось отправить уведомление владельцу: %s", e)

    async def generate(
        self,
        contents: List[Any],
        system_instruction: Optional[str] = None,
        purpose: str = "text",
        json_schema: Optional[dict] = None,
        cache_key: Optional[str] = None,
    ) -> str:
        """Запрос к Gemini с перебором моделей. Бросает AllModelsFailed, если не ответила ни одна."""
        if cache_key:
            cached = self.cache.get(cache_key)
            if cached is not None:
                self.quota.record_cache_hit()
                logger.info("♻️ Ответ взят из кэша (квота не потрачена)")
                return cached

        chain = self.voice_models if purpose == "voice" else self.text_models
        last_error: Optional[Exception] = None
        tried_any = False

        for model in chain:
            if not self.quota.is_available(model):
                logger.info("Модель %s пропущена: лимит исчерпан", model)
                continue
            tried_any = True
            use_thinking = model not in self._no_thinking
            for attempt in (1, 2):
                started = time.monotonic()
                try:
                    text = await asyncio.wait_for(
                        self._call(model, contents, system_instruction, json_schema, use_thinking),
                        timeout=REQUEST_TIMEOUT_SECONDS,
                    )
                    self.quota.record(model, ok=True)
                    logger.info("Gemini %s ответил за %.1f сек (%s)", model, time.monotonic() - started, purpose)
                    if cache_key and text:
                        self.cache.put(cache_key, text)
                    return text or ""
                except Exception as e:
                    last_error = e
                    self.quota.record(model, ok=False)
                    kind = classify_error(e)
                    logger.warning("Gemini %s (попытка %d): %s [%s]", model, attempt, str(e)[:300], kind)
                    if kind == "daily":
                        until = self.quota.mark_exhausted(model)
                        await self._notify(
                            f"daily:{model}",
                            f"⚠️ Дневной лимит модели {model} исчерпан. Бот переключился на запасные модели "
                            f"до сброса квоты ({to_bishkek(until).strftime('%d.%m %H:%M')} по Бишкеку).",
                        )
                        break
                    if kind == "minute":
                        self.quota.mark_minute_limited(model)
                        break
                    if kind == "thinking" and use_thinking:
                        self._no_thinking.add(model)
                        use_thinking = False
                        continue
                    if kind == "transient" and attempt == 1:
                        await asyncio.sleep(self.retry_delay)
                        continue
                    break

        if not tried_any:
            msg = "Все модели Gemini исчерпали дневной лимит"
        else:
            msg = f"Все модели Gemini вернули ошибку: {str(last_error)[:200]}"
        await self._notify("all_failed", f"🛑 {msg}. Сводки временно не работают.")
        raise AllModelsFailed(msg)


def build_genai_caller(api_key: str, thinking_level: str = DEFAULT_THINKING_LEVEL) -> ModelCall:
    """Создаёт функцию вызова модели поверх официального SDK google-genai."""
    from google import genai
    from google.genai import types

    client = genai.Client(api_key=api_key)

    async def call(model: str, contents: List[Any], system_instruction: Optional[str],
                   json_schema: Optional[dict], use_thinking: bool) -> str:
        kwargs: Dict[str, Any] = {}
        if system_instruction:
            kwargs["system_instruction"] = system_instruction
        if json_schema:
            kwargs["response_mime_type"] = "application/json"
            kwargs["response_json_schema"] = json_schema
        if use_thinking and thinking_level:
            kwargs["thinking_config"] = types.ThinkingConfig(thinking_level=thinking_level)
        resp = await client.aio.models.generate_content(
            model=model,
            contents=contents,
            config=types.GenerateContentConfig(**kwargs),
        )
        return resp.text or ""

    return call
