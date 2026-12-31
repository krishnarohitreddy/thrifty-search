"""Single-file configuration for the whole engine.

One TOML file (Python >= 3.11 ships tomllib), with a committed example
at the app root (config.example.toml). API keys are never read from it:
they come from the environment only.

Locations, first file found wins:
  1. $THRIFTY_SEARCH_CONFIG (explicit path, when set)
  2. ./thrifty-search.toml            (current directory / app root)
  3. <app root>/thrifty-search.toml   (when running from the source tree)
  4. $XDG_CONFIG_HOME/thrifty-search/thrifty-search.toml
     (default ~/.config/thrifty-search/thrifty-search.toml)
  5. ~/.thrifty-search.toml

Precedence: built-in defaults < config file < environment variables.
The existing env vars (THRIFTY_SEARCH_TIER, LLM_ASSIST, LLM_PLANNER_MODE,
THRIFTY_SEARCH_ROTATION, THRIFTY_SEARCH_BING_INTERVAL, ...) keep working and
always override the file.

Fail-safe contract: a missing file is just defaults; a malformed
file, an unknown key, or an invalid value logs a warning and falls
back to the default for that key. Loading NEVER raises — a bad
config cannot stop the server.

Every default below reproduces the engine's pre-config behaviour
exactly (tier core, planner auto, Bing + Wikipedia on, keyed sources on but
idle without a key, rotation on over [bing, wikipedia], TTLs 24 h / 1 h / 15 min /
15 min / 15 min, fetch cap 20,000 chars, token budget 800).
"""
import logging
import os
import tomllib
from pathlib import Path

logger = logging.getLogger(__name__)

# engine names as the config file spells them -> internal keys
_ENGINE_ALIASES = {"bing": "bing", "wikipedia": "wiki", "wiki": "wiki",
                   "brave": "brave"}
KNOWN_ENGINES = ("bing", "wiki", "brave")

DEFAULTS = {
    "tier": "core",
    "assist_enabled": None,          # None = not set in the file
    "planner_mode": "auto",
    "sources": {"bing": True, "wiki": True, "brave": True,
                "rotation": True,
                "rotation_order": ["bing", "wiki"]},
    "serper_enabled": True,          # still needs $SERPER_API_KEY
    "tavily_enabled": True,          # still needs $TAVILY_API_KEY
    "exa_enabled": True,             # still needs $EXA_API_KEY
    "routes": {"weather": True, "news": True, "time": True,
               "currency": True, "version": True, "stackoverflow": True,
               "package": True, "academic": True, "local": True,
               "video": True, "jobs": True, "quote": True,
               "scores": True, "crypto": True,
               "yahoo": True, "espn": True},
    "fallback": {"enabled": True, "stale_cache": True,
                 "duckduckgo": True, "wikipedia": True,
                 "scrape": True},
    "deadline_seconds": 15,
    "safety": {"blocklists": True, "quad9": True, "allow": []},
    "cache_ttl": {"q": 24 * 3600, "sq": 3600, "q2": 15 * 60,
                  "pq": 15 * 60, "wx": 15 * 60},
    "fetch_max_chars": 20000,
    "token_budget": 800,
}

_TTL_KEYS = {"ttl_q_seconds": "q", "ttl_sq_seconds": "sq",
             "ttl_q2_seconds": "q2", "ttl_pq_seconds": "pq",
             "ttl_wx_seconds": "wx"}

_cache = {"path": None, "values": None}


def candidate_paths() -> list[Path]:
    """Config locations in search order (see module docstring)."""
    out = []
    env = os.environ.get("THRIFTY_SEARCH_CONFIG")
    if env:
        out.append(Path(env).expanduser())
    out.append(Path.cwd() / "thrifty-search.toml")
    out.append(Path(__file__).resolve().parents[2] / "thrifty-search.toml")
    xdg = os.environ.get("XDG_CONFIG_HOME")
    base = Path(xdg).expanduser() if xdg else Path.home() / ".config"
    out.append(base / "thrifty-search" / "thrifty-search.toml")
    out.append(Path.home() / ".thrifty-search.toml")
    seen, uniq = set(), []
    for p in out:
        if str(p) not in seen:
            seen.add(str(p))
            uniq.append(p)
    return uniq


