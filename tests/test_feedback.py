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

from thrifty_search import cli, feedback, report, server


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

    def test_call_metadata_and_its_text_are_separate_opt_ins(self):
        self.run_feedback("y", "1", "n", "send")
        body = self.sent()[1]
        self.assertIn("fallback reason: timeout", body)
        self.assertIn("had notice: True", body)
        for private in ("my secret question", "private.example", "free text"):
            self.assertNotIn(private, body)
        self.browser.reset_mock()
        self.run_feedback("y", "1", "y", "send")
        body = self.sent()[1]
        for shown in ("my secret question", "private.example", "free text"):
            self.assertIn(shown, body)
            self.assertIn(shown, self.out.getvalue())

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


class PageLinkTest(OfflineTest):
    def link(self, include_text, query="my question", tool="web_search",
             **response):
        call = report.parse_line(json.dumps({
            "query": query, "tool": tool, "approx_tokens": 50,
            "timestamp": "2027-01-01T12:00:00+00:00", "response": response}))
        url = feedback.page_link(call, include_text)
        self.assertTrue(url.startswith(feedback.ISSUE_URL + "?"))
        self.assertLessEqual(len(url), feedback.MAX_URL_CHARS)
        fields = parse_qs(urlsplit(url).query)
        return fields["title"][0], fields["body"][0]

    def test_question_and_answer_only_in_the_link_that_says_so(self):
        response = {"records": [{"title": "the answer"}], "notice": "a notice"}
        title, body = self.link(False, **response)
        self.assertEqual(title, "Feedback: web_search")
        self.assertIn("records returned: 1", body)
        for private in ("my question", "the answer", "a notice"):
            self.assertNotIn(private, body)
        body = self.link(True, **response)[1]
        for shown in ("my question", "the answer", "a notice"):
            self.assertIn(shown, body)

    def test_general_link_describes_no_search(self):
        body = parse_qs(urlsplit(feedback.page_link()).query)["body"][0]
        self.assertIn(feedback.PROMPT, body)
        self.assertNotIn("## One call", body)
        self.assertNotIn("calls:", body)

    def test_long_text_is_shortened_to_fit(self):
        body = self.link(True, query="\u00e9 why " * 2000, records=[
            {"title": "\u6771\u4eac " * 3000}])[1]
        self.assertEqual(body.count("[shortened]"), 2)
        self.assertEqual(body.count("```"), 4)

    def test_text_cannot_leave_its_block(self):
        body = self.link(True, records=[{"title": "```` @someone <b>x</b>"}])[1]
        answer = body.split("## Answer")[1].strip()
        fence = answer.split("text")[0]
        self.assertEqual(fence, "`" * 5)
        self.assertTrue(answer.endswith("\n" + fence))

    def test_keys_and_paths_are_removed_even_where_the_cut_falls(self):
        key = "tvly-abcdefgh1234567890"
        for pad in range(3960, 4000, 7):
            body = self.link(True, query="see /Users/jane/x.txt",
                             notice="a" + " b" * (pad // 2) + " " + key)[1]
            self.assertNotIn("tvly", body)
            self.assertNotIn("jane", body)

    def test_odd_log_values_still_make_a_link(self):
        title, body = self.link(True, query="\ud800", tool="<odd tool>",
                                records="not a list")
        self.assertEqual(title, "Feedback: thrifty-search")
        self.assertNotIn("odd tool", body)


if __name__ == "__main__":
    unittest.main()
