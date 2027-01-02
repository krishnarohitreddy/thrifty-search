"""The final answer of a Claude Code turn, logged by the Stop hook."""
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from thrifty_search import feedback, replies, report, request_log


def said(text, ts="2027-01-02T15:00:00Z"):
    return {"type": "user", "timestamp": ts,
            "message": {"role": "user", "content": text}}


def answered(*blocks, ts="2027-01-02T15:00:10Z"):
    return {"type": "assistant", "timestamp": ts,
            "message": {"role": "assistant", "content": list(blocks)}}


def text(t):
    return {"type": "text", "text": t}


def tool(name, **given):
    return {"type": "tool_use", "id": "t", "name": name, "input": given}


def result():
    return {"type": "user", "message": {"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": "t", "content": "x"}]}}


SEARCH = "mcp__thrifty-search__web_search"


class TurnTest(unittest.TestCase):
    def test_the_answer_is_the_text_after_the_last_call(self):
        turn, = replies.turns([
            said("who is the president of gaza"),
            answered(text("Let me search."), tool(SEARCH)), result(),
            answered(text("One more."), tool(SEARCH)), result(),
            answered(text("Gaza has no president."), text("Savings line."),
                     ts="2027-01-02T15:00:30Z")])
        self.assertTrue(turn.searched)
        self.assertEqual(turn.question, "who is the president of gaza")
        self.assertEqual(turn.answer, ["Gaza has no president.",
                                       "Savings line."])
        self.assertEqual(turn.timestamp, "2027-01-02T15:00:30Z")

    def test_a_message_sent_mid_turn_starts_a_new_one(self):
        first, second = replies.turns([
            said("fix the report"), answered(tool("Bash")), result(),
            {"type": "attachment", "attachment": {
                "type": "queued_command", "prompt": "did iran retaliate?"}},
            answered(tool(SEARCH)), result(), answered(text("Yes."))])
        self.assertFalse(first.searched)
        self.assertEqual((second.question, second.answer, second.searched),
                         ("did iran retaliate?", ["Yes."], True))

    def test_slash_commands_meta_and_side_chains_are_not_questions(self):
        got = list(replies.turns([
            said("<command-name>/mcp</command-name>"),
            {**said("caveat"), "isMeta": True},
            {**said("agent task"), "isSidechain": True},
            said("real question"), answered(text("ok"))]))
        self.assertEqual([t.question for t in got], ["real question"])


    def test_a_compacted_session_keeps_the_question(self):
        turn, = replies.turns([
            said("who?"), answered(tool(SEARCH)), result(),
            {**said("This session is being continued"),
             "isCompactSummary": True},
            answered(text("them"))])
        self.assertEqual((turn.question, turn.answer), ("who?", ["them"]))

    def test_only_claude_codes_own_tags_are_skipped(self):
        for content, question in (
                ("<div> is not centred, why?", "<div> is not centred, why?"),
                ("<command-message>news</command-message>\n<command-name>/news"
                 "</command-name>\n<command-args>on iran</command-args>",
                 "/news on iran"),
                ([text("<ide_opened_file>a.py</ide_opened_file>"),
                  text("what is this?")], "what is this?")):
            turn, = replies.turns([said(content), answered(text("ok"))])
            self.assertEqual(turn.question, question)


