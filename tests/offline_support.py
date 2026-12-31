"""Shared base for offline tests: no network, no real keys, no real state.

Not named test_*, so discovery does not collect it. It repeats what
test_000_no_paid_calls.py does, per test, so that one module can also be
run on its own.
"""
import json
import logging
import os
import socket
import tempfile
import unittest
import webbrowser
from pathlib import Path
from unittest import mock

import httpx

from thrifty_search import config as C
from thrifty_search import middleware as mw

ENV_TO_DROP = (
    "SERPER_API_KEY", "TAVILY_API_KEY", "EXA_API_KEY", "BRAVE_API_KEY",
    "THRIFTY_SEARCH_BRAVE_API_KEY", "ANTHROPIC_API_KEY", "OPENAI_API_KEY",
    "LLM_PLANNER_API_KEY", "LLM_PLANNER_MODE", "LLM_ASSIST",
    "LLM_ASSIST_LOG", "THRIFTY_SEARCH_TIER", "THRIFTY_SEARCH_CACHE_DIR",
    "THRIFTY_SEARCH_DEADLINE_S",
    "THRIFTY_SEARCH_BLOCKLISTS", "URLHAUS_AUTH_KEY",
)
EXAMPLE_CONFIG = Path(__file__).parents[1] / "config.example.toml"


def response(url, status=200, data=None, text=None):
    """A real httpx.Response, so raise_for_status() and json() are real."""
    body = {"text": text} if text is not None else {"json": data}
    return httpx.Response(status, request=httpx.Request("POST", url), **body)


class OfflineTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)

        env = mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        for name in ENV_TO_DROP:
            os.environ.pop(name, None)
        os.environ["THRIFTY_SEARCH_HOME"] = str(self.tmp)
        os.environ["THRIFTY_SEARCH_QUAD9"] = "0"
        os.environ["THRIFTY_SEARCH_CONFIG"] = str(EXAMPLE_CONFIG)
        os.environ["THRIFTY_SEARCH_LOG"] = str(self.tmp / "requests.jsonl")
        C.reset_cache()
        self.addCleanup(C.reset_cache)

        self.patch(mw, "CACHE_DIR", self.tmp)
        self.patch(mw, "TOKEN_BUDGET", 800)
        for name in ("_ENGINE_STATE", "SOURCE_STATS"):
            table = getattr(mw, name)
            copy = {k: dict(v) for k, v in table.items()}
            patcher = mock.patch.dict(table, copy, clear=True)
            patcher.start()
            self.addCleanup(patcher.stop)

        # anything a test forgot to fake fails here instead of going out
        blocked = AssertionError("test tried to use the network")
        for target, name in ((socket.socket, "connect"),
                             (socket.socket, "connect_ex"),
                             (socket, "getaddrinfo")):
            self.patch(target, name, mock.Mock(side_effect=blocked))

        self.patch(webbrowser, "open", mock.Mock())

    def patch(self, target, name, new):
        patcher = mock.patch.object(target, name, new)
        patcher.start()
        self.addCleanup(patcher.stop)
        return new

    def fake_post(self, *replies, **kwargs):
        """Replace httpx.post. All modules share the one httpx module."""
        if replies:
            kwargs["side_effect"] = list(replies)
        return self.patch(httpx, "post", mock.Mock(**kwargs))

    def capture_logs(self):
        """Every log line of this test, tracebacks included."""
        lines = []

        class Collect(logging.Handler):
            def emit(self, record):
                lines.append(self.format(record))

        handler = Collect(level=logging.DEBUG)
        root = logging.getLogger()
        old_level = root.level
        root.addHandler(handler)
        root.setLevel(logging.DEBUG)
        self.addCleanup(root.setLevel, old_level)
        self.addCleanup(root.removeHandler, handler)
        return lines

    def state_text(self):
        """Contents of every file written: cache entries and request log."""
        return "\n".join(p.read_text() for p in sorted(self.tmp.rglob("*"))
                         if p.is_file())

    def cached_payloads(self, kind):
        return [json.loads(p.read_text())
                for p in self.tmp.glob(f"{kind}_*.json")]
