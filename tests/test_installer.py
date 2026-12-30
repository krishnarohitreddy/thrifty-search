"""setup.sh against a temporary home with fake `claude` and `uv`."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).parents[1]

FAKE_CLAUDE = '''
import json, os, sys
from pathlib import Path
root = os.environ.get("CLAUDE_CONFIG_DIR") or os.environ["HOME"]
path = Path(root) / ".claude.json"
data = json.loads(path.read_text()) if path.exists() else {}
servers = data.setdefault("mcpServers", {})
args = sys.argv[1:]
assert args[2:4] == ["--scope", "user"], args
if args[1] == "remove":
    del servers[args[4]]
else:
    cut = args.index("--")
    env = args[6:cut] if "--env" in args[:cut] else []
    assert args[4] not in servers, "already exists"
    servers[args[4]] = {"type": "stdio", "command": args[cut + 1],
                        "args": args[cut + 2:],
                        "env": dict(item.split("=", 1) for item in env)}
path.write_text(json.dumps(data))
'''

FAKE_UV = '''
import os, sys
from pathlib import Path
bin_dir = Path(os.environ["HOME"]) / "bin"
command = bin_dir / "thrifty-search"
args = sys.argv[1:]
if args[:3] == ["tool", "dir", "--bin"]:
    print(bin_dir)
elif args[:2] == ["tool", "list"]:
    print("thrifty-search v0.1.0" if command.exists() else "")
elif args[:2] == ["tool", "install"]:
    bin_dir.mkdir(exist_ok=True)
    command.write_text("")
elif args[:2] == ["tool", "uninstall"]:
    command.unlink()
'''


class SetupTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.fake = self.home / "fake"
        self.fake.mkdir()
        (self.fake / "python3").symlink_to(sys.executable)
        self.add_fake("claude", FAKE_CLAUDE)
        self.add_fake("uv", FAKE_UV)
        self.config = self.home / ".claude"
        self.settings = self.config / "settings.json"
        self.memory = self.config / "CLAUDE.md"
        self.claude_json = self.home / ".claude.json"
        self.env = {"HOME": str(self.home),
                    "PATH": f"{self.fake}:/usr/bin:/bin"}

    def add_fake(self, name, code):
        path = self.fake / name
        path.write_text(f"#!{sys.executable}\n{code}")
        path.chmod(0o755)

    def setup_sh(self, *args, answers=""):
        return subprocess.run([str(ROOT / "setup.sh"), *args], env=self.env,
                              input=answers, capture_output=True, text=True,
                              timeout=60, check=False)

    def ok(self, *args, **kwargs):
        done = self.setup_sh(*args, **kwargs)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        return done.stdout

    def seed(self, settings=None, memory=None, servers=None):
        self.config.mkdir(exist_ok=True)
        if settings is not None:
            self.settings.write_text(json.dumps(settings))
        if memory is not None:
            self.memory.write_text(memory)
        if servers is not None:
            self.claude_json.write_text(json.dumps({"mcpServers": servers}))

    def servers(self):
        return json.loads(self.claude_json.read_text())["mcpServers"]

    def deny(self):
        return json.loads(self.settings.read_text())["permissions"]["deny"]

    def files(self):
        return {p: p.read_bytes() for p in self.home.rglob("*")
                if p.is_file() and not p.is_symlink()}

    def test_install_twice_then_uninstall_restores(self):
        original = {"model": "x", "permissions": {"allow": ["Read"],
                                                  "deny": ["Bash"]}}
        other = {"llm-search": {"command": "/x/other", "args": []}}
        self.seed(original, "# Mine\n", other)
        out = self.ok("--yes")
        self.assertIn("llm-search", out)
        self.ok("--yes")
        self.assertEqual(self.deny(), ["Bash", "WebSearch"])
        self.assertEqual(self.memory.read_text().count("thrifty-search:start"), 1)
        self.assertEqual(self.servers()["thrifty-search"]["command"],
                         str(self.home / "bin" / "thrifty-search"))
        self.assertTrue(list(self.config.glob("settings.json.thrifty-backup-*")))
        self.ok("--uninstall", "--yes")
        self.assertEqual(json.loads(self.settings.read_text()), original)
        self.assertEqual(self.memory.read_text(), "# Mine\n")
        self.assertEqual(self.servers(), other)
        self.assertFalse((self.home / "bin" / "thrifty-search").exists())

    def test_fresh_home_is_left_without_our_files(self):
        self.ok("--yes")
        self.ok("--uninstall", "--yes")
        self.assertFalse(self.settings.exists() or self.memory.exists())

    def test_existing_deny_survives_uninstall(self):
        self.seed({"permissions": {"deny": ["WebSearch"]}})
        self.ok("--yes")
        self.ok("--yes")
        self.ok("--uninstall", "--yes")
        self.assertEqual(self.deny(), ["WebSearch"])

    def test_invalid_json_changes_nothing(self):
        self.seed()
        self.settings.write_text("{not json")
        before = self.files()
        for args in (("--yes",), ("--uninstall", "--yes")):
            done = self.setup_sh(*args)
            self.assertEqual(done.returncode, 1)
            self.assertIn("not valid JSON", done.stderr)
        self.assertEqual(self.files(), before)

    def test_dry_run_and_declining_change_nothing(self):
        self.seed({}, "# Mine\n")
        before = self.files()
        self.assertIn("Dry run", self.ok("--dry-run"))
        self.assertEqual(self.setup_sh(answers="n\n").returncode, 1)
        self.assertEqual(self.setup_sh().returncode, 1)  # no terminal
        self.assertEqual(self.files(), before)

    def test_one_question_and_none_with_yes(self):
        self.env["SERPER_API_KEY"] = "secret-value"
        self.assertEqual(self.ok(answers="y\n").count("[y/N]"), 1)
        for args in (("--yes",), ("--yes", "--with-key")):
            self.assertNotIn("[y/N]", self.ok(*args))

    def test_key_is_stored_only_with_flag_and_never_printed(self):
        self.env["SERPER_API_KEY"] = "secret-value"
        out = self.ok("--yes")
        self.assertEqual(self.servers()["thrifty-search"]["env"], {})
        self.assertIn("./setup.sh --with-key", out)
        self.assertNotIn("secret-value", out)
        out = self.ok("--yes", "--with-key")
        self.assertIn("PLAIN TEXT", out)
        self.assertNotIn("secret-value", out)
        stored = {"SERPER_API_KEY": "secret-value"}
        self.assertEqual(self.servers()["thrifty-search"]["env"], stored)
        del self.env["SERPER_API_KEY"]
        self.assertIn("is kept", self.ok("--yes"))
        self.assertEqual(self.servers()["thrifty-search"]["env"], stored)

    def test_with_key_but_no_key_changes_nothing(self):
        done = self.setup_sh("--yes", "--with-key")
        self.assertEqual(done.returncode, 1)
        self.assertIn("SERPER_API_KEY", done.stderr)
        self.assertFalse(self.claude_json.exists() or self.settings.exists())

    def test_done_message_uses_the_bare_name_only_if_on_path(self):
        command = self.home / "bin" / "thrifty-search"
        self.assertIn(f"{command} report", self.ok("--yes"))
        command.chmod(0o755)
        self.env["PATH"] += f":{command.parent}"
        self.assertIn("\n  thrifty-search report", self.ok("--yes"))

    def command(self, *args):
        """`thrifty-search ...`, run from outside the clone."""
        return subprocess.run(
            [sys.executable, "-m", "thrifty_search", *args], cwd=self.home,
            env={**self.env, "PYTHONPATH": str(ROOT / "src")},
            stdin=subprocess.DEVNULL, capture_output=True, text=True,
            timeout=60, check=False)

    def test_uninstall_command(self):
        self.ok("--yes")
        done = self.command("uninstall", "--yes")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.servers(), {})
        self.assertFalse(self.settings.exists() or self.memory.exists())
        self.assertFalse((self.home / "bin" / "thrifty-search").exists())

    def test_uninstall_keeps_a_package_setup_did_not_install(self):
        command = self.home / "bin" / "thrifty-search"
        command.parent.mkdir()
        command.write_text("")
        self.ok("--yes")
        self.assertIn("stays installed", self.command("uninstall", "--yes").stdout)
        self.assertTrue(command.exists())

    def test_help_lists_only_the_commands(self):
        out = self.command("--help").stdout
        for word in ("report", "reset", "uninstall"):
            self.assertIn(word, out)
        self.assertNotIn("--transport", out)
        self.assertEqual(self.command("nonsense").returncode, 2)
        self.assertFalse((self.home / ".cache").exists())

    def test_config_dir_is_respected(self):
        self.config = self.home / "elsewhere"
        self.env["CLAUDE_CONFIG_DIR"] = str(self.config)
        self.ok("--yes")
        self.assertTrue((self.config / "settings.json").exists())
        self.assertTrue((self.config / ".claude.json").exists())
        self.assertFalse((self.home / ".claude").exists())

    def test_foreign_entry_or_missing_tools_change_nothing(self):
        self.seed(servers={"thrifty-search": {"command": "/x/unrelated"}})
        before = self.files()
        self.assertIn("not this program", self.setup_sh("--yes").stderr)
        self.assertEqual(self.files(), before)
        self.claude_json.unlink()
        (self.fake / "uv").unlink()
        self.assertIn("neither uv nor pipx", self.setup_sh("--yes").stderr)
        (self.fake / "claude").unlink()
        self.assertIn("claude", self.setup_sh("--yes").stderr)
        self.assertFalse(self.settings.exists())


if __name__ == "__main__":
    unittest.main()
