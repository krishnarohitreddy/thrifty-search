"""How-to questions get the procedure, not the page's opening."""

from __future__ import annotations

import json
import unittest
from unittest import mock

from offline_support import OfflineTest

from thrifty_search import (fallback, howto, middleware as mw, price_check,
                            router, safefetch, scrape, server)

QUESTION = "how to get candle wax out of a tablecloth"
PAGE = """This article has been viewed 320,558 times.
Our favorite tips and recipes, enjoyed by 2 million+ subscribers.
Family meals are a treasure, but candle wax on a tablecloth is not ideal!
You will need kitchen roll and a hot iron.
Start by laying the tablecloth on the ironing board with the wax on top.
Next up, lay a sheet of baking paper over the wax.
Run a hot iron over the paper until the candle wax melts.
This draws it out of the fabric.
Then wash the tablecloth as normal.
I hope you found this useful! Let us know below."""


class Procedure(unittest.TestCase):
    def test_steps_in_order_without_the_opening(self):
        found = howto.procedure(QUESTION, PAGE)
        self.assertTrue(found.startswith("1. Start by laying"), found)
        self.assertIn("3. Run a hot iron", found)
        self.assertIn("4. Then wash", found)
        for filler in ("viewed", "subscribers", "treasure", "Let us know"):
            self.assertNotIn(filler, found)

    def test_numbered_and_bulleted_lines_are_renumbered(self):
        text = ("1. Freeze the wax with an ice pack.\n"
                "2.\nScrape it off with a card.\n- Wash the tablecloth.")
        self.assertEqual(
            howto.procedure(QUESTION, text),
            "1. Freeze the wax with an ice pack. 2. Scrape it off with a "
            "card. 3. Wash the tablecloth.")

    def test_stops_at_a_whole_step_within_the_limit(self):
        found = howto.procedure(QUESTION, PAGE, limit=150)
        self.assertLessEqual(len(found), 150)
        self.assertTrue(found.endswith("."), found)

    def test_cut_snippet_items_are_left_out(self):
        text = ("Make sure the sink drains. \u00b7 Pour soda into the drain. "
                "\u00b7 Use a ...")
        self.assertEqual(
            howto.procedure("how to unclog a sink drain", text),
            "1. Make sure the sink drains. 2. Pour soda into the drain.")

    def test_prose_without_instructions_gives_nothing(self):
        self.assertEqual(howto.procedure(
            QUESTION, "Candle wax on a tablecloth is annoying. Many people "
            "have asked about it."), "")

    def test_only_everyday_how_to_questions(self):
        self.assertTrue(howto.is_how_to(QUESTION))
        self.assertFalse(howto.is_how_to("who invented the candle"))
        self.assertFalse(howto.is_how_to("how to reverse a list in python"))

    def test_declared_steps_lead_the_extracted_text(self):
        data = {"@graph": [{"@type": "HowTo", "step": [
            {"@type": "HowToStep", "text": "Freeze the wax."},
            {"@type": "HowToStep", "text": "Scrape it off."}]}]}
        markup = ('<script type="application/ld+json">' + json.dumps(data)
                  + "</script><p>Hello there.</p>")
        self.assertTrue(mw.extract_text(markup).startswith(
            "Step 1. Freeze the wax.\nStep 2. Scrape it off."))
        self.assertEqual(howto.marked_up_steps(
            '<script type="application/ld+json">{broken</script>'), "")


class Ordering(unittest.TestCase):
    def test_pages_with_steps_lead_and_unread_social_pages_go(self):
        records = [
            {"url": "https://www.facebook.com/v/1", "title": "candle wax",
             "snippet": "Candle wax on a tablecloth? Watch this."},
            {"url": "https://a.example/intro", "title": "candle wax",
             "snippet": "About candle wax on a tablecloth."},
            {"url": "https://dictionary.example/get", "title": "Get",
             "snippet": "Meaning of get."},
            {"url": "https://b.example/steps", "title": "candle wax",
             "snippet": "Intro.", "key_facts": "viewed 3 times"},
        ]
        out = mw._procedures_first(
            QUESTION, records, {"https://b.example/steps": "1. Freeze it."},
            {}, {"https://b.example/steps"})
        self.assertEqual([r["url"] for r in out],
                         ["https://b.example/steps", "https://a.example/intro"])
        self.assertEqual(out[0]["snippet"], "1. Freeze it.")
        self.assertNotIn("key_facts", out[0])


class Reading(OfflineTest):
    def test_fallback_passage_is_the_procedure(self):
        with mock.patch.object(scrape.safefetch, "fetch", return_value=mock.Mock(
                status=200, content_type="text/html", text="<p/>")), \
                mock.patch.object(mw, "extract_text", return_value=PAGE):
            record, _, why = scrape._read(
                QUESTION, {"url": "https://a.example/x"}, float("inf"))
        self.assertEqual(why, "")
        self.assertTrue(record["snippet"].startswith("1. Start by"))

    def test_an_error_page_is_not_read_as_the_article(self):
        page = safefetch.Page(**{
            name: {"status": 403, "text": "<p>Enable JavaScript</p>"}.get(
                name, "") for name in safefetch.Page.__annotations__})
        with mock.patch.object(safefetch, "fetch", return_value=page):
            self.assertEqual(mw.fetch_extract("https://a.example/x"), "")


class BriefFailures(OfflineTest):
    def test_a_route_with_no_answer_does_not_start_the_fallback(self):
        failed = {"question": "q", "failed": True, "cache_hit": False,
                  "payload": {"records": []}, "payload_tokens_est": 1,
                  "notice": "No live quote. Do not guess. https://q.example"}
        with mock.patch.object(router, "answer", return_value=failed), \
                mock.patch.object(fallback, "_backup_search") as backup:
            text = server.web_search("ACME stock price")
        backup.assert_not_called()
        self.assertEqual(json.loads(text), {"records": [],
                                            "notice": failed["notice"]})

    def test_a_long_question_keeps_the_failure_link_short(self):
        with mock.patch.object(router, "answer", side_effect=ValueError()), \
                mock.patch.object(fallback, "_backup_search",
                                  return_value=([], None, [])):
            text = server.web_search("why does my sink drain slowly " * 20)
        self.assertLess(mw.est_tokens(text), 60)

    def test_a_refusal_names_at_most_two_near_misses(self):
        miss = {"price": 90, "seller": "Shop", "title": "Long name " * 20,
                "why_not": "too few ratings to rank"}
        out = price_check.compact({
            "mode": "recommend", "picks": [], "near_misses": [miss] * 3,
            "refusal": "REFUSAL: no rated listing matched, so nothing is "
                       "recommended."})
        self.assertEqual(set(out), {"refusal", "near_misses"})
        self.assertEqual(len(out["near_misses"]), 2)
        self.assertLess(mw.est_tokens(json.dumps(out)), 120)


if __name__ == "__main__":
    unittest.main()