class HookTest(unittest.TestCase):
    def setUp(self):
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.log = tmp / "requests.jsonl"
        self.transcript = tmp / "session.jsonl"
        self.enterContext(mock.patch.dict(
            os.environ, {"THRIFTY_SEARCH_LOG": str(self.log)}))
        self.enterContext(mock.patch.object(replies, "_WAIT_S", 0.2))
        os.environ.pop("THRIFTY_SEARCH_TRACE", None)
        os.environ.pop(replies.REPLIES_ENV, None)

    def write(self, *entries):
        self.transcript.write_text(
            "".join(json.dumps(e) + "\n" for e in entries) + "not json\n")

    def hook(self, **given):
        stdin = io.StringIO(json.dumps(
            {"hook_event_name": "Stop", **given,
             "transcript_path": str(self.transcript)}))
        with mock.patch("sys.stdin", stdin):
            return replies.main([])

    def test_a_turn_that_searched_is_logged(self):
        self.write(said("q?"), answered(tool(SEARCH)), result(),
                   answered(text("the answer")))
        self.assertEqual(self.hook(), 0)
        line = json.loads(self.log.read_text())
        self.assertEqual((line["tool"], line["query"], line["response"]),
                         ("reply", "q?", {"text": "the answer"}))
        self.assertEqual(line["timestamp"], "2027-01-02T15:00:10Z")

    def test_the_searches_are_named_as_the_server_logged_them(self):
        from thrifty_search import server
        url = "https://user:pw@example.org/a?token=x"
        page = {"status": "blocked", "url": url, "via": "plain",
                "meta": {"cache_hit": False}}
        with mock.patch.object(server.readpage, "read", return_value=page):
            server._read_page(url, "price?", 800)
        logged = json.loads(self.log.read_text())
        self.log.unlink()
        self.write(said("q?"), answered(
            tool(SEARCH, query="a", user_question="x"),
            tool("mcp__thrifty-search__read_page", url=url,
                 question="price?"),
            tool("mcp__thrifty-search__cache_stats")), result(),
            answered(text("the answer")))
        self.hook()
        line = json.loads(self.log.read_text())
        self.assertEqual(line["calls"], [["web_search", "a"],
                                         ["read_page", logged["query"]]])
        self.assertNotIn("pw", json.dumps(line))
        self.assertEqual(line["asked_at"], "2027-01-02T15:00:00Z")

    def test_a_transcript_that_lags_behind_loses_nothing(self):
        for late in ((), (answered(text("One more."), tool(SEARCH)),)):
            # the last message is missing, or only text before a call is there
            self.write(said("q?"), answered(text("Hm."), tool(SEARCH)),
                       result(), *late)
            self.hook(last_assistant_message="the answer")
            line = json.loads(self.log.read_text())
            self.assertEqual(line["response"], {"text": "the answer"})
            self.log.unlink()

    def test_the_whole_answer_is_kept_once_the_transcript_has_it(self):
        self.write(said("q?"), answered(tool(SEARCH)), result(),
                   answered(text("part one")), answered(text("part two")))
        self.hook(last_assistant_message="part two\n")
        self.assertEqual(json.loads(self.log.read_text())["response"]["text"],
                         "part one\n\npart two")

    def test_a_long_answer_is_shortened_not_gutted(self):
        for letter in ("x", "\u0939"):
            self.write(said("q?"), answered(tool(SEARCH)), result(),
                       answered(text(letter * 20_000)))
            self.hook()
            got = json.loads(self.log.read_text())["response"]["text"]
            self.assertGreater(len(got), 1_500)
            self.assertTrue(got.endswith(" [shortened]"))
            self.log.unlink()

    def test_counts_mode_logs_neither_message_nor_answer(self):
        self.write(said("private"), answered(tool(SEARCH)), result(),
                   answered(text("private too")))
        with mock.patch.dict(os.environ, {"THRIFTY_SEARCH_TRACE": "counts"}):
            self.assertEqual(self.hook(), 0)
            self.assertIsNone(request_log.make_entry(
                "q", user_question="private")["user_question"])
        self.assertFalse(self.log.exists())

    def test_other_turns_off_and_bad_input_log_nothing(self):
        self.write(said("q?"), answered(tool("Bash")), result(),
                   answered(text("no search")))
        self.assertEqual(self.hook(), 0)
        self.write(said("q?"), answered(tool(SEARCH)), result(),
                   answered(text("searched")))
        with mock.patch.dict(os.environ, {replies.REPLIES_ENV: "0"}):
            self.assertEqual(self.hook(), 0)
        with mock.patch("sys.stdin", io.StringIO("{")):
            self.assertEqual(replies.main([]), 0)
        self.transcript.unlink()
        self.assertEqual(self.hook(), 0)
        self.assertFalse(self.log.exists())


def line(query, at, **fields):
    return report.parse_line(json.dumps(
        {"query": query, "timestamp": at, **fields}))


