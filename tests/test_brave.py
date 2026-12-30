"""Brave Search API adapter (brave.py + middleware wiring,
Dec 28, 2026) — implemented but DISABLED by default, no key in the
codebase, and NEVER a live Brave call in tests: HTTP is faked
through an injectable client / a patched adapter function.

Pins:
  - response parsing into the shared {title, url, snippet} shape
  - the request the adapter sends (endpoint, key header, params)
  - disabled (the default): Brave is not an active engine, its
    stats never appear, and the adapter is never invoked
  - enabled but keyless: graceful degradation — still not active,
    no call attempted
  - enabled with a key: Brave joins the rotation order, serves
    through _brave_cached with source tagging + stats, errors feed
    the circuit breaker, and _search_all(primary="brave") pools it
"""
import unittest
from unittest import mock

from thrifty_search import brave as B
from thrifty_search import config as C
from thrifty_search import middleware as mw

PAYLOAD = {
    "web": {"results": [
        {"title": "Result One", "url": "https://one.example/a",
         "description": "first snippet"},
        {"title": "Result Two", "url": "https://two.example/b",
         "description": "second snippet"},
        {"title": "No URL", "description": "skipped"},
        {"title": "Result Three", "url": "https://three.example/c"},
    ]},
    "query": {"original": "anything"},
}


class FakeResponse:
    def __init__(self, data=None, error=None):
        self._data = data
        self._error = error

    def raise_for_status(self):
        if self._error is not None:
            raise self._error

    def json(self):
        return self._data


class FakeClient:
    def __init__(self, response):
        self.response = response
        self.calls = []

    def get(self, url, params=None, headers=None, timeout=None):
        self.calls.append({"url": url, "params": params,
                           "headers": headers, "timeout": timeout})
        return self.response


class TestParse(unittest.TestCase):
    def test_parse_full_payload(self):
        out = B.parse_brave_response(PAYLOAD)
        self.assertEqual(len(out), 3)
        self.assertEqual(out[0], {"title": "Result One",
                                  "url": "https://one.example/a",
                                  "snippet": "first snippet"})
        self.assertEqual(out[2]["snippet"], "")  # missing description

    def test_parse_caps_at_n(self):
        self.assertEqual(len(B.parse_brave_response(PAYLOAD, n=2)), 2)

    def test_parse_garbage(self):
        self.assertEqual(B.parse_brave_response(None), [])
        self.assertEqual(B.parse_brave_response({}), [])
        self.assertEqual(B.parse_brave_response({"web": {}}), [])
        self.assertEqual(B.parse_brave_response({"web": {"results": None}}),
                         [])


class TestSearchBrave(unittest.TestCase):
    def test_request_shape_and_parse(self):
        client = FakeClient(FakeResponse(PAYLOAD))
        out = B.search_brave("capital of France", "KEY123", n=2,
                             client=client)
        self.assertEqual(len(out), 2)
        (call,) = client.calls
        self.assertEqual(call["url"], B.BRAVE_URL)
        self.assertEqual(call["headers"]["X-Subscription-Token"],
                         "KEY123")
        self.assertEqual(call["params"], {"q": "capital of France",
                                          "count": 2})

    def test_http_error_raises(self):
        client = FakeClient(FakeResponse(error=RuntimeError("403")))
        with self.assertRaises(RuntimeError):
            B.search_brave("q", "KEY123", client=client)


def config_patch(**over):
    """Patch the config accessors middleware consults, with the
    given overrides over the defaults."""
    state = {"bing": True, "wiki": True, "brave": False,
             "key": "", "order": ["bing", "wiki"]}
    state.update(over)

    def source_enabled(name):
        return state[name]

    def brave_api_key():
        return state["key"]

    def brave_usable():
        return state["brave"] and bool(state["key"])

    def rotation_order():
        return list(state["order"])

    return mock.patch.multiple(
        C, source_enabled=source_enabled, brave_api_key=brave_api_key,
        brave_usable=brave_usable, rotation_order=rotation_order)


