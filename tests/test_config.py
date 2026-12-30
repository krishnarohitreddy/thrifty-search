"""Single config file (config.py, Dec 28, 2026).

Pins:
  - no config file -> the built-in defaults, which reproduce the
    engine's pre-config behaviour exactly
  - the committed config.example.toml parses to those same defaults
  - invalid values / malformed files fall back per-key, never raise
  - precedence: defaults < config file < environment variables
    (THRIFTY_SEARCH_TIER / LLM_ASSIST / LLM_PLANNER_MODE keep winning)
  - [assist] enabled, when set in the file, beats the file's tier
  - wikipedia in the file maps to the internal "wiki" engine key
  - all-sources-off falls back to Bing + Wikipedia
"""
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from thrifty_search import config as C
from thrifty_search import planner as P
from thrifty_search import tiers as T

APP_ROOT = Path(__file__).resolve().parents[1]
ENV_KEYS = ("THRIFTY_SEARCH_CONFIG", "THRIFTY_SEARCH_TIER", "LLM_ASSIST",
            "LLM_PLANNER_MODE", "BRAVE_API_KEY",
            "THRIFTY_SEARCH_BRAVE_API_KEY", "XDG_CONFIG_HOME")


def clean_env(**kw):
    base = {k: v for k, v in os.environ.items() if k not in ENV_KEYS}
    base.update(kw)
    return mock.patch.dict(os.environ, base, clear=True)


class ConfigCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(C.reset_cache)
        C.reset_cache()

    def write(self, text: str) -> str:
        p = Path(self.tmp.name) / "thrifty-search.toml"
        p.write_text(text)
        return str(p)

    def load_with(self, text: str, **env):
        path = self.write(text)
        with clean_env(THRIFTY_SEARCH_CONFIG=path, **env):
            C.reset_cache()
            return C.load_config()


class TestDefaults(ConfigCase):
    def test_no_file_anywhere_gives_defaults(self):
        missing = str(Path(self.tmp.name) / "nope.toml")
        with clean_env(THRIFTY_SEARCH_CONFIG=missing,
                       XDG_CONFIG_HOME=self.tmp.name):
            # cwd during the suite is the app root, which holds no
            # thrifty-search.toml (only config.example.toml)
            if C.find_config_file() is not None:
                self.skipTest("a real config file exists on this "
                              "machine; defaults test not applicable")
            cfg = C.load_config()
        self.assertEqual(cfg["tier"], "core")
        self.assertIsNone(cfg["assist_enabled"])
        self.assertEqual(cfg["planner_mode"], "auto")
        self.assertEqual(cfg["sources"],
                         {"bing": True, "wiki": True, "brave": True,
                          "rotation": True,
                          "rotation_order": ["bing", "wiki"]})
        self.assertNotIn("brave_api_key", cfg)
        self.assertEqual(cfg["cache_ttl"], {"q": 86400, "sq": 3600,
                                             "q2": 900, "pq": 900,
                                             "wx": 900})
        self.assertEqual(cfg["fetch_max_chars"], 20000)
        self.assertEqual(cfg["token_budget"], 800)

    def test_example_file_reproduces_defaults(self):
        with clean_env(THRIFTY_SEARCH_CONFIG=str(
                APP_ROOT / "config.example.toml")):
            C.reset_cache()
            cfg = C.load_config()
            self.assertEqual(C.config_path(),
                             APP_ROOT / "config.example.toml")
        self.assertEqual(cfg["tier"], "core")
        self.assertIsNone(cfg["assist_enabled"])
        self.assertEqual(cfg["planner_mode"], "auto")
        self.assertEqual(cfg["sources"]["rotation_order"],
                         ["bing", "wiki"])
        self.assertTrue(cfg["sources"]["brave"])
        self.assertEqual(cfg["cache_ttl"]["q"], 86400)
        self.assertEqual(cfg["fetch_max_chars"], 20000)
        self.assertEqual(cfg["token_budget"], 800)


