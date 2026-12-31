"""Unit tests must not spend API credits, read your config or touch your state.

unittest discovery imports modules by name, so this one runs first and drops
keys inherited from the shell, points the config at the template (which holds
the defaults) and moves the state directory to a temporary one. Tests that need other values set their own.
"""
import os
import tempfile
from pathlib import Path

for name in ("SERPER_API_KEY", "TAVILY_API_KEY", "EXA_API_KEY", "BRAVE_API_KEY",
             "THRIFTY_SEARCH_BRAVE_API_KEY", "ANTHROPIC_API_KEY", "OPENAI_API_KEY",
             "LLM_PLANNER_API_KEY", "THRIFTY_SEARCH_CACHE_DIR",
             "THRIFTY_SEARCH_LOG", "URLHAUS_AUTH_KEY"):
    os.environ.pop(name, None)
_STATE = tempfile.TemporaryDirectory()
os.environ["THRIFTY_SEARCH_HOME"] = _STATE.name
os.environ["THRIFTY_SEARCH_QUAD9"] = "0"
os.environ["THRIFTY_SEARCH_CONFIG"] = str(
    Path(__file__).parents[1] / "config.example.toml")
