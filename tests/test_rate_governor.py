"""Tests for the shared Groq rate governor and 429 handling."""

import unittest
from unittest import mock

from core.llm_client import GroqClient, LLMError, RateGovernor, parse_retry_delay

GROQ_429 = (
    '{"error":{"message":"Rate limit reached for model `m` in organization `o` service tier '
    '`on_demand` on output tokens per minute (OTPM): Limit 1000, Used 438, Requested 614. '
    'Please try again in 3.119999999s."}}'
)


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


class RateGovernorTests(unittest.TestCase):
    def test_parse_retry_delay(self) -> None:
        self.assertAlmostEqual(parse_retry_delay(GROQ_429, None), 3.12, places=2)
        self.assertEqual(parse_retry_delay("try again in 1m2.5s", None), 62.5)
        self.assertEqual(parse_retry_delay("try again in 250ms", None), 0.25)
        self.assertEqual(parse_retry_delay("", "7"), 7.0)
        self.assertIsNone(parse_retry_delay("no hint", None))

    def test_paces_calls_within_token_budget(self) -> None:
        clock = FakeClock()
        gov = RateGovernor(1000, clock=clock, sleep=clock.sleep)
        start = clock.now
        for _ in range(4):
            gov.acquire(400, deadline=clock.now + 300)
        # 400+400 fit in the first minute; the 3rd and 4th wait for the window.
        self.assertGreaterEqual(clock.now - start, 60)
        self.assertLess(clock.now - start, 125)

    def test_learns_limit_and_pauses_everyone_after_429(self) -> None:
        clock = FakeClock()
        gov = RateGovernor(0, clock=clock, sleep=clock.sleep)
        reservation = gov.acquire(500, deadline=clock.now + 60)
        gov.on_rate_limited(reservation, 3.0, GROQ_429)
        self.assertEqual(gov.tokens_per_minute, 1000)
        before = clock.now
        gov.acquire(500, deadline=clock.now + 60)
        self.assertGreaterEqual(clock.now - before, 3.0)

    def test_gives_up_past_deadline(self) -> None:
        clock = FakeClock()
        gov = RateGovernor(1000, clock=clock, sleep=clock.sleep)
        gov.acquire(900, deadline=clock.now + 60)
        with self.assertRaises(LLMError):
            gov.acquire(900, deadline=clock.now + 10)


class ChatRetryTests(unittest.TestCase):
    def test_429_then_success_is_retried_and_tokens_settled(self) -> None:
        client = GroqClient("test-key-429", "m")
        limited = mock.Mock(status_code=429, text=GROQ_429, headers={})
        ok = mock.Mock(status_code=200, headers={})
        ok.json.return_value = {
            "choices": [{"message": {"content": '{"a": 1}'}}],
            "usage": {"completion_tokens": 120},
        }
        with mock.patch.object(client._session, "post", side_effect=[limited, ok]), \
             mock.patch.object(client._governor, "_sleep"):
            self.assertEqual(client._chat("s", "u", 500), '{"a": 1}')
        self.assertEqual(client._governor.tokens_per_minute, 1000)


if __name__ == "__main__":
    unittest.main()