def find_config_file() -> Path | None:
    for p in candidate_paths():
        try:
            if p.is_file():
                return p
        except OSError:
            continue
    return None


def _warn(msg: str) -> None:
    logger.warning("thrifty-search config: %s", msg)


def _as_bool(v):
    return v if isinstance(v, bool) else None


def _as_pos_int(v):
    return v if isinstance(v, int) and not isinstance(v, bool) \
        and v > 0 else None


def _parse(raw: dict) -> dict:
    """Validate a parsed TOML dict into the internal shape, key by
    key; anything unusable falls back to that key's default."""
    cfg = {"tier": DEFAULTS["tier"],
           "assist_enabled": None,
           "planner_mode": DEFAULTS["planner_mode"],
           "sources": dict(DEFAULTS["sources"]),
           "serper_enabled": DEFAULTS["serper_enabled"],
           "tavily_enabled": DEFAULTS["tavily_enabled"],
           "exa_enabled": DEFAULTS["exa_enabled"],
           "routes": dict(DEFAULTS["routes"]),
           "fallback": dict(DEFAULTS["fallback"]),
           "safety": dict(DEFAULTS["safety"]),
           "deadline_seconds": DEFAULTS["deadline_seconds"],
           "cache_ttl": dict(DEFAULTS["cache_ttl"]),
           "fetch_max_chars": DEFAULTS["fetch_max_chars"],
           "token_budget": DEFAULTS["token_budget"]}
    if not isinstance(raw, dict):
        _warn("top level is not a table; using defaults")
        return cfg
    known_top = {"tier", "assist", "planner", "sources", "cache",
                 "fetch", "budget", "routes", "fallback", "safety"}
    for k in raw:
        if k not in known_top:
            _warn(f"unknown key {k!r} ignored")

    tier = raw.get("tier")
    if tier is not None:
        if isinstance(tier, str) and tier.strip().lower() in ("core", "pro"):
            cfg["tier"] = tier.strip().lower()
        else:
            _warn(f"invalid tier {tier!r}; using 'core'")

    assist = raw.get("assist")
    if isinstance(assist, dict) and "enabled" in assist:
        b = _as_bool(assist["enabled"])
        if b is None:
            _warn("assist.enabled is not a boolean; ignored")
        else:
            cfg["assist_enabled"] = b
    elif assist is not None and not isinstance(assist, dict):
        _warn("assist is not a table; ignored")

    planner = raw.get("planner")
    if isinstance(planner, dict) and "mode" in planner:
        m = planner["mode"]
        if isinstance(m, str) and \
                m.strip().lower() in ("auto", "rules", "llm", "file"):
            cfg["planner_mode"] = m.strip().lower()
        else:
            _warn(f"invalid planner.mode {m!r}; using 'auto'")
    elif planner is not None and not isinstance(planner, dict):
        _warn("planner is not a table; ignored")

    sources = raw.get("sources")
    if isinstance(sources, dict):
        for key in ("bing", "wikipedia"):
            if key in sources:
                b = _as_bool(sources[key])
                if b is None:
                    _warn(f"sources.{key} is not a boolean; ignored")
                else:
                    cfg["sources"][_ENGINE_ALIASES[key]] = b
        if "rotation" in sources:
            b = _as_bool(sources["rotation"])
            if b is None:
                _warn("sources.rotation is not a boolean; ignored")
            else:
                cfg["sources"]["rotation"] = b
        if "rotation_order" in sources:
            order_raw = sources["rotation_order"]
            order = []
            if isinstance(order_raw, list):
                for item in order_raw:
                    if isinstance(item, str) and \
                            item.strip().lower() in _ENGINE_ALIASES:
                        eng = _ENGINE_ALIASES[item.strip().lower()]
                        if eng not in order:
                            order.append(eng)
                    else:
                        _warn(f"rotation_order entry {item!r} ignored")
            if order:
                cfg["sources"]["rotation_order"] = order
            else:
                _warn("rotation_order unusable; using [bing, wikipedia]")
        for name in ("serper", "tavily", "exa"):
            table = sources.get(name)
            if isinstance(table, dict) and "enabled" in table:
                b = _as_bool(table["enabled"])
                if b is None:
                    _warn(f"sources.{name}.enabled is not a boolean; "
                          "ignored")
                else:
                    cfg[f"{name}_enabled"] = b
            elif table is not None and not isinstance(table, dict):
                _warn(f"sources.{name} is not a table; ignored")
        brave = sources.get("brave")
        if isinstance(brave, dict):
            if "enabled" in brave:
                b = _as_bool(brave["enabled"])
                if b is None:
                    _warn("sources.brave.enabled is not a boolean; "
                          "ignored")
                else:
                    cfg["sources"]["brave"] = b
            if "api_key" in brave:
                _warn("sources.brave.api_key is ignored; set "
                      "BRAVE_API_KEY in the environment")
        elif brave is not None:
            _warn("sources.brave is not a table; ignored")
    elif sources is not None:
        _warn("sources is not a table; ignored")

    for table in ("routes", "fallback", "safety"):
        given = raw.get(table)
        if given is None:
            continue
        if not isinstance(given, dict):
            _warn(f"{table} is not a table; ignored")
            continue
        for key, value in given.items():
            if table == "fallback" and key == "deadline_seconds":
                v = _as_pos_int(value)
                if v is None:
                    _warn("fallback.deadline_seconds is not a positive "
                          "integer; ignored")
                else:
                    cfg["deadline_seconds"] = v
            elif table == "safety" and key == "allow":
                if (isinstance(value, list)
                        and all(isinstance(v, str) for v in value)):
                    cfg[table][key] = value
                else:
                    _warn("safety.allow is not a list of host names; ignored")
            elif key not in cfg[table]:
                _warn(f"unknown key {table}.{key} ignored")
            elif _as_bool(value) is None:
                _warn(f"{table}.{key} is not a boolean; ignored")
            else:
                cfg[table][key] = value

    cache = raw.get("cache")
    if isinstance(cache, dict):
        for toml_key, kind in _TTL_KEYS.items():
            if toml_key in cache:
                v = _as_pos_int(cache[toml_key])
                if v is None:
                    _warn(f"cache.{toml_key} is not a positive "
                          f"integer; ignored")
                else:
                    cfg["cache_ttl"][kind] = v
    elif cache is not None:
        _warn("cache is not a table; ignored")

    fetch = raw.get("fetch")
    if isinstance(fetch, dict) and "max_chars" in fetch:
        v = _as_pos_int(fetch["max_chars"])
        if v is None:
            _warn("fetch.max_chars is not a positive integer; ignored")
        else:
            cfg["fetch_max_chars"] = v
    elif fetch is not None and not isinstance(fetch, dict):
        _warn("fetch is not a table; ignored")

    budget = raw.get("budget")
    if isinstance(budget, dict) and "token_budget" in budget:
        v = _as_pos_int(budget["token_budget"])
        if v is None:
            _warn("budget.token_budget is not a positive integer; "
                  "ignored")
        else:
            cfg["token_budget"] = v
    elif budget is not None and not isinstance(budget, dict):
        _warn("budget is not a table; ignored")

    if not cfg["sources"]["bing"] and not cfg["sources"]["wiki"] \
            and not (cfg["sources"]["brave"] and _brave_env_key()):
        _warn("all sources disabled in config; falling back to "
              "Bing + Wikipedia")
        cfg["sources"]["bing"] = True
        cfg["sources"]["wiki"] = True
    return cfg


