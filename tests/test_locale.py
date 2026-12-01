"""Language plumbing (``12-01-en-locale-web`` chunk 1)."""

from __future__ import annotations

import os
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from socionics_agent import locale
from socionics_agent.interview.trace import background_context


class LocaleUnitTests(unittest.TestCase):
    def test_fallback_order_context_then_env_then_en(self):
        with patch.dict(os.environ, {"SOCIONICS_LANGUAGE": "zh"}):
            self.assertEqual(locale.language(), "zh")
            with locale.use("en"):
                self.assertEqual(locale.language(), "en")
        env = {k: v for k, v in os.environ.items() if k != "SOCIONICS_LANGUAGE"}
        with patch.dict(os.environ, env, clear=True):
            self.assertEqual(locale.language(), "en")
        with patch.dict(os.environ, {"SOCIONICS_LANGUAGE": " "}):
            self.assertEqual(locale.language(), "en")

    def test_invalid_env_raises(self):
        with patch.dict(os.environ, {"SOCIONICS_LANGUAGE": "fr"}):
            with self.assertRaises(ValueError):
                locale.language()

    def test_normalize(self):
        self.assertEqual(locale.normalize("zh"), "zh")
        self.assertEqual(locale.normalize("en"), "en")
        self.assertEqual(locale.normalize("fr"), "en")
        self.assertEqual(locale.normalize(None), "en")

    def test_use_nests_and_restores_and_validates(self):
        with locale.use("en"):
            with locale.use("zh"):
                self.assertEqual(locale.language(), "zh")
            self.assertEqual(locale.language(), "en")
        with self.assertRaises(ValueError):
            with locale.use("fr"):
                pass

    def test_bound_carries_language_into_pool_worker(self):
        with ThreadPoolExecutor(max_workers=1) as pool:
            with locale.use("en"):
                fn = locale.bound(locale.language)
            # Submitted after leaving ``use``: the captured value still wins.
            with locale.use("zh"):
                self.assertEqual(pool.submit(fn).result(), "en")
            # A plain submit does not inherit the caller's ContextVar.
            with locale.use("en"):
                self.assertEqual(pool.submit(locale.language).result(), "zh")

    def test_bound_can_run_on_several_threads_at_once(self):
        with locale.use("en"):
            fn = locale.bound(locale.language)
        results: list[str] = []
        barrier = threading.Barrier(3)

        def run() -> None:
            barrier.wait()
            results.append(fn())

        threads = [threading.Thread(target=run) for _ in range(3)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(results, ["en"] * 3)

    def test_pick(self):
        with locale.use("en"):
            self.assertEqual(locale.pick({"zh": "好", "en": "ok"}), "ok")
        with locale.use("zh"):
            self.assertEqual(locale.pick({"zh": "好", "en": "ok"}), "好")
            with self.assertRaises(KeyError):
                locale.pick({"en": "ok"})

    def test_analyst_background_context_inherits_language(self):
        with locale.use("en"):
            ctx = background_context("analyst")
        self.assertEqual(ctx.run(locale.language), "en")
