"""The keyless path: when it applies, what it asks, what it drops and how
much it returns. No network."""
import json
import os
import unittest
from unittest import mock

from offline_support import OfflineTest

from thrifty_search import config as C
from thrifty_search import keyless as K
from thrifty_search import middleware as mw
from thrifty_search import render
from thrifty_search import server

QUESTION = "What is the boiling point of liquid nitrogen?"
TWO_PARTS = ("Who designed the Sydney Opera House and in which year was "
             "it opened?")


def hit(url, title, source="bing", snippet="", **extra):
    return {"url": url, "title": title, "source": source,
            "snippet": snippet, **extra}


WIKI = [hit("https://en.wikipedia.org/wiki/Nitrogen", "Nitrogen", "wiki"),
        hit("https://en.wikipedia.org/wiki/Boiling_point", "Boiling point",
            "wiki")]
ON_TOPIC = hit("https://a.example/n2", "Liquid nitrogen boiling point")
ON_TOPIC_TOO = hit("https://c.example/n2", "Boiling point of nitrogen")
OFF_TOPIC = hit("https://b.example/boil", "Boiling an egg")


class Activation(OfflineTest):
    def test_on_with_no_search_key(self):
        self.assertTrue(mw.keyless_mode())

    def test_off_with_any_usable_search_key(self):
        for name in ("SERPER_API_KEY", "TAVILY_API_KEY", "EXA_API_KEY",
                     "BRAVE_API_KEY"):
            with self.subTest(name), \
                    mock.patch.dict(os.environ, {name: "test-key"}):
                self.assertFalse(mw.keyless_mode())


class WikiQueries(unittest.TestCase):
    def test_asks_in_keywords_not_the_whole_sentence(self):
        queries = K.wiki_queries(QUESTION)

        self.assertEqual(len(queries), 1)
        self.assertIn("nitrogen", queries[0])
        self.assertNotIn("What", queries[0])
        self.assertNotIn("?", queries[0])

    def test_two_part_question_asks_first_part_alone_then_the_whole(self):
        first, whole = K.wiki_queries(TWO_PARTS)

        self.assertIn("Sydney Opera House", first)
        self.assertNotIn("opened", first)
        self.assertIn("opened", whole)

    def test_question_with_no_keywords_is_asked_as_typed(self):
        self.assertEqual(K.wiki_queries("What is it?"), ["What is it"])


class OnTopic(unittest.TestCase):
    def test_drops_web_hit_sharing_under_half_the_words(self):
        kept = K.on_topic(QUESTION, [OFF_TOPIC, ON_TOPIC, *WIKI])

        self.assertEqual(kept, [ON_TOPIC, *WIKI])

    def test_direct_answer_is_kept_even_if_off_topic(self):
        direct = {**OFF_TOPIC, "direct": True}

        self.assertIn(direct, K.on_topic(QUESTION, [direct, *WIKI]))

    def test_nothing_is_dropped_without_enough_wikipedia_to_fall_back_on(self):
        for wiki in ([], WIKI[:1]):
            with self.subTest(wiki=len(wiki)):
                results = [OFF_TOPIC, ON_TOPIC, *wiki]
                self.assertEqual(K.on_topic(QUESTION, results), results)


class LongLines(unittest.TestCase):
    def test_answer_deep_in_an_unpunctuated_line_is_returned(self):
        row = "filler cell | " * 100 + "nitrogen boiling point is -196 C | "
        row += "filler cell | " * 100

        [found] = K.passages(QUESTION, [("Table", row)], 700)

        self.assertIn("-196", found)
        self.assertLessEqual(len(found), 700)

    def test_no_window_exceeds_the_line_limit(self):
        windows = K._sentences("abcdefghi " * 100)

        self.assertEqual(len(windows), 4)
        self.assertTrue(all(len(w) <= K.LINE_CHARS for w in windows))

    def test_text_sharing_no_words_gives_an_empty_passage(self):
        text = "Bananas are grown in warm and humid places."

        self.assertEqual(K.passages(QUESTION, [("Fruit", text)], 700), [""])

    def test_add_passages_extends_read_records_without_repeating(self):
        known = "Liquid nitrogen has a boiling point of -196 C."
        fresh = "Nitrogen boiling is used to freeze food quickly."
        read = {"url": "u1", "title": "N", "key_facts": known}
        unread = {"url": "u2", "title": "N"}

        K.add_passages(QUESTION, [read, unread], {"u1": f"{known} {fresh}"})

        self.assertEqual(read["key_facts"], f"{known} {fresh}")
        self.assertNotIn("key_facts", unread)