def load_config() -> dict:
    """The effective file-level configuration (defaults merged with
    the config file). Cached per process; never raises."""
    if _cache["values"] is not None:
        return _cache["values"]
    values = _parse({})
    path = find_config_file()
    if path is not None:
        try:
            with open(path, "rb") as fh:
                values = _parse(tomllib.load(fh))
            logger.info("thrifty-search config: loaded %s", path)
        except Exception as e:  # malformed TOML, unreadable file...
            _warn(f"could not load {path} ({type(e).__name__}: {e}); "
                  f"using defaults")
            values = _parse({})
    _cache["path"] = path
    _cache["values"] = values
    return values


def config_path() -> Path | None:
    """The file the effective configuration came from (or None)."""
    load_config()
    return _cache["path"]


def reset_cache() -> None:
    """Forget the loaded config (tests, long-lived processes)."""
    _cache["path"] = None
    _cache["values"] = None


# ------------------------------------------------------------ accessors ---

def tier_default() -> str:
    """Config-file tier layer: [assist] enabled, when set, beats the
    file's `tier` key (true -> pro, false -> core)."""
    cfg = load_config()
    if cfg["assist_enabled"] is not None:
        return "pro" if cfg["assist_enabled"] else "core"
    return cfg["tier"]


def planner_mode() -> str:
    return load_config()["planner_mode"]


