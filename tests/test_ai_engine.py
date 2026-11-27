"""Тесты движка Gemini: перебор моделей, квота, кэш, бюджет токенов. Сеть не нужна."""

import os
import sys
import unittest
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ai_engine import (  # noqa: E402
    AllModelsFailed,
    GeminiEngine,
    QuotaTracker,
    ResponseCache,
    classify_error,
    estimate_tokens,
    parse_model_list,
    trim_to_budget,
)


class FakeModels:
    """Подделка вызова модели: для каждой модели — список ответов/исключений по очереди."""

    def __init__(self, script):
        self.script = {m: list(v) for m, v in script.items()}
        self.calls = []

    async def __call__(self, model, contents, system_instruction, json_schema, use_thinking):
        self.calls.append((model, use_thinking))
        queue = self.script.get(model) or [RuntimeError("404 model not found")]
        item = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(item, Exception):
            raise item
        return item


def make_engine(script, models=("m1", "m2", "m3"), clock=None):
    fake = FakeModels(script)
    quota = QuotaTracker(path="", clock=clock or (lambda: datetime(2026, 11, 21, 12, 0, tzinfo=timezone.utc)))
    notices = []

    async def notify(key, text):
        notices.append((key, text))

    engine = GeminiEngine(fake, list(models), ["v1"], quota, ResponseCache(), notify=notify, retry_delay=0)
    return engine, fake, notices


DAILY = RuntimeError("429 RESOURCE_EXHAUSTED: Quota exceeded for metric generate_content_free_tier_requests, limit: GenerateRequestsPerDayPerProjectPerModel")
MINUTE = RuntimeError("429 RESOURCE_EXHAUSTED: Quota exceeded, GenerateRequestsPerMinutePerProjectPerModel")
OVERLOADED = RuntimeError("503 UNAVAILABLE: The model is overloaded")


class HelpersTests(unittest.TestCase):
    def test_parse_model_list(self):
        self.assertEqual(parse_model_list(" a, b ,a,, c", ["x"]), ["a", "b", "c"])
        self.assertEqual(parse_model_list("", ["x", "y"]), ["x", "y"])
        self.assertEqual(parse_model_list(None, ["x"]), ["x"])

    def test_classify(self):
        self.assertEqual(classify_error(DAILY), "daily")
        self.assertEqual(classify_error(MINUTE), "minute")
        self.assertEqual(classify_error(OVERLOADED), "transient")
        self.assertEqual(classify_error(RuntimeError("400 INVALID_ARGUMENT: thinking_level is not supported")), "thinking")
        self.assertEqual(classify_error(RuntimeError("404 NOT_FOUND")), "fatal")
        import asyncio
        self.assertEqual(classify_error(asyncio.TimeoutError()), "timeout")

    def test_trim_keeps_newest(self):
        lines = [f"msg {i} " + "x" * 30 for i in range(100)]
        per_line = estimate_tokens(lines[0]) + 1
        kept, dropped = trim_to_budget(lines, max_tokens=per_line * 10)
        self.assertEqual(len(kept), 10)
        self.assertEqual(dropped, 90)
        self.assertEqual(kept[-1], lines[-1])
        self.assertEqual(kept[0], lines[90])

    def test_trim_no_drop_when_fits(self):
        kept, dropped = trim_to_budget(["a", "b"], max_tokens=1000)
        self.assertEqual((kept, dropped), (["a", "b"], 0))


