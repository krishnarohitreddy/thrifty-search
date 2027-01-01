"""`thrifty-search feedback`: nothing leaves without review and "send"."""
import json
import os
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timezone
from io import StringIO
from urllib.parse import parse_qs, urlsplit
from unittest import mock

from offline_support import OfflineTest

from thrifty_search import cli, feedback, server


class FeedbackTest(OfflineTest):
    def setUp(self):
        super().setUp()
        self.patch(feedback, "_interactive", lambda: True)
        entry = {
            "query": "my secret question",
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "tool": "web_search", "approx_tokens": 120,
            "response": {
                "records": [{"url": "https://private.example/page"}],
                "notice": "free text answer",
                "meta": {"fallback": {"type": "none", "reason": "timeout"}},
            },
        }
        (self.tmp / "requests.jsonl").write_text(json.dumps(entry) + "\n")
        self.browser = self.patch(feedback.webbrowser, "open",
                                  mock.Mock(return_value=True))

    def run_feedback(self, *answers, args=("-m", "it broke")):
        self.out = StringIO()
        with mock.patch("builtins.input", side_effect=list(answers)), \
                redirect_stdout(self.out), redirect_stderr(self.out):
            return feedback.main(list(args))

    def sent(self):
        self.browser.assert_called_once()
        parts = urlsplit(self.browser.call_args.args[0])
        self.assertEqual(
            f"{parts.scheme}://{parts.netloc}{parts.path}", feedback.ISSUE_URL)
        query = parse_qs(parts.query)
        return query["title"][0], query["body"][0]

    def test_every_way_of_cancelling_sends_nothing(self):
        for answers in (("n", ""), ("n", "c"), ("n", "y"), ("n", "s"),
                        (EOFError,), ("n", KeyboardInterrupt),
                        ("y", KeyboardInterrupt)):
            with self.subTest(answers=answers):
                self.assertEqual(self.run_feedback(*answers), 0)
                self.assertIn("Nothing was sent", self.out.getvalue())
        self.browser.assert_not_called()

    def test_empty_message_sends_nothing(self):
        self.assertEqual(self.run_feedback("", args=()), 0)
        self.browser.assert_not_called()

    def test_without_a_terminal_sends_nothing(self):
        self.patch(feedback, "_interactive", lambda: False)
        self.assertEqual(self.run_feedback("n", "send"), 2)
        self.browser.assert_not_called()

    def test_sends_exactly_what_was_shown_without_query_by_default(self):
        self.assertEqual(self.run_feedback("n", "send"), 0)
        title, body = self.sent()
        self.assertIn(f"Title: {title}\n\n{body}\n", self.out.getvalue())
        self.assertIn("PUBLIC", self.out.getvalue())
        self.assertIn("web_search calls: 1", body)
        for private in ("my secret question", "private.example", "## One call"):
            self.assertNotIn(private, body)

    def test_call_metadata_and_query_are_separate_opt_ins(self):
        self.run_feedback("y", "1", "n", "send")
        body = self.sent()[1]
        self.assertIn("fallback reason: timeout", body)
        self.assertIn("had notice: True", body)
        for private in ("my secret question", "private.example", "free text"):
            self.assertNotIn(private, body)
        self.browser.reset_mock()
        self.run_feedback("y", "1", "y", "send")
        self.assertIn("query: my secret question", self.sent()[1])

    def test_edited_text_is_redacted_and_shown_before_sending(self):
        def editor(command, check):
            with open(command[-1], "w", encoding="utf-8") as fh:
                fh.write("New title\n\nsee /Users/someone/notes.txt\n")

        self.patch(feedback.subprocess, "run", mock.Mock(side_effect=editor))
        self.run_feedback("n", "e", "send")
        self.assertEqual(self.sent(), ("New title", "see [path removed]"))
        self.assertIn("see [path removed]", self.out.getvalue())

    def test_emptied_draft_and_failed_editor_send_nothing(self):
        def empty(command, check):
            open(command[-1], "w").close()

        run = self.patch(feedback.subprocess, "run",
                         mock.Mock(side_effect=empty))
        self.run_feedback("n", "e", "send")
        run.side_effect = OSError("no editor")
        self.run_feedback("n", "e", "")
        self.assertIn("text unchanged", self.out.getvalue())
        self.browser.assert_not_called()

    def test_too_long_is_not_truncated_or_sent(self):
        self.run_feedback("n", "send", "",
                          args=("-m", "word " * 3000))
        self.assertIn("Too long", self.out.getvalue())
        self.browser.assert_not_called()

    def test_prints_address_when_no_browser(self):
        self.browser.return_value = False
        self.run_feedback("n", "send")
        self.assertIn(feedback.ISSUE_URL + "?title=", self.out.getvalue())

    def test_redaction(self):
        os.environ["SERPER_API_KEY"] = "plainenvvalue"
        secrets = (
            "plainenvvalue", "sk-ant-abc123def456", "tvly-abcdefgh1234",
            "0123456789abcdef0123456789abcdef01234567",
            "123e4567-e89b-12d3-a456-426614174000", "hunter2hunter2",
            "/Users/jane/My Documents/tax.pdf", "~/notes/x", "/tmp/x",
            r"C:\Users\jane\x.txt", "file:///etc/passwd", "user:pw@",
        )
        text = feedback.redact(
            "plainenvvalue sk-ant-abc123def456 tvly-abcdefgh1234\n"
            "0123456789abcdef0123456789abcdef01234567\n"
            "123e4567-e89b-12d3-a456-426614174000\n"
            "password: hunter2hunter2\n"
            "at /Users/jane/My Documents/tax.pdf\nin ~/notes/x and /tmp/x\n"
            r"C:\Users\jane\x.txt" "\nfile:///etc/passwd\n"
            "https://user:pw@example.com/a/b")
        for secret in (*secrets, "Documents", "jane"):
            self.assertNotIn(secret, text)
        ordinary = ("web and/or product search, 24/7: see "
                    "https://example.com/docs/page and run /add")
        self.assertEqual(feedback.redact(ordinary), ordinary)

    def test_cli_command_and_no_mcp_tool(self):
        with mock.patch.object(feedback, "main", return_value=0) as run:
            self.assertEqual(cli.main(["feedback", "-m", "x"]), 0)
        run.assert_called_once_with(["-m", "x"])
        tools = server.mcp._tool_manager.list_tools()
        self.assertFalse([t.name for t in tools if "feedback" in t.name])


if __name__ == "__main__":
    unittest.main()
