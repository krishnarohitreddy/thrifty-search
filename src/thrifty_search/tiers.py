"""Product tiers.

  core (default) — the deterministic pipeline only. No LLM calls,
                   no API key needed, no model cost.
  pro            — core + the LLM-assist stack (llm_assist.py: query
                   repair, verbatim-quote extraction, record ranking;
                   Claude Haiku 4.5). Needs ANTHROPIC_API_KEY and the
                   optional "pro" dependency.

Resolution order (first match wins):

  1. LLM_ASSIST — the legacy flag, kept as an explicit override
     for backward compatibility:
         LLM_ASSIST=on   -> pro
         LLM_ASSIST=off  -> core
     (Any other value is not an override and falls through.)
  2. THRIFTY_SEARCH_TIER=core|pro (case-insensitive).
  3. The config file (config.py): [assist] enabled when set, else
     its `tier` key.
  4. Default: core.

An unrecognised THRIFTY_SEARCH_TIER value also falls back to core:
the fail-safe is always the deterministic, key-free configuration.

Every web_search response reports the serving tier in
`meta.tier`, and the request log stores that response verbatim,
so the observability board can split calls by tier.
"""
import os

from . import config as _config

CORE = "core"
PRO = "pro"
TIERS = (CORE, PRO)


def current_tier() -> str:
    """Resolve the active tier from the environment (see module
    docstring for the precedence order)."""
    legacy = os.environ.get("LLM_ASSIST")
    if legacy is not None:
        v = legacy.strip().lower()
        if v == "on":
            return PRO
        if v == "off":
            return CORE
    tier = os.environ.get("THRIFTY_SEARCH_TIER")
    if tier is not None:
        t = tier.strip().lower()
        return t if t in TIERS else CORE
    return _config.tier_default()


def assist_enabled() -> bool:
    """True iff the active tier runs the LLM-assist stack (pro)."""
    return current_tier() == PRO
