"""Each switch in the config file turns its part off. No network."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from thrifty_search import config as C
from thrifty_search import fallback as F
from thrifty_search import instant
from thrifty_search import router

EMPTY = {"payload": {"records": []}}


class Base(unittest.TestCase):
    def configure(self, toml):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "c.toml"
        path.write_text(toml)
        patcher = mock.patch.dict(os.environ, {"THRIFTY_SEARCH_CONFIG": str(path)})
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ.pop(F.DEADLINE_ENV, None)
        C.reset_cache()
        self.addCleanup(C.reset_cache)


class TestRoutes(Base):
    def test_disabled_routes_go_to_web_search(self):
        self.configure("[routes]\nweather = false\nnews = false\n")
        with mock.patch.object(router.weather, "lookup") as weather, \
                mock.patch.object(router.news, "lookup") as news, \
                mock.patch.object(router.instant, "lookup",
                                  return_value=None), \
                mock.patch.object(router.mw, "run",
                                  return_value=EMPTY) as web:
            router.answer("weather in London")
        weather.assert_not_called()
        news.assert_not_called()
        web.assert_called_once()

    def test_instant_answers_switch_off_one_by_one(self):
        self.configure("[routes]\ncurrency = false\n")
        ran = []
        handlers = tuple((mode, lambda q, m=mode: ran.append(m))
                         for mode, _ in instant._HANDLERS)
        with mock.patch.object(instant, "_HANDLERS", handlers):
            instant.lookup("USD to EUR")
        self.assertEqual(ran, ["time", "version"])


class TestFallback(Base):
    def test_disabled_means_the_plain_router(self):
        self.configure("[fallback]\nenabled = false\n")
        with mock.patch.object(F.router, "answer", return_value=EMPTY), \
                mock.patch.object(F, "_fall_back") as fall_back:
            self.assertIs(F.answer("q"), EMPTY)
        fall_back.assert_not_called()

    def test_parts_and_deadline(self):
        self.configure("[fallback]\ndeadline_seconds = 20\n"
                       "stale_cache = false\nduckduckgo = false\n")
        self.assertEqual(F.deadline_s(), 20.0)
        with mock.patch.object(F, "_stale_entry") as stale, \
                mock.patch.object(F, "_duckduckgo") as ddg, \
                mock.patch.object(F, "_wikipedia", return_value=[]), \
                mock.patch.object(F.mw, "search_bing", return_value=[]):
            res = F._fall_back("capital of Australia", "error", "x", 0.0,
                               F.time.monotonic() + 1)
        stale.assert_not_called()
        ddg.assert_not_called()
        self.assertEqual(res["fallback"]["backup_problems"],
                         ["wikipedia: no results", "bing: no results"])

    def test_bad_values_keep_the_defaults(self):
        self.configure('[fallback]\nenabled = "no"\ndeadline_seconds = 0\n'
                       '[routes]\nsports = false\n')
        self.assertTrue(C.fallback_enabled())
        self.assertEqual(C.deadline_seconds(), 15)


if __name__ == "__main__":
    unittest.main()