class Pipeline(OfflineTest):
    """mw.run with the engines, Wikipedia and page reads faked."""

    def setUp(self):
        super().setUp()
        # two on-topic hits, so the junk-pool rescue search stays out
        self.search = self.patch(mw, "_search_all", mock.Mock(
            return_value=[dict(ON_TOPIC), dict(ON_TOPIC_TOO),
                          dict(OFF_TOPIC)]))
        # unlike PAGE_CHARS, which the configured default may equal
        self.patch(C, "fetch_max_chars", mock.Mock(return_value=1234))
        self.wiki = self.patch(mw, "search_wikipedia_intros", mock.Mock(
            return_value=[dict(r) for r in WIKI]))
        self.read = self.patch(mw, "fetch_extract",
                               mock.Mock(return_value=""))
        self.patch(mw, "_extract_cached", mock.Mock(return_value=""))
        self.patch(mw, "_prefetch_extracts", mock.Mock())

    def urls(self):
        return {r["url"] for r in mw.run(QUESTION)["payload"]["records"]}

    def test_keyless_asks_wikipedia_in_keywords_and_reads_more(self):
        urls = self.urls()

        self.assertEqual(
            self.wiki.call_args_list,
            [mock.call(q, K.WIKI_RESULTS) for q in K.wiki_queries(QUESTION)])
        self.assertFalse(any(c.args[1] for c in self.search.call_args_list),
                         "per-sub-query Wikipedia search still on")
        self.assertNotIn(OFF_TOPIC["url"], urls)
        self.assertIn(WIKI[1]["url"], urls)
        self.assertEqual({c.kwargs["max_chars"]
                          for c in self.read.call_args_list}, {K.PAGE_CHARS})

    def test_with_a_key_search_and_page_reads_are_as_before(self):
        os.environ["SERPER_API_KEY"] = "test-key"

        urls = self.urls()

        self.assertIn(OFF_TOPIC["url"], urls)
        self.assertTrue(self.search.call_args_list[0].args[1])
        self.wiki.assert_not_called()

    def test_text_past_the_configured_limit_is_counted_but_never_used(self):
        os.environ["SERPER_API_KEY"] = "test-key"
        fact = "Liquid nitrogen has a boiling point of -196 C at sea level."
        filler = "x" * 1300

        for page, used in ((f"{fact} {filler}", True),
                           (f"{filler}. {fact}", False)):
            self.read.return_value = page
            result = mw.run(QUESTION, use_cache=False)
            self.assertEqual(
                "at sea level" in json.dumps(result["payload"]), used)
            self.assertEqual(result["browsing_tokens"], 3 * len(page) // 4)


class ReplyBudget(OfflineTest):
    def reply(self, **kwargs):
        records = [{"title": f"T{i}", "url": f"https://e.example/{i}",
                    "snippet": "s" * 600, "key_facts": "k" * 1500,
                    "sub_query": "q"} for i in range(8)]
        result = {"question": "q", "cache_hit": False,
                  "payload": {"records": records},
                  "payload_tokens_est": 9999}
        self.patch(server.fallback, "answer",
                   mock.Mock(return_value=result))
        return json.loads(server.web_search("q", **kwargs))["records"]

    def assert_sizes(self, records, first, other):
        sizes = [(len(r["snippet"]), len(r["key_facts"]))
                 for r in records[:2]]
        self.assertEqual(sizes, [first, other])

    def test_keyless_default_reply_is_longer(self):
        records = self.reply()

        self.assertEqual(mw.TOKEN_BUDGET, K.PAYLOAD_TOKENS)
        self.assert_sizes(records, K.FIRST_LIMITS, K.OTHER_LIMITS)

    def test_with_a_key_the_default_reply_is_unchanged(self):
        os.environ["SERPER_API_KEY"] = "test-key"

        records = self.reply()

        self.assertEqual(mw.TOKEN_BUDGET, server._DEFAULT_TOKEN_BUDGET)
        self.assert_sizes(records, render._FIRST, render._OTHER)

    def test_a_budget_the_caller_chose_is_honoured_when_keyless(self):
        budget = server._DEFAULT_TOKEN_BUDGET + 100

        records = self.reply(token_budget=budget)

        self.assertEqual(mw.TOKEN_BUDGET, budget)
        self.assert_sizes(records, render._FIRST, render._OTHER)


if __name__ == "__main__":
    unittest.main()
