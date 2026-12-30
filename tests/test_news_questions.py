"""
News questions worded naturally: routing, headline matching and the notice
when nothing matches. All HTTP is faked.
"""
import unittest
from datetime import date, datetime, timezone
from unittest import mock

import httpx
from offline_support import OfflineTest

from thrifty_search import news, router

TODAY = date(2026, 12, 30)
NOW = datetime(2026, 12, 30, 18, 0, tzinfo=timezone.utc)
FRESH = "Wed, 30 Dec 2026 10:00:00 GMT"

FAILING = (
    "did cuba respond to trump aggression?",
    "Cuba government response to Trump latest news December 2026",
    "Cuba responds to US air strikes D\u00edaz-Canel statement news today",
)
TITLES = (
    "Cuba's Diaz-Canel condemns US air strikes",
    "Cuba wins boxing gold",
    "US air traffic delays grow",
    "Markets rally",
)


def feed(url, **_):
    items = "".join(
        f"<item><title>{t}</title><link>https://n.test/{i}</link>"
        f"<pubDate>{FRESH}</pubDate></item>"
        for i, t in enumerate(TITLES) if "bbci.co.uk/news/world" in url)
    return httpx.Response(
        200, request=httpx.Request("GET", url),
        content=f"<rss><channel>{items}</channel></rss>".encode())


class TestNewsQuestions(OfflineTest):
    def setUp(self):
        super().setUp()
        self.patch(news.httpx, "get", mock.Mock(side_effect=feed))

    def titles(self, question):
        found = news.lookup(question, now=NOW)
        return [r["title"] for r in found["payload"]["records"]]

    def test_natural_questions_get_the_matching_headline(self):
        for question in (
                *FAILING,
                "what did Cuba say about the US strikes?",
                "has Cuba reacted to the American air strikes",
                "latest on the Cuba government response to Trump",
                "Cuba US news December 30 2026"):
            with self.subTest(question):
                self.assertEqual(self.titles(question)[0], TITLES[0])

    def test_topic_drops_reporting_words_and_current_dates(self):
        for question, topic in (
                (FAILING[1], "cuba trump"),
                (FAILING[2], "cuba us air strikes d\u00edaz-canel"),
                ("government shutdown news today", "government shutdown")):
            with self.subTest(question):
                self.assertEqual(news.detect(question, TODAY).topic, topic)

    def test_other_questions_are_not_news(self):
        for question in (
                "did Britain respond to the Munich crisis in 1938",
                "how to respond to a promise rejection",
                "did Python 3.12 remove distutils",
                "how did Cuba respond to the embargo",
                "did my landlord respond to the complaint",
                "what did Trump say about Cuba in 2018",
                "what did Cuba say about the strikes yesterday",
                "why is the sky blue",
                "Cuba news December 2024",
                "best iPhone December 2026"):
            with self.subTest(question):
                self.assertIsNone(news.detect(question, TODAY))

    def test_possibly_old_question_without_a_match_is_silent(self):
        for question in (
                "did Britain respond to the Munich crisis",
                "what did Lincoln say about slavery",
                "did Cuba respond to the embargo"):
            with self.subTest(question):
                self.assertIsNone(news.lookup(question, now=NOW))

    def test_possibly_old_question_spends_no_paid_search(self):
        self.patch(news.config, "serper_usable", mock.Mock(return_value=True))
        paid = self.patch(news, "_serper_news",
                          mock.Mock(return_value=([], False)))
        self.titles(FAILING[0])
        paid.assert_not_called()

    def test_unmatched_news_request_puts_a_notice_on_web_results(self):
        web = self.patch(router.mw, "run",
                         mock.Mock(return_value={"notice": "Other."}))
        res = router.answer("latest news on Narnia")
        self.assertEqual(res["notice"], f"{news.UNMATCHED} Other.")
        self.assertFalse(web.call_args.kwargs["use_cache"])


if __name__ == "__main__":
    unittest.main()