class ReportTest(unittest.TestCase):
    def test_answer_heads_and_closes_its_question(self):
        calls = [
            line("Iran retaliation after US strikes",
                 "2027-01-02T14:57:50+00:00", latency_ms=9000),
            line("did iran retaliate after us strikes?",
                 "2027-01-02T14:58:20+00:00", tool="reply",
                 response={"text": "Yes. <b>Twice</b>."}),
            line("top world news today", "2027-01-02T14:58:43+00:00"),
            line("build me a news page", "2027-01-02T15:00:00+00:00",
                 tool="reply", response={"text": "Published."}),
        ][::-1]
        page = report.render_html(calls)
        self.assertIn("<dt>Questions</dt><dd>2</dd>", page)
        self.assertIn("<dt>Searches</dt><dd>2</dd>", page)
        self.assertIn("<strong>did iran retaliate after us strikes?</strong>",
                      page)
        self.assertIn("<strong>build me a news page</strong>", page)
        # collapsed until opened, like the other blocks
        self.assertIn('<details class="a"><summary>Final answer</summary>',
                      page)
        self.assertNotIn("open><summary>Final answer", page)
        self.assertIn("Yes. &lt;b&gt;Twice&lt;/b&gt;.", page)
        self.assertLess(page.index("Published."), page.index("Yes. &lt;b"))

    def test_the_timeline_nests_each_calls_steps_under_it(self):
        trace = {"ms": 900, "steps": [
            {"kind": "plan", "source": "rules", "at": 0, "ms": 2,
             "queries": ["gaza leader", "who runs <gaza>"]},
            {"kind": "search", "source": "bing", "at": 3, "ms": 400,
             "query": "gaza leader"},
            {"kind": "fetch", "source": "page", "at": 410, "ms": 300,
             "url": "https://en.wikipedia.org/wiki/Gaza"}]}
        calls = [line("gaza leader", "2027-01-02T15:00:01+00:00",
                      latency_ms=1000, user_question="gaza", trace=trace),
                 line("gaza committee", "2027-01-02T15:00:03+00:00",
                      latency_ms=1000, user_question="gaza",
                      trace={"steps": [{"kind": "search", "ms": 500}]})][::-1]
        page = report.render_html(calls)
        timeline = page[page.index("<summary>Timeline"):]
        timeline = timeline[:timeline.index("</td>")]
        # each call is a closed panel holding its steps
        self.assertEqual(timeline.count('<details class="wf-g">'), 2)
        self.assertNotIn("wf-g\" open", timeline)
        self.assertEqual(timeline.count('class="wf-l parent"'), 2)
        self.assertEqual(timeline.count('class="wf-l child"'), 4)
        self.assertIn("rewrite: gaza leader | who runs &lt;gaza&gt;", timeline)
        self.assertIn("search bing: gaza leader", timeline)
        self.assertIn("fetch page: https://en.wikipedia.org/wiki/Gaza",
                      timeline)
        # the first call took 900 ms by its trace, so it began at 0.1 s;
        # the second began at 2.0 s: 1,900 of 2,900 ms is 65.52%
        self.assertIn('style="left:65.52%;width:34.48%"', timeline)
        # its step has no start time, so it is drawn from the call's start
        self.assertIn('class="wf-bar k-search" style="left:65.52%;'
                      'width:17.24%"', timeline)
        self.assertIn("drawn from the start of the call", timeline)

    def reply(self, question, at, asked, text, *queries):
        return line(question, at, tool="reply", response={"text": text},
                    asked_at=asked,
                    calls=[["web_search", q] for q in queries])

    def shown(self, *calls):
        searches, answers = report.split_replies(
            sorted(calls, key=lambda c: c.at, reverse=True))
        return [([c.query for c in q.calls],
                 q.answer and q.answer.response["text"])
                for q in report.questions(searches, answers)]

    def test_two_sessions_at_once_keep_their_own_answers(self):
        self.assertEqual(self.shown(
            line("A1", "2027-01-02T15:00:01+00:00"),
            line("B1", "2027-01-02T15:00:05+00:00"),
            line("A2", "2027-01-02T15:00:10+00:00"),
            self.reply("b?", "2027-01-02T15:00:12+00:00",
                       "2027-01-02T15:00:03+00:00", "answer B", "B1"),
            self.reply("a?", "2027-01-02T15:00:20+00:00",
                       "2027-01-02T15:00:00+00:00", "answer A", "A1", "A2")),
            [(["B1"], "answer B"), (["A1", "A2"], "answer A")])

    def test_another_clients_search_is_not_given_an_answer(self):
        self.assertEqual(self.shown(
            line("codebuff", "2027-01-02T15:00:09+00:00"),
            line("mine", "2027-01-02T15:00:05+00:00"),
            self.reply("q?", "2027-01-02T15:00:12+00:00",
                       "2027-01-02T15:00:00+00:00", "ours", "mine")),
            [(["codebuff"], None), (["mine"], "ours")])

    def test_the_same_question_asked_again(self):
        self.assertEqual(self.shown(
            line("a", "2027-01-02T15:00:05+00:00"),
            self.reply("q?", "2027-01-02T15:00:06+00:00",
                       "2027-01-02T15:00:00+00:00", "first", "a"),
            line("a", "2027-01-02T15:01:05+00:00"),
            self.reply("q?", "2027-01-02T15:01:06+00:00",
                       "2027-01-02T15:01:00+00:00", "second", "a")),
            [(["a"], "second"), (["a"], "first")])

    def test_feedback_never_offers_a_final_answer(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "r.jsonl"
            log.write_text("".join(json.dumps(
                {"query": q, "timestamp": "2027-01-02T15:00:00+00:00",
                 "tool": t}) + "\n" for q, t in (
                     ("search", "web_search"), ("private", "reply"))))
            with mock.patch.dict(os.environ,
                                 {"THRIFTY_SEARCH_LOG": str(log)}):
                self.assertEqual([c.query for c in feedback._recent_calls()],
                                 ["search"])

    def test_an_answer_logged_twice_is_shown_once(self):
        reply = dict(tool="reply", response={"text": "only once"})
        calls = [line("a", "2027-01-02T15:00:00+00:00"),
                 line("q", "2027-01-02T15:00:05+00:00", **reply),
                 line("q", "2027-01-02T15:00:05+00:00", **reply)][::-1]
        self.assertEqual(report.render_html(calls).count("only once"), 1)


if __name__ == "__main__":
    unittest.main()