class TestValidation(ConfigCase):
    def test_malformed_toml_falls_back_to_defaults(self):
        cfg = self.load_with("tier = [unclosed\n")
        self.assertEqual(cfg["tier"], "core")
        self.assertEqual(cfg["token_budget"], 800)

    def test_invalid_values_fall_back_per_key(self):
        cfg = self.load_with(
            'tier = "enterprise"\n'
            '[planner]\nmode = "magic"\n'
            '[fetch]\nmax_chars = "lots"\n'
            '[budget]\ntoken_budget = -5\n'
            '[cache]\nttl_q_seconds = 1234\n'
            'bogus_top_key = 1\n')
        self.assertEqual(cfg["tier"], "core")          # invalid -> default
        self.assertEqual(cfg["planner_mode"], "auto")  # invalid -> default
        self.assertEqual(cfg["fetch_max_chars"], 20000)
        self.assertEqual(cfg["token_budget"], 800)
        self.assertEqual(cfg["cache_ttl"]["q"], 1234)  # valid key honoured

    def test_rotation_order_maps_and_filters(self):
        cfg = self.load_with(
            '[sources]\nrotation_order = '
            '["wikipedia", "brave", "bing", "altavista", "wiki"]\n')
        self.assertEqual(cfg["sources"]["rotation_order"],
                         ["wiki", "brave", "bing"])

    def test_all_sources_off_restores_default_pair(self):
        cfg = self.load_with(
            '[sources]\nbing = false\nwikipedia = false\n'
            '[sources.brave]\nenabled = false\n')
        self.assertTrue(cfg["sources"]["bing"])
        self.assertTrue(cfg["sources"]["wiki"])

    def test_source_toggles(self):
        cfg = self.load_with('[sources]\nbing = false\n')
        self.assertFalse(cfg["sources"]["bing"])
        self.assertTrue(cfg["sources"]["wiki"])


class TestPrecedence(ConfigCase):
    PRO = 'tier = "pro"\n'

    def test_config_tier_used_when_env_silent(self):
        self.load_with(self.PRO)
        path = str(Path(self.tmp.name) / "thrifty-search.toml")
        with clean_env(THRIFTY_SEARCH_CONFIG=path):
            C.reset_cache()
            self.assertEqual(T.current_tier(), "pro")

    def test_assist_enabled_in_file_beats_file_tier(self):
        self.load_with('tier = "pro"\n[assist]\nenabled = false\n')
        path = str(Path(self.tmp.name) / "thrifty-search.toml")
        with clean_env(THRIFTY_SEARCH_CONFIG=path):
            C.reset_cache()
            self.assertEqual(T.current_tier(), "core")

    def test_env_tier_overrides_config(self):
        self.load_with(self.PRO)
        path = str(Path(self.tmp.name) / "thrifty-search.toml")
        with clean_env(THRIFTY_SEARCH_CONFIG=path, THRIFTY_SEARCH_TIER="core"):
            C.reset_cache()
            self.assertEqual(T.current_tier(), "core")

    def test_env_assist_overrides_config(self):
        self.load_with(self.PRO)
        path = str(Path(self.tmp.name) / "thrifty-search.toml")
        with clean_env(THRIFTY_SEARCH_CONFIG=path, LLM_ASSIST="off"):
            C.reset_cache()
            self.assertEqual(T.current_tier(), "core")

    def test_planner_mode_from_config_then_env(self):
        self.load_with('[planner]\nmode = "rules"\n')
        path = str(Path(self.tmp.name) / "thrifty-search.toml")
        with clean_env(THRIFTY_SEARCH_CONFIG=path):
            C.reset_cache()
            res = P.plan("What is the capital of France?")
            self.assertEqual(res["requested_mode"], "rules")
            self.assertEqual(res["mode"], "rules")
        with clean_env(THRIFTY_SEARCH_CONFIG=path, LLM_PLANNER_MODE="file"):
            C.reset_cache()
            res = P.plan("What is the capital of France?")
            self.assertEqual(res["requested_mode"], "file")

    def test_brave_key_comes_from_env_only(self):
        self.load_with('[sources.brave]\nenabled = true\n'
                       'api_key = "file-key"\n')
        path = str(Path(self.tmp.name) / "thrifty-search.toml")
        with clean_env(THRIFTY_SEARCH_CONFIG=path):
            C.reset_cache()
            self.assertEqual(C.brave_api_key(), "")
            self.assertFalse(C.brave_usable())
        with clean_env(THRIFTY_SEARCH_CONFIG=path, BRAVE_API_KEY="env-key"):
            C.reset_cache()
            self.assertEqual(C.brave_api_key(), "env-key")


class TestAccessors(ConfigCase):
    def test_custom_values(self):
        self.load_with(
            '[cache]\nttl_sq_seconds = 42\nttl_wx_seconds = 43\n'
            '[fetch]\nmax_chars = 5000\n'
            '[budget]\ntoken_budget = 1200\n')
        path = str(Path(self.tmp.name) / "thrifty-search.toml")
        with clean_env(THRIFTY_SEARCH_CONFIG=path):
            C.reset_cache()
            self.assertEqual(C.cache_ttl("sq"), 42)
            self.assertEqual(C.cache_ttl("wx"), 43)
            self.assertEqual(C.cache_ttl("q"), 86400)
            self.assertEqual(C.fetch_max_chars(), 5000)
            self.assertEqual(C.token_budget(), 1200)


if __name__ == "__main__":
    unittest.main()