def source_enabled(engine: str) -> bool:
    return bool(load_config()["sources"].get(engine, False))


def rotation_enabled() -> bool:
    return bool(load_config()["sources"]["rotation"])


def rotation_order() -> list[str]:
    return list(load_config()["sources"]["rotation_order"])


def _brave_env_key() -> str:
    for var in ("THRIFTY_SEARCH_BRAVE_API_KEY", "BRAVE_API_KEY"):
        v = os.environ.get(var)
        if v and v.strip():
            return v.strip()
    return ""


def brave_api_key() -> str:
    """Brave key, from the environment only."""
    return _brave_env_key()


def brave_usable() -> bool:
    """Brave serves only when enabled AND a key exists. Enabled but
    keyless degrades silently to the other sources (with a warning
    logged at engine start)."""
    return source_enabled("brave") and bool(brave_api_key())


def serper_api_key() -> str:
    """Serper key, from the environment only."""
    return os.environ.get("SERPER_API_KEY", "").strip()


def serper_usable() -> bool:
    return load_config()["serper_enabled"] and bool(serper_api_key())


def tavily_api_key() -> str:
    """Tavily key, from the environment only."""
    return os.environ.get("TAVILY_API_KEY", "").strip()


def tavily_usable() -> bool:
    return load_config()["tavily_enabled"] and bool(tavily_api_key())


def exa_api_key() -> str:
    """Exa key, from the environment only."""
    return os.environ.get("EXA_API_KEY", "").strip()


def exa_usable() -> bool:
    return load_config()["exa_enabled"] and bool(exa_api_key())


def state_dir() -> Path:
    """Where the cache and request log live: $THRIFTY_SEARCH_HOME, else
    ~/.cache/thrifty-search."""
    env = os.environ.get("THRIFTY_SEARCH_HOME")
    if env:
        return Path(env).expanduser()
    return Path.home() / ".cache" / "thrifty-search"


def route_enabled(name: str) -> bool:
    return load_config()["routes"][name]


def fallback_enabled(part: str = "enabled") -> bool:
    return load_config()["fallback"][part]


def deadline_seconds() -> int:
    return load_config()["deadline_seconds"]


def cache_ttl(kind: str):
    return load_config()["cache_ttl"].get(kind)


def fetch_max_chars() -> int:
    return load_config()["fetch_max_chars"]


def token_budget() -> int:
    return load_config()["token_budget"]