class MiddlewareCase(unittest.TestCase):
    def setUp(self):
        self._stats = {k: dict(v) for k, v in mw.SOURCE_STATS.items()}
        self._state = {k: dict(v) for k, v in mw._ENGINE_STATE.items()}
        self._counter = mw._ROTATE_COUNTER[0]
        self.store = {}
        patches = [
            mock.patch.object(mw, "_cache_get",
                              lambda kind, key: self.store.get(key)),
            mock.patch.object(
                mw, "_cache_put",
                lambda kind, key, value: self.store.__setitem__(key,
                                                                value)),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(self._restore)

    def _restore(self):
        mw.SOURCE_STATS.clear()
        mw.SOURCE_STATS.update(self._stats)
        mw._ENGINE_STATE.clear()
        mw._ENGINE_STATE.update(self._state)
        mw._ROTATE_COUNTER[0] = self._counter


class TestDisabledByDefault(MiddlewareCase):
    def test_brave_not_active_and_never_called(self):
        with config_patch():  # defaults: brave off, no key
            self.assertEqual(mw._active_engines(), ["bing", "wiki"])
            mw._ROTATE_COUNTER[0] = 0
            self.assertEqual([mw._pick_primary() for _ in range(4)],
                             ["bing", "wiki", "bing", "wiki"])
            self.assertNotIn("brave", mw.SOURCE_STATS)
        with mock.patch.object(mw._brave, "search_brave") as fake:
            self.assertEqual(mw._brave_cached("anything"), [])
            fake.assert_not_called()

    def test_enabled_but_keyless_degrades(self):
        with config_patch(brave=True, key="",
                          order=["bing", "wiki", "brave"]):
            self.assertFalse(mw._engine_usable("brave"))
            self.assertEqual(mw._active_engines(), ["bing", "wiki"])
            with mock.patch.object(mw._brave, "search_brave") as fake:
                self.assertEqual(mw._brave_cached("anything"), [])
                fake.assert_not_called()
            self.assertNotIn("brave", mw.SOURCE_STATS)


class TestEnabledWithKey(MiddlewareCase):
    RECORDS = [{"title": "T", "url": "https://x.example/",
                "snippet": "s"}]

    def test_joins_rotation_and_serves(self):
        with config_patch(brave=True, key="K",
                          order=["bing", "wiki", "brave"]):
            self.assertEqual(mw._active_engines(),
                             ["bing", "wiki", "brave"])
            mw._ROTATE_COUNTER[0] = 0
            self.assertEqual([mw._pick_primary() for _ in range(3)],
                             ["bing", "wiki", "brave"])
            with mock.patch.object(
                    mw._brave, "search_brave",
                    return_value=[dict(r) for r in self.RECORDS]) as fake:
                out = mw._brave_cached("some query")
                self.assertEqual(fake.call_count, 1)
                self.assertEqual(out[0]["source"], "brave")
                self.assertEqual(mw.SOURCE_STATS["brave"]["served"], 1)
                # second call is a cache hit — no second API call
                out2 = mw._brave_cached("some query")
                self.assertEqual(fake.call_count, 1)
                self.assertEqual(out2, out)

    def test_search_all_brave_primary(self):
        with config_patch(brave=True, key="K",
                          order=["bing", "wiki", "brave"]):
            with mock.patch.object(
                    mw._brave, "search_brave",
                    return_value=[dict(r) for r in self.RECORDS]):
                pool = mw._search_all("q", fact=False, primary="brave")
        self.assertEqual(len(pool), 1)
        self.assertEqual(pool[0]["source"], "brave")

    def test_errors_feed_breaker(self):
        with config_patch(brave=True, key="K",
                          order=["bing", "wiki", "brave"]):
            with mock.patch.object(
                    mw._brave, "search_brave",
                    side_effect=RuntimeError("boom")):
                for i in range(mw._ENGINE_FAIL_LIMIT):
                    self.assertEqual(mw._brave_cached(f"q{i}"), [])
            self.assertTrue(mw._engine_down("brave"))
            self.assertEqual(mw.SOURCE_STATS["brave"]["errors"],
                             mw._ENGINE_FAIL_LIMIT)
            self.assertEqual(mw.SOURCE_STATS["brave"]["blocks"], 1)


if __name__ == "__main__":
    unittest.main()
