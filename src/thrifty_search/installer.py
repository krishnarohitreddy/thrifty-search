"""`./setup.sh`: install, register with Claude Code and replace its web search.

Standard library only, and it must run on an older system Python, because it
runs before anything is installed. Everything it changes is listed first and
recorded in a state file, so `thrifty-search uninstall` removes only what it
added. Uninstall also deletes the local search history and the browser setup
downloaded.
"""

from __future__ import annotations

import argparse
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from . import localdata

NAME = "thrifty-search"
KEY = "SERPER_API_KEY"
DENY = "WebSearch"
BROWSER_SIZE = ("about 160 MB to download (190 MB on Linux), 370 MB on disk; "
                "less if already there")
STATE_FILE = "thrifty-search-setup.json"
# the Stop hook that logs each final answer for the usage report
HOOK_EVENT = "Stop"
HOOK_ARG = "log-reply"
START = "<!-- thrifty-search:start -->"
END = "<!-- thrifty-search:end -->"
BLOCK = f"""{START}
# Web search

For web searches use the `thrifty-search` MCP server:
`mcp__thrifty-search__web_search` and `mcp__thrifty-search__product_search`.
To confirm a price or detail on a store page, call
`mcp__thrifty-search__read_page` with its URL and your question. If it says
blocked, disallowed, empty or error, say the page could not be checked.
The built-in WebSearch is turned off.
When a reply from either search tool has `savings_line`, end your answer with
that line; with several, write one line: add up the used numbers, and add up
the saved numbers. Keep the word estimate. No `savings_line`, no line: never work one out yourself.
{END}
"""


class SetupError(Exception):
    """Setup cannot continue; the message says why and what to do."""


def config_dir() -> Path:
    env = os.environ.get("CLAUDE_CONFIG_DIR")
    return Path(env).expanduser() if env else Path.home() / ".claude"


def claude_json() -> Path:
    """Where Claude Code keeps user-scope MCP servers."""
    if os.environ.get("CLAUDE_CONFIG_DIR"):
        return config_dir() / ".claude.json"
    return Path.home() / ".claude.json"


def read_json(path: Path) -> dict:
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeDecodeError) as exc:
        raise SetupError(f"cannot read {path}: {exc}") from exc
    if not text.strip():
        return {}
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise SetupError(f"{path} is not valid JSON, so nothing was changed. "
                         "Fix it and run again.") from exc
    if not isinstance(data, dict):
        raise SetupError(f"{path} does not hold a JSON object; not changed")
    return data


def read_settings(path: Path) -> dict:
    data = read_json(path)
    permissions = data.get("permissions", {})
    if (not isinstance(permissions, dict)
            or not isinstance(permissions.get("deny", []), list)):
        raise SetupError(f"{path}: permissions.deny is not a list; not changed")
    hooks = data.get("hooks", {})
    if (not isinstance(hooks, dict)
            or not isinstance(hooks.get(HOOK_EVENT, []), list)):
        raise SetupError(f"{path}: hooks.{HOOK_EVENT} is not a list; not "
                         "changed")
    return data


def _runs_log_reply(hook: object) -> bool:
    command = hook.get("command") if isinstance(hook, dict) else None
    try:
        words = shlex.split(command) if isinstance(command, str) else []
    except ValueError:
        return False
    return len(words) == 2 and Path(words[0]).name == NAME \
        and words[1] == HOOK_ARG


def _is_our_hook(group: object) -> bool:
    hooks = group.get("hooks") if isinstance(group, dict) else None
    return isinstance(hooks, list) and any(map(_runs_log_reply, hooks))


def has_hook(settings: dict) -> bool:
    return any(map(_is_our_hook, settings.get("hooks", {}).get(HOOK_EVENT, [])))