class EngineTests(unittest.IsolatedAsyncioTestCase):
    async def test_first_model_answers(self):
        engine, fake, _ = make_engine({"m1": ["ok"]})
        self.assertEqual(await engine.generate(["q"]), "ok")
        self.assertEqual([c[0] for c in fake.calls], ["m1"])
        self.assertTrue(fake.calls[0][1], "размышления включены по умолчанию")

    async def test_daily_limit_switches_and_is_remembered(self):
        engine, fake, notices = make_engine({"m1": [DAILY], "m2": ["from m2"]})
        self.assertEqual(await engine.generate(["q"]), "from m2")
        self.assertEqual(await engine.generate(["q2"]), "from m2")
        # m1 больше не вызывается до сброса квоты
        self.assertEqual([c[0] for c in fake.calls], ["m1", "m2", "m2"])
        self.assertEqual(notices[0][0], "daily:m1")
        self.assertIn("m1", engine.quota.snapshot()["exhausted"])

    async def test_minute_limit_goes_to_next_model(self):
        engine, fake, _ = make_engine({"m1": [MINUTE], "m2": ["ok"]})
        self.assertEqual(await engine.generate(["q"]), "ok")
        self.assertFalse(engine.quota.is_available("m1"))

    async def test_transient_error_retried_once(self):
        engine, fake, _ = make_engine({"m1": [OVERLOADED, "after retry"]})
        self.assertEqual(await engine.generate(["q"]), "after retry")
        self.assertEqual([c[0] for c in fake.calls], ["m1", "m1"])

    async def test_timeout_goes_straight_to_next_model(self):
        import asyncio
        engine, fake, _ = make_engine({"m1": [asyncio.TimeoutError()], "m2": ["fast answer"]})
        self.assertEqual(await engine.generate(["q"]), "fast answer")
        self.assertEqual([c[0] for c in fake.calls], ["m1", "m2"], "зависшая модель не повторяется")

    async def test_thinking_unsupported_retries_without_it(self):
        bad = RuntimeError("400 INVALID_ARGUMENT: thinking_level is not supported for this model")
        engine, fake, _ = make_engine({"m1": [bad, "plain"]})
        self.assertEqual(await engine.generate(["q"]), "plain")
        self.assertEqual(fake.calls, [("m1", True), ("m1", False)])
        await engine.generate(["q again"])
        self.assertEqual(fake.calls[-1], ("m1", False), "запомнили, что модели размышления не нужны")

    async def test_cache_hit_does_not_call_model(self):
        engine, fake, _ = make_engine({"m1": ["cached answer"]})
        key = ResponseCache.make_key("digest", ["line"])
        self.assertEqual(await engine.generate(["q"], cache_key=key), "cached answer")
        self.assertEqual(await engine.generate(["q"], cache_key=key), "cached answer")
        self.assertEqual(len(fake.calls), 1)
        self.assertEqual(engine.quota.snapshot()["cache_hits"], 1)

    async def test_all_failed_raises_and_notifies(self):
        engine, fake, notices = make_engine({"m1": [RuntimeError("404")], "m2": [RuntimeError("404")], "m3": [RuntimeError("404")]})
        with self.assertRaises(AllModelsFailed):
            await engine.generate(["q"])
        self.assertEqual(notices[-1][0], "all_failed")

    async def test_all_exhausted_skips_calls(self):
        engine, fake, _ = make_engine({"m1": ["x"]}, models=("m1",))
        engine.quota.mark_exhausted("m1")
        with self.assertRaises(AllModelsFailed):
            await engine.generate(["q"])
        self.assertEqual(fake.calls, [])

    async def test_voice_uses_voice_chain(self):
        engine, fake, _ = make_engine({"v1": ["transcript"]})
        self.assertEqual(await engine.generate(["audio"], purpose="voice"), "transcript")
        self.assertEqual(fake.calls[0][0], "v1")


class QuotaTests(unittest.TestCase):
    def test_new_pacific_day_resets_counters_but_keeps_exhaustion_until_reset(self):
        now = [datetime(2026, 11, 21, 12, 0, tzinfo=timezone.utc)]  # 04:00 по тихоокеанскому
        q = QuotaTracker(path="", clock=lambda: now[0])
        q.record("m1", ok=True)
        until = q.mark_exhausted("m1")
        self.assertEqual(until, datetime(2026, 11, 22, 8, 0, tzinfo=timezone.utc))  # полночь PST = 08:00 UTC
        self.assertFalse(q.is_available("m1"))
        now[0] = datetime(2026, 11, 22, 8, 1, tzinfo=timezone.utc)
        self.assertTrue(q.is_available("m1"))
        self.assertEqual(q.snapshot()["models"], {})

    def test_user_daily_limit(self):
        q = QuotaTracker(path="", clock=lambda: datetime(2026, 11, 21, 12, 0, tzinfo=timezone.utc))
        self.assertTrue(q.try_consume_user(5, limit=2))
        self.assertTrue(q.try_consume_user(5, limit=2))
        self.assertFalse(q.try_consume_user(5, limit=2))
        self.assertTrue(q.try_consume_user(6, limit=2))
        self.assertTrue(q.try_consume_user(5, limit=0), "0 — без лимита")


class CacheTests(unittest.TestCase):
    def test_ttl_and_eviction(self):
        t = [0.0]
        c = ResponseCache(ttl_seconds=10, max_items=2, clock=lambda: t[0])
        c.put("a", "1")
        t[0] = 5
        c.put("b", "2")
        t[0] = 8
        c.put("c", "3")  # вытесняет самый старый «a»
        self.assertIsNone(c.get("a"))
        self.assertEqual(c.get("b"), "2")
        t[0] = 16
        self.assertIsNone(c.get("b"))
        self.assertEqual(c.get("c"), "3")


if __name__ == "__main__":
    unittest.main()
