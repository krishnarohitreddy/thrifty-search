"""The optional Pro tier's SDK call, with a fake `anthropic` module.

The fake is put in sys.modules, so these pass without the "pro" extra.
"""
import json
import os
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

from offline_support import OfflineTest

from thrifty_search import llm_assist as A
from thrifty_search import middleware as mw

KEY = "secret-anthropic-0005"


def message(*texts):
    blocks = [SimpleNamespace(type="text", text=t) for t in texts]
    blocks.insert(0, SimpleNamespace(type="thinking"))
    return SimpleNamespace(
        content=blocks,
        usage=SimpleNamespace(input_tokens=1000, output_tokens=200))


class Base(OfflineTest):
    def setUp(self):
        super().setUp()
        self.sdk = mock.Mock()
        self.create = self.sdk.Anthropic.return_value.messages.create
        self.create.return_value = message("[", "0]")
        modules = mock.patch.dict(sys.modules, {"anthropic": self.sdk})
        modules.start()
        self.addCleanup(modules.stop)


class TestHaikuClient(Base):
    def setUp(self):
        super().setUp()
        os.environ["ANTHROPIC_API_KEY"] = KEY

    def test_sends_key_model_and_zero_temperature(self):
        text = A.HaikuClient().call("sys", "user", max_tokens=42)
        self.assertEqual(text, "[0]")
        self.sdk.Anthropic.assert_called_once_with(api_key=KEY, timeout=120)
        self.create.assert_called_once_with(
            model=A.MODEL, max_tokens=42, system="sys",
            messages=[{"role": "user", "content": "user"}],
            extra_body={"temperature": 0})

    def test_logs_usage_and_cost_but_not_the_key_or_prompt(self):
        log = self.tmp / "assist.jsonl"
        client = A.HaikuClient(log_path=str(log))
        client.call("private system", "private user", tag="t")
        record = json.loads(log.read_text())
        self.assertEqual(
            (record["tag"], record["input_tokens"], record["cost_usd"]),
            ("t", 1000, 0.002))
        self.assertEqual(client.totals()["calls"], 1)
        for secret in (KEY, "private"):
            self.assertNotIn(secret, log.read_text())


class TestPipeline(Base):
    def setUp(self):
        super().setUp()
        results = [{"title": "Canberra", "url": "https://bing.example/c",
                    "snippet": "Canberra is the capital of Australia."}]
        self.patch(mw, "_search_all",
                   mock.Mock(side_effect=lambda *a: [dict(r) for r in results]))
        self.patch(mw, "fetch_extract", mock.Mock(return_value=""))
        self.patch(mw, "_prefetch_extracts", mock.Mock())
        self.patch(mw, "_extract_cached", mock.Mock(return_value=""))
        self.patch(mw, "_ROTATION_ON", False)

    def run_search(self):
        return mw.run("capital of Australia", use_cache=False)

    def test_default_tier_never_touches_the_sdk_even_with_a_key(self):
        os.environ["ANTHROPIC_API_KEY"] = KEY
        self.assertIsNone(self.run_search()["assist"])
        self.sdk.Anthropic.assert_not_called()

    def test_pro_without_a_key_makes_no_call_and_says_so(self):
        os.environ["THRIFTY_SEARCH_TIER"] = "pro"
        self.assertEqual(self.run_search()["assist"],
                         {"enabled": False,
                          "error": "ANTHROPIC_API_KEY not set"})
        self.sdk.Anthropic.assert_not_called()

    def test_pro_calls_the_sdk_and_keeps_the_key_out_of_the_result(self):
        os.environ.update(THRIFTY_SEARCH_TIER="pro", ANTHROPIC_API_KEY=KEY)
        result = self.run_search()
        self.assertGreater(result["assist"]["calls"], 0)
        self.assertNotIn("error", result["assist"])
        self.assertNotIn(KEY, json.dumps(result))

    def test_sdk_failure_keeps_the_deterministic_records(self):
        os.environ.update(THRIFTY_SEARCH_TIER="pro", ANTHROPIC_API_KEY=KEY)
        self.create.side_effect = RuntimeError("overloaded")
        result = self.run_search()
        self.assertEqual(result["n_records"], 1)
        self.assertEqual(result["assist"]["error"], "RuntimeError: overloaded")


if __name__ == "__main__":
    unittest.main()