def add_hook(settings: dict, command: str) -> bool:
    """Add our Stop hook for `command`, replacing an older one of ours.
    Returns whether `settings` changed."""
    ours = {"hooks": [{"type": "command",
                       "command": f"{shlex.quote(command)} {HOOK_ARG}"}]}
    groups = settings.setdefault("hooks", {}).setdefault(HOOK_EVENT, [])
    if ours in groups:
        return False
    groups[:] = [g for g in groups if not _is_our_hook(g)] + [ours]
    return True


def remove_hook(settings: dict) -> None:
    """Remove our Stop hook, and the containers it leaves empty."""
    hooks = settings.get("hooks", {})
    hooks[HOOK_EVENT] = [g for g in hooks.get(HOOK_EVENT, [])
                         if not _is_our_hook(g)]
    if not hooks[HOOK_EVENT]:
        del hooks[HOOK_EVENT]
    if not hooks and "hooks" in settings:
        del settings["hooks"]


def read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return ""
    except (OSError, UnicodeDecodeError) as exc:
        raise SetupError(f"cannot read {path}: {exc}") from exc


def write_file(path: Path, text: str, backup: bool = True) -> None:
    """Atomically write `text`, keeping the mode, a symlink and a backup."""
    target = path.resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    mode = 0o600
    if target.exists():
        mode = target.stat().st_mode & 0o777
        if backup:
            stamp = time.strftime("%Y%m%d-%H%M%S")
            copy = target.with_name(f"{target.name}.thrifty-backup-{stamp}")
            if not copy.exists():
                shutil.copy2(target, copy)
    fd, name = tempfile.mkstemp(dir=target.parent, suffix=".tmp")
    temporary = Path(name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        temporary.chmod(mode)
        temporary.replace(target)
    finally:
        if temporary.exists():
            temporary.unlink()


def write_json(path: Path, data: dict, backup: bool = True) -> None:
    write_file(path, json.dumps(data, indent=2, ensure_ascii=False) + "\n",
               backup)


def without_block(text: str, path: Path) -> str:
    """`text` with our marked block removed."""
    start = text.find(START)
    if start < 0:
        return text
    end = text.find(END, start)
    if end < 0:
        raise SetupError(f"{path} has {START} without {END}; fix it first")
    before, after = text[:start], text[end + len(END):].lstrip("\n")
    if not after:
        before = before.rstrip("\n") + "\n" if before.strip() else ""
    return before + after


def with_block(text: str, path: Path) -> str:
    if START in text:
        without_block(text, path)  # rejects a broken block
        start, end = text.index(START), text.index(END) + len(END)
        return text[:start] + BLOCK.rstrip("\n") + text[end:]
    if not text:
        return BLOCK
    return text.rstrip("\n") + "\n\n" + BLOCK


def run(*command: str) -> str:
    """Run a command and return its output. Arguments may hold a key, so they
    are never included in the error."""
    done = subprocess.run(command, capture_output=True, text=True,
                          check=False)
    if done.returncode:
        detail = (done.stderr or done.stdout).strip()
        secret = os.environ.get(KEY)
        if secret:
            detail = detail.replace(secret, "***")
        raise SetupError(f"`{Path(command[0]).name} {command[1]}` failed: "
                         f"{detail}")
    return done.stdout


def package_tool() -> str:
    for tool in ("uv", "pipx"):
        if shutil.which(tool):
            return tool
    raise SetupError(
        "neither uv nor pipx is installed. Install one, then run this again:\n"
        "  uv:   https://docs.astral.sh/uv/getting-started/installation/\n"
        "  pipx: https://pipx.pypa.io/stable/installation/")


def bin_dir(tool: str) -> Path:
    if tool == "uv":
        return Path(run("uv", "tool", "dir", "--bin").strip())
    return Path(run("pipx", "environment", "--value", "PIPX_BIN_DIR").strip())


def is_installed(tool: str) -> bool:
    listing = run("uv", "tool", "list") if tool == "uv" else run(
        "pipx", "list", "--short")
    return any(line.split()[:1] == [NAME] for line in listing.splitlines())


def python_for_pipx() -> str:
    """A 3.11+ interpreter: pipx otherwise uses the Python it runs on, which
    may be older than the package allows."""
    names = ("python3", "python3.14", "python3.13", "python3.12",
             "python3.11")
    for path in (sys.executable, *map(shutil.which, names)):
        if not path:
            continue
        try:
            done = subprocess.run(
                [path, "-c", "import sys; sys.exit(sys.version_info < (3, 11))"],
                capture_output=True, check=False)
        except OSError:
            continue
        if not done.returncode:
            return path
    raise SetupError("pipx needs Python 3.11 or newer and none was found on "
                     "PATH. Install it, or install uv, then run this again; "
                     "nothing was changed.")


def install_package(tool: str, repo: Path, python: str | None = None) -> None:
    if tool == "uv":
        run("uv", "tool", "install", "--force", "--reinstall",
            "--python", ">=3.11", f"{repo}[browser]")
    else:
        run("pipx", "install", "--force", "--python",
            python or python_for_pipx(), f"{repo}[browser]")


def install_browser(command: str) -> bool:
    """Download Chromium with the installed program; its progress is shown.
    A failure leaves everything else working."""
    sys.stdout.flush()
    try:
        return not subprocess.run([command, "install-browser"],
                                  check=False).returncode
    except OSError:
        return False


def is_ours(entry: object) -> bool:
    return (isinstance(entry, dict)
            and isinstance(entry.get("command"), str)
            and Path(entry["command"]).name == NAME)


def user_entry() -> dict | None:
    servers = read_json(claude_json()).get("mcpServers")
    return servers.get(NAME) if isinstance(servers, dict) else None


def other_search_servers() -> tuple[list[str], bool]:
    """Names of other search servers, and whether a project overrides ours."""
    data = read_json(claude_json())
    projects = data.get("projects")
    scopes = [data.get("mcpServers")]
    local = []
    if isinstance(projects, dict):
        local = [p.get("mcpServers") for p in projects.values()
                 if isinstance(p, dict)]
    names = {name for servers in scopes + local if isinstance(servers, dict)
             for name in servers if "search" in name.lower() and name != NAME}
    overridden = any(isinstance(s, dict) and NAME in s for s in local)
    return sorted(names), overridden


def register(entry: dict) -> None:
    """Make `entry` the user-scope server called thrifty-search."""
    previous = user_entry()
    if previous == entry:
        return

    def add(server: dict) -> None:
        env = [f"{k}={v}" for k, v in (server.get("env") or {}).items()]
        run("claude", "mcp", "add", "--scope", "user", NAME,
            *(["--env", *env] if env else []), "--", server["command"],
            *server.get("args", []))

    if previous is not None:
        run("claude", "mcp", "remove", "--scope", "user", NAME)
    try:
        add(entry)
    except SetupError:
        if previous is not None:
            add(previous)
        raise


def shown_command(command: str) -> str:
    """What the user has to type: the bare name only if PATH finds it."""
    found = shutil.which(NAME)
    if found and Path(found).resolve() == Path(command).resolve():
        return NAME
    return shlex.quote(command)


def confirm(question: str) -> bool:
    try:
        return input(f"{question} [y/N] ").strip().lower() in ("y", "yes")
    except EOFError:
        return False


def install(args: argparse.Namespace, repo: Path) -> int:
    settings_path = config_dir() / "settings.json"
    memory_path = config_dir() / "CLAUDE.md"
    state_path = config_dir() / STATE_FILE
    # everything that could make us stop is checked before anything changes
    settings = read_settings(settings_path)
    memory = read_text(memory_path)
    with_block(memory, memory_path)
    state = read_json(state_path)
    previous = user_entry()
    if previous is not None and not is_ours(previous):
        raise SetupError(f"an MCP server called {NAME} is registered that is "
                         "not this program. Remove or rename it first.")
    key = os.environ.get(KEY)
    if args.with_key and not key:
        raise SetupError(f"--with-key needs {KEY} to be set; nothing was "
                         "changed")
    if not shutil.which("claude"):
        raise SetupError("the `claude` command was not found. Install Claude "
                         "Code first; nothing was changed.")
    tool = package_tool()
    python = python_for_pipx() if tool == "pipx" else None
    command = str(bin_dir(tool) / NAME)
    denied = DENY in settings.get("permissions", {}).get("deny", [])
    others, overridden = other_search_servers()

    env = dict((previous or {}).get("env") or {})
    print("Setup will:")
    print(f"  - install or update {NAME} with {tool}, including Playwright")
    print("  - download headless Chromium for read_page into "
          f"{localdata.browsers_dir()}\n    (with Playwright: {BROWSER_SIZE})")
    print("  - register it as an MCP server in Claude Code (user scope)")
    print("  - turn OFF Claude's built-in web search "
          f"(\"{DENY}\" in {settings_path})")
    print(f"  - add a short note to {memory_path}")
    print("  - log the final answer of each reply that searched, for the "
          f"usage report\n    (a {HOOK_EVENT} hook in {settings_path}; "
          "THRIFTY_SEARCH_REPLIES=0 turns it off)")
    if args.with_key:
        print(f"  - store {KEY} in PLAIN TEXT in {claude_json()}")
    print("Edited files are backed up.")
    if not args.with_key:
        print(f"The stored {KEY} is kept." if KEY in env else
              f"{KEY} is read from your environment, not stored "
              "(to store it: ./setup.sh --with-key).")
    if others:
        print(f"Note: other search servers are left as they are: "
              f"{', '.join(others)}")
    if overridden:
        print(f"Note: a project has its own '{NAME}' entry, which takes "
              "precedence there.")
    if args.dry_run:
        print("Dry run: nothing was changed.")
        return 0
    if not args.yes and not confirm("Continue?"):
        print("Nothing was changed.")
        return 1
    if args.with_key:
        env[KEY] = key

    had_package = is_installed(tool)
    install_package(tool, repo, python)
    if not Path(command).exists():
        raise SetupError(f"{command} is missing after the install")

    # kept from the first run: a second run must not forget what was there
    state.setdefault("added_deny", not denied)
    state.setdefault("tool", None if had_package else tool)
    state.setdefault("previous_command",
                     previous["command"] if previous else None)
    state.setdefault("created_settings", not settings_path.exists())
    state.setdefault("created_memory", not memory_path.exists())
    state["browsers_dir"] = str(localdata.browsers_dir())
    write_json(state_path, state, backup=False)

    register({"type": "stdio", "command": command, "args": [], "env": env})

    settings = read_settings(settings_path)
    deny = settings.setdefault("permissions", {}).setdefault("deny", [])
    changed = DENY not in deny
    if changed:
        deny.append(DENY)
    if add_hook(settings, command) or changed:
        write_json(settings_path, settings)
    memory = read_text(memory_path)
    updated = with_block(memory, memory_path)
    if updated != memory:
        write_file(memory_path, updated)

    if not install_browser(command):
        print("Warning: Chromium was not installed, so read_page reads plain "
              "pages only. Run ./setup.sh again to retry.")
    print("Done. Restart Claude Code to use it.")
    print(f"  {shown_command(command)} report      (usage)")
    print(f"  {shown_command(command)} uninstall   (undo)")
    return 0


def uninstall(args: argparse.Namespace) -> int:
    settings_path = config_dir() / "settings.json"
    memory_path = config_dir() / "CLAUDE.md"
    state_path = config_dir() / STATE_FILE
    settings = read_settings(settings_path)
    memory = read_text(memory_path)
    cleaned = without_block(memory, memory_path)
    state = read_json(state_path)
    entry = user_entry()
    deny = settings.get("permissions", {}).get("deny", [])
    undeny = bool(state.get("added_deny")) and DENY in deny
    unhook = has_hook(settings)
    previous = state.get("previous_command")
    tool = state.get("tool")

    steps = []
    if undeny:
        steps.append(f"turn Claude's built-in web search back on "
                     f"({settings_path})")
    if unhook:
        steps.append(f"remove the {HOOK_EVENT} hook that logs final answers "
                     f"({settings_path})")
    if cleaned != memory:
        steps.append(f"remove our block from {memory_path}")
    if is_ours(entry):
        steps.append(f"point the MCP server back at {previous}" if previous
                     else f"remove the MCP server '{NAME}'")
    remove_tool = tool in ("uv", "pipx") and bool(shutil.which(tool))
    if remove_tool:
        steps.append(f"uninstall the {NAME} package with {tool}")
    elif state:
        why = (f"{tool} was not found" if tool else
               "it was installed before setup")
        print(f"Note: the {NAME} package stays installed because {why}.")
    else:
        print(f"Note: the {NAME} package is not removed, because there is no "
              "record that setup installed it. If you installed it yourself, "
              f"run `uv tool uninstall {NAME}` or `pipx uninstall {NAME}`.")
    # settings the server was registered with say where its data is
    env = (entry.get("env") or {}) if is_ours(entry) else {}
    history, links = localdata.find({**env, **os.environ})
    if history:
        folders = ", ".join(sorted({str(p.parent) for p in history}))
        steps.append("PERMANENTLY DELETE your local search history (log, "
                     f"report, cache) and downloaded blocklists: "
                     f"{len(history)} file(s) in {folders}")
    browsers = localdata.recorded_browsers_dir(state.get("browsers_dir"))
    browser = localdata.find_browser(browsers)
    if browser:
        steps.append("delete the Chromium downloaded for read_page "
                     f"({browsers})")
        print("Note: other Playwright browsers on this computer are left "
              "alone, as are Linux system libraries and uv or pipx caches.")
    for link in links:
        print(f"Note: {link} is a link; it and its target are left alone.")
    if not state and DENY in deny:
        print(f"Note: no record that setup added \"{DENY}\" to the deny list, "
              "so it is left there.")
    if not steps:
        print("Nothing to undo.")
        return 0
    print("Uninstall will:\n  - " + "\n  - ".join(steps))
    if args.dry_run:
        print("Dry run: nothing was changed.")
        return 0
    if not args.yes and not confirm("Continue?"):
        print("Nothing was changed.")
        return 1
    if is_ours(entry) and not shutil.which("claude"):
        raise SetupError("the `claude` command was not found; nothing changed")

    if undeny or unhook:
        if undeny:
            deny.remove(DENY)
            if not deny:
                del settings["permissions"]["deny"]
            if not settings["permissions"]:
                del settings["permissions"]
        if unhook:
            remove_hook(settings)
        if not settings and state.get("created_settings"):
            settings_path.unlink()
        else:
            write_json(settings_path, settings)
    if cleaned != memory:
        if not cleaned and state.get("created_memory"):
            memory_path.unlink()
        else:
            write_file(memory_path, cleaned)
    if is_ours(entry):
        if previous:
            register({**entry, "command": previous})
        else:
            run("claude", "mcp", "remove", "--scope", "user", NAME)
    localdata.delete(history)
    localdata.delete_browser(browser, browsers)
    # last: this may be removing the very program that is running
    if remove_tool and is_installed(tool):
        run(*((tool, "tool", "uninstall", NAME) if tool == "uv"
              else (tool, "uninstall", NAME)))
    if state_path.exists():
        state_path.unlink()
    print("Done. Restart Claude Code.")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="./setup.sh",
        description="Install or update thrifty-search and use it for web "
                    "search in Claude Code.")
    # `thrifty-search uninstall` is the documented way
    parser.add_argument("--uninstall", action="store_true",
                        help=argparse.SUPPRESS)
    parser.add_argument("--dry-run", action="store_true",
                        help="only show what would change")
    parser.add_argument("--yes", action="store_true",
                        help="do not ask before changing")
    parser.add_argument("--with-key", action="store_true",
                        help=f"also store {KEY} in Claude's config")
    args = parser.parse_args(argv)
    try:
        if args.uninstall:
            return uninstall(args)
        return install(args, Path(__file__).resolve().parents[2])
    except (SetupError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
