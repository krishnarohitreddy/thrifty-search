"""Intent routes, direct answers and compact output. All HTTP is faked."""
import json
import os
import threading
import unittest
from datetime import datetime, timezone
from unittest import mock

import httpx
from offline_support import OfflineTest, response

from thrifty_search import fallback, figures, intents, livedata, news
from thrifty_search import render, router, server
from thrifty_search import middleware as mw
from thrifty_search import serper
from thrifty_search import verticals as V
from thrifty_search import weather as W


class TestDetection(unittest.TestCase):
    def test_positives(self):
        cases = {
            "latest version of requests python package": "package",
            "express npm latest version": "package",
            "research papers on retrieval augmented generation": "academic",
            "arxiv mixture of experts": "academic",
            "best coffee shops in Portland": "local",
            "dentist near me": "local",
            "sourdough scoring videos": "video",
            "data engineer jobs in Berlin": "jobs",
            "remote python jobs": "jobs",
            "Microsoft stock price": "quote",
            "share price of Infosys today": "quote",
            "$NVDA price": "quote",
            "bitcoin price": "crypto",
            "nba standings": "sports",
            "Lakers vs Celtics score last night": "sports",
            "cheap flights from Boston to Rome": "travel",
            "401k contribution limit 2027": "yearly",
            "grams of flour per cup": "practical",
            "how long to boil an egg": "practical",
            "boiling point of water at 8000 feet": "practical",
        }
        for question, kind in cases.items():
            with self.subTest(question):
                self.assertEqual(intents.kind(question), kind)

    def test_ordinary_questions_are_not_claimed(self):
        for question in (
                "how does the stock market work",
                "what affects a stock price",
                "why is the share price of a company important",
                "how to write a research paper",
                "what is the latest version of iOS",
                "how to check a package version with pip",
                "how to become a dentist in Texas",
                "Steve Jobs biography",
                "how to list cron jobs",
                "will AI replace jobs in India",
                "how to edit videos on a laptop",
                "best video games of the decade",
                "what is a good credit score today",
                "who won the world series in 1998",
                "history of bitcoin",
                "how does bitcoin mining work",
                "what is the capital of Australia",
                "how tall is Mount Everest",
                "why are bars in chart.js overlapping"):
            with self.subTest(question):
                self.assertEqual(intents.kind(question), "")

    def test_best_passage_takes_the_figure_not_the_lead(self):
        text = ("Flour is a powder made by grinding grains. It has a long "
                "history. One cup of all-purpose flour weighs about 125 "
                "grams. Flour is used in bread.")
        found = intents.best_passage("grams of flour per cup", text)
        self.assertIn("125 grams", found)
        self.assertNotIn("history", found)


class TestKeylessRoutes(OfflineTest):
    def get(self, data=None, status=200, text=None):
        def reply(url, **kwargs):
            return response(url, status, data=data, text=text)
        return self.patch(httpx, "get", mock.Mock(side_effect=reply))

    def test_pypi(self):
        get = self.get({"info": {"name": "requests", "version": "9.1.0",
                                 "requires_python": ">=3.9",
                                 "summary": "HTTP for Humans."},
                        "urls": [{"upload_time": "2026-11-02T10:00:00"}]})
        res = V.lookup("latest version of requests python package")
        [record] = res["payload"]["records"]
        self.assertIn("9.1.0 (released 2026-11-02)", record["snippet"])
        self.assertEqual(get.call_args.args[0],
                         "https://pypi.org/pypi/requests/json")

    def test_npm(self):
        self.get({"name": "express", "version": "6.0.1"})
        res = V.lookup("express npm latest version")
        self.assertIn("6.0.1", res["payload"]["records"][0]["snippet"])

    def test_missing_package_uses_web_search(self):
        self.get({}, status=404)
        self.assertIsNone(V.lookup("nosuchthing npm latest version"))

    def test_arxiv(self):
        self.get(text='<feed xmlns="http://www.w3.org/2005/Atom"><entry>'
                      "<id>http://arxiv.org/abs/1</id><title>Mixture of\n"
                      " Experts</title><summary>Sparse routing.</summary>"
                      "<published>2026-01-02T00:00:00Z</published>"
                      "<author><name>A. Person</name></author></entry></feed>")
        [record] = V.lookup("arxiv mixture of experts")["payload"]["records"]
        self.assertEqual(record["title"], "Mixture of Experts")
        self.assertEqual(record["url"], "https://arxiv.org/abs/1")
        self.assertIn("2026-01-02", record["key_facts"])

    def test_hostile_arxiv_feed_uses_web_search(self):
        hostile = ('<!DOCTYPE feed [<!ENTITY a "aaaa">]>'
                   '<feed xmlns="http://www.w3.org/2005/Atom">&a;</feed>')
        with self.assertRaises(ValueError):
            V._parse_arxiv(hostile)
        self.get(text=hostile)
        self.assertIsNone(V.lookup("arxiv mixture of experts"))

    def test_crypto(self):
        self.get({"bitcoin": {"usd": 90123.5, "usd_24h_change": -1.234}})
        [record] = V.lookup("bitcoin price")["payload"]["records"]
        self.assertIn("$90,123.5 USD (-1.23% in 24 h)", record["snippet"])

    def test_source_errors_use_web_search(self):
        self.get({}, status=500)
        for question in ("bitcoin price", "arxiv diffusion models",
                         "express npm latest version"):
            with self.subTest(question):
                self.assertIsNone(V.lookup(question))

    def test_serper_routes_need_a_key(self):
        post = self.fake_post()
        self.patch(livedata, "resolve_symbol",
                   mock.Mock(side_effect=ValueError))
        self.patch(livedata, "sports_records", mock.Mock(return_value=None))
        for question in ("best cafes in Lyon", "knot tying videos",
                         "nurse jobs in Ohio", "Tesla stock price",
                         "nfl standings"):
            with self.subTest(question):
                self.assertIsNone(V.lookup(question))
        post.assert_not_called()


class TestSerperRoutes(OfflineTest):
    def setUp(self):
        super().setUp()
        os.environ["SERPER_API_KEY"] = "test-key"

    def reply(self, data, status=200):
        # the free feeds are down, so Google's answer is what is left
        self.patch(httpx, "get", mock.Mock(
            side_effect=lambda url, **kw: response(url, 500, data={})))
        def send(url, **kwargs):
            return response(url, status, data=data)
        return self.fake_post(side_effect=send)

    def records(self, question):
        res = V.lookup(question)
        return res["payload"]["records"], res["notice"]

    def test_places(self):
        post = self.reply({"places": [{
            "title": "Cafe A", "address": "1 Rue X", "rating": 4.7,
            "ratingCount": 120, "category": "Cafe", "cid": "42"}]})
        [record], notice = self.records("best cafes in Lyon")
        self.assertEqual(post.call_args.args[0],
                         "https://google.serper.dev/places")
        self.assertIn("4.7 stars (120 reviews)", record["snippet"])
        self.assertIn("1 Rue X", record["snippet"])
        self.assertIn("hours", notice)

    def test_near_me_asks_for_a_place_without_spending_a_credit(self):
        post = self.fake_post()
        [record], _ = self.records("dentist near me")
        self.assertIn("city or ZIP", record["snippet"])
        post.assert_not_called()

    def test_videos(self):
        self.reply({"videos": [{"title": "Knots", "link": "https://y.example/1",
                                "channel": "Sailor", "duration": "3:10"}]})
        [record], _ = self.records("knot tying videos")
        self.assertEqual(record["snippet"], "Sailor; 3:10")

    def test_jobs_drop_wikipedia(self):
        self.reply({"organic": [
            {"title": "Nurse", "link": "https://en.wikipedia.org/wiki/Nurse"},
            {"title": "Nurse jobs", "link": "https://jobs.example/n",
             "snippet": "120 openings"}]})
        records, notice = self.records("nurse jobs in Ohio")
        self.assertEqual([r["url"] for r in records],
                         ["https://jobs.example/n"])
        self.assertIn("listing", notice)

    def test_quote_from_answer_box(self):
        self.reply({"answerBox": {"title": "Tesla Inc", "answer": "412.30",
                                  "currency": "USD"}})
        [record], notice = self.records("Tesla stock price")
        self.assertEqual(record["snippet"], "412.30 USD")
        self.assertIsNone(notice)

    def test_quote_without_a_live_value_says_so(self):
        # a featured web page is not a live price
        self.reply({"answerBox": {"snippet": "Tesla rose 9% in 2021."},
                    "organic": [{"title": "TSLA", "link": "https://q.example",
                                 "snippet": "Tesla makes cars."}]})
        records, notice = self.records("Tesla stock price")
        self.assertEqual(records, [])
        self.assertEqual(notice,
                         "No live quote. Do not guess. https://q.example")

    def test_sports_results_block(self):
        self.reply({"sportsResults": {"game": "A 101 - B 99"}})
        [record], _ = self.records("Lakers vs Celtics score last night")
        self.assertIn("101", record["snippet"])

    def test_serper_failure_uses_web_search(self):
        self.reply({}, status=403)
        for question in ("best cafes in Lyon", "knot tying videos",
                         "nurse jobs in Ohio", "Tesla stock price"):
            with self.subTest(question):
                self.assertIsNone(V.lookup(question))

    def test_news_with_source_and_date(self):
        post = self.reply({"news": [{
            "title": "Chips", "link": "https://n.example/1", "snippet": "s",
            "source": "Wire", "date": "2 hours ago"}]})
        res = news.lookup("latest semiconductor news")
        self.assertEqual(post.call_args.args[0],
                         "https://google.serper.dev/news")
        self.assertEqual(res["payload"]["records"][0]["key_facts"],
                         "Wire, 2 hours ago")

    def test_news_failure_uses_the_feeds(self):
        self.reply({}, status=500)
        heads = self.patch(news, "headlines",
                           mock.Mock(return_value=([], False)))
        news.lookup("latest semiconductor news")
        heads.assert_called_once()

    def test_direct_answer_comes_first(self):
        data = {"answerBox": {"answer": "125 grams", "title": "Flour",
                              "link": "https://a.example"},
                "organic": [{"title": "Other", "link": "https://b.example"}]}
        self.reply(data)
        found = serper.search_serper("grams of flour per cup", "test-key")
        self.assertEqual(found[0]["snippet"], "125 grams")
        self.assertTrue(found[0]["direct"])

    def test_unrelated_knowledge_panel_is_ignored(self):
        data = {"knowledgeGraph": {"title": "Cup", "description": "A vessel."}}
        self.assertIsNone(serper.direct_answer(data, "boiling point altitude"))


    def test_company_intro_does_not_answer_another_question(self):
        data = {"knowledgeGraph": {
            "title": "Costco", "description": "A chain of warehouse clubs.",
            "attributes": {"CEO": "R. V."}}}
        self.assertIsNone(serper.direct_answer(data, "Costco return policy"))
        self.assertIn("CEO: R. V.",
                      serper.direct_answer(data, "Costco CEO")["snippet"])


class TestReportedFailures(OfflineTest):
    def serve(self, routes):
        def reply(url, **kwargs):
            for part, data in routes.items():
                if part in url:
                    return response(url, data=data)
            return response(url, 404, data={})
        return self.patch(httpx, "get", mock.Mock(side_effect=reply))

    def pypi(self, name, releases=50):
        return {"info": {"name": name, "version": "3.0.0"}, "urls": [],
                "releases": {str(i): [] for i in range(releases)}}

    def test_pins_without_details_use_web_search(self):
        os.environ["SERPER_API_KEY"] = "test-key"
        pins = {"places": [{"title": "", "latitude": 1.0}] * 5}
        self.fake_post(side_effect=lambda url, **kw: response(url, data=pins))
        self.assertIsNone(V.lookup("hotels in Porto"))

    def test_price_capped_places_use_web_search(self):
        self.assertEqual(intents.kind("hotels in Porto under $90"), "travel")

    def test_compact_never_emits_an_empty_record(self):
        self.assertEqual(render.compact([{"title": "", "url": "",
                                          "snippet": ""}], 600), [])

    def test_package_by_name_alone_prefers_the_popular_registry(self):
        self.serve({
            "pypi.org": self.pypi("requests"),
            "registry.npmjs": {"name": "requests", "version": "0.3.0"},
            "pypistats": {"data": {"last_week": 9_000_000}},
            "api.npmjs": {"downloads": 200_000}})
        res = V.lookup("latest version of requests")
        self.assertIn("PyPI", res["payload"]["records"][0]["title"])
        self.assertIn("Read as the PyPI package", res["notice"])
        self.assertIn("npm has one", res["notice"])

    def test_placeholder_package_is_not_the_answer(self):
        self.serve({"pypi.org": self.pypi("photos", releases=1),
                    "pypistats": {"data": {"last_week": 40}}})
        self.assertIsNone(V.lookup("latest version of photos"))

    def test_statistics_outage_falls_back_to_release_history(self):
        self.serve({"pypi.org": self.pypi("fastapi")})
        self.assertIsNotNone(V.lookup("fastapi latest version"))

    def test_application_names_are_not_packages(self):
        for question in ("latest version of docker",
                         "what is the latest version of chrome"):
            self.assertEqual(intents.kind(question), "")

    def test_arxiv_title_phrase_first(self):
        entry = ("<entry><id>http://arxiv.org/abs/{0}</id><title>{1}</title>"
                 "<published>2017-06-12</published></entry>")
        feed = ('<feed xmlns="http://www.w3.org/2005/Atom">'
                + entry.format(2, "Attention Is All You Need In Speech")
                + entry.format(1, "Attention Is All You Need") + "</feed>")
        get = self.patch(httpx, "get", mock.Mock(
            side_effect=lambda url, **kw: response(url, text=feed)))
        res = V.lookup("arxiv paper Attention Is All You Need")
        self.assertEqual(get.call_args.kwargs["params"]["search_query"],
                         'ti:"attention is all you need"')
        self.assertEqual(res["payload"]["records"][0]["url"],
                         "https://arxiv.org/abs/1")

    def test_arxiv_without_a_title_match_searches_all_fields(self):
        empty = '<feed xmlns="http://www.w3.org/2005/Atom"></feed>'
        get = self.patch(httpx, "get", mock.Mock(
            side_effect=lambda url, **kw: response(url, text=empty)))
        V.lookup("arxiv paper sparse routing experts")
        self.assertEqual(
            get.call_args.kwargs["params"]["search_query"],
            "all:sparse AND all:routing AND all:experts")


def amount(question, text, title=""):
    return figures.find(figures.parse(question), text, title)[0]


class TestFigures(unittest.TestCase):
    HSA = "2026 HSA contribution limit family"
    DEDUCTION = "standard deduction 2027 married filing jointly"
    TABLE = ("2026 HSA and HDHP limits\n"
             "HSA contribution limit: Self-only $4,400 Family $8,750\n"
             "HDHP minimum deductible: Self-only $1,700 Family $3,400\n"
             "HDHP out-of-pocket maximum: Self-only $8,500 Family $17,000")

    def test_picks_the_asked_quantity_from_a_table(self):
        self.assertEqual(amount(self.HSA, self.TABLE), "$8,750")
        self.assertEqual(amount("2026 HSA out-of-pocket maximum family",
                                self.TABLE), "$17,000")
        self.assertEqual(amount("2026 HSA deductible self-only", self.TABLE),
                         "$1,700")

    def test_out_of_pocket_is_not_a_contribution_limit(self):
        for text in (
                "For 2026, HSA-qualified plans cap out-of-pocket costs at "
                "$17,000 for family coverage.",
                "The 2026 HSA out-of-pocket limit for family coverage is "
                "$17,000."):
            self.assertEqual(amount(self.HSA, text), "")

    def test_filing_status_and_previous_year(self):
        text = ("For 2027 the standard deduction is $16,100 for single filers "
                "and $32,200 for married couples filing jointly, up from "
                "$30,000.")
        self.assertEqual(amount(self.DEDUCTION, text), "$32,200")
        for other in (
                "The 2027 additional standard deduction for married filing "
                "jointly filers age 65 or older is $1,650.",
                "The 2027 standard deduction for single filers is $16,100.",
                "The 2025 standard deduction for married filing jointly was "
                "$31,500."):
            self.assertEqual(amount(self.DEDUCTION, other), "")

    def test_catch_up_is_not_the_limit(self):
        text = ("The 2027 401(k) catch-up contribution limit is $8,000. The "
                "2027 401(k) contribution limit rises to $24,500.")
        self.assertEqual(amount("401k contribution limit 2027", text),
                         "$24,500")

    def test_revenue_procedure_wording(self):
        self.assertEqual(amount(
            self.HSA, "For calendar year 2026, the annual limitation on "
            "deductions for an individual with family coverage under a high "
            "deductible health plan is $8,750.",
            "Health savings accounts"), "$8,750")

    def test_ira_and_fsa(self):
        self.assertEqual(amount("2027 IRA contribution limit", "The IRA "
                                "contribution limit for 2027 is $7,500."),
                         "$7,500")
        self.assertEqual(amount("2027 FSA limit", "For 2027, health FSA salary "
                                "reductions are limited to $3,500."), "$3,500")

    def test_year_must_be_tied(self):
        self.assertEqual(amount(self.HSA, "The HSA contribution limit for "
                                "family coverage is $8,750."), "")

    def verdict(self, *pages):
        ask = figures.parse(self.HSA)
        return figures.resolve(ask, [
            (url, "", f"The 2026 HSA family contribution limit is {value}.")
            for url, value in pages])

    def test_agreement_beats_a_lone_outlier(self):
        found = self.verdict(("https://a.com", "$9,999"),
                             ("https://b.com", "$8,750"),
                             ("https://c.com", "$8,750"))
        self.assertEqual(found.figure, "$8,750")
        self.assertIn("Sources differ", found.notice)

    def test_a_split_settles_nothing(self):
        found = self.verdict(("https://a.com", "$9,999"),
                             ("https://b.com", "$8,750"))
        self.assertEqual(found.figure, "")
        self.assertIn("split", found.notice)

    def test_one_site_gets_one_vote(self):
        found = self.verdict(("https://a.com/1", "$9,999"),
                             ("https://a.com/2", "$9,999"),
                             ("https://a.com/3", "$7,777"),
                             ("https://b.com", "$8,750"),
                             ("https://c.com", "$8,750"))
        self.assertEqual(found.figure, "$8,750")

    def test_official_source_outweighs_one_other(self):
        self.assertEqual(self.verdict(("https://a.com", "$9,999"),
                                      ("https://irs.gov/x", "$8,750")).figure,
                         "$8,750")


class PipelineTest(OfflineTest):
    def setUp(self):
        super().setUp()
        self.patch(mw, "_ROTATION_ON", False)
        self.patch(mw, "fetch_extract", mock.Mock(return_value=""))
        self.patch(mw, "_prefetch_extracts", mock.Mock())
        self.patch(mw, "_extract_cached", mock.Mock(return_value=""))
        self.wiki = self.patch(mw, "_wiki_cached", mock.Mock(return_value=[]))

    def search(self, *results):
        self.patch(mw, "search", mock.Mock(
            side_effect=lambda q, n=6: [dict(r) for r in results]))


def hit(url, title, snippet):
    return {"url": url, "title": title, "snippet": snippet}


class TestRanking(PipelineTest):
    WIKI = hit("https://en.wikipedia.org/wiki/Flight", "Flight",
               "Flight is motion through air. Boston Rome flights.")

    def test_wikipedia_is_skipped_for_travel(self):
        self.search(self.WIKI, hit(
            "https://fly.example", "Cheap flights Boston to Rome",
            "Flights from Boston to Rome from $400."))
        res = mw.run("cheap flights from Boston to Rome")
        self.assertEqual([r["url"] for r in res["payload"]["records"]],
                         ["https://fly.example"])
        self.wiki.assert_not_called()

    def test_weak_record_does_not_rank_first(self):
        records = [hit("u1", "Water", "A liquid."),
                   hit("u2", "Glacier speed", "Glacier speed varies.")]
        from thrifty_search import relevance
        self.assertEqual(relevance.lead_with_match(
            "average glacier speed", records)[0]["url"], "u2")

    def test_unsettled_figure_does_not_lead(self):
        self.search(hit(
            "https://www.congress.gov/x", "HSA limits 2026",
            "In 2026 the HSA out-of-pocket maximum for family coverage is "
            "$17,000."))
        res = mw.run("2026 HSA contribution limit family")
        self.assertEqual(res["payload"]["records"], [])
        self.assertTrue(res["failed"])
        self.assertIn("Not confirmed", res["notice"])
        self.assertIn("https://www.congress.gov/x", res["notice"])
        self.assertNotIn("$", res["notice"])

    def test_yearly_prefers_official_and_flags_conflict(self):
        self.search(
            hit("https://blog.example", "401k contribution limit 2027",
                "The 401k contribution limit for 2027 is $23,500."),
            hit("https://www.irs.gov/x", "401k limit 2027",
                "The 401k contribution limit for 2027 is $25,000."))
        res = mw.run("401k contribution limit 2027")
        self.assertEqual(res["payload"]["records"][0]["url"],
                         "https://www.irs.gov/x")
        self.assertIn("$23,500", res["notice"])
        self.assertIn("$25,000", res["notice"])

    def test_practical_key_facts_hold_the_answer(self):
        page = ("An egg is an organic vessel. " * 5
                + "To boil an egg hard, cook it for 10 minutes.")
        self.patch(mw, "fetch_extract", mock.Mock(return_value=page))
        self.search(hit("https://cook.example", "Boil an egg",
                        "How to boil an egg."))
        res = mw.run("how long to boil an egg")
        self.assertIn("10 minutes",
                      res["payload"]["records"][0]["key_facts"])


    def test_first_record_holds_the_asked_quantity(self):
        self.search(
            hit("https://www.irs.gov/65", "Standard deduction for seniors 2027",
                "The additional standard deduction for married filing jointly "
                "age 65 or older is $1,650 in 2027."),
            hit("https://tax.example", "2027 standard deduction",
                "The 2027 standard deduction for married filing jointly is "
                "$32,200."))
        res = mw.run("2027 standard deduction married filing jointly")
        self.assertEqual(res["payload"]["records"][0]["url"],
                         "https://tax.example")
        self.assertIn("Only one unofficial source", res["notice"])

    def test_practical_puts_the_asked_figure_first(self):
        self.search(
            hit("https://a.example", "Boiling point of water at altitude",
                "Water boils lower as you climb."),
            hit("https://b.example", "Boiling point of water by feet",
                "At 8,000 feet water boils at 197 F."))
        res = mw.run("boiling point of water at 8000 feet")
        self.assertEqual(res["payload"]["records"][0]["url"],
                         "https://b.example")


class TestKeyedOrder(PipelineTest):
    WIKI = hit("https://en.wikipedia.org/wiki/Nolan", "Nolan",
               "Nolan is a surname. Who directed it.")

    def setUp(self):
        super().setUp()
        os.environ["SERPER_API_KEY"] = "test-key"
        self.wiki.return_value = [dict(self.WIKI, source="wiki", wiki_rank=0)]
        self.search()

    def serper(self, **data):
        self.fake_post(side_effect=lambda url, **kw: response(url, data=data))

    def urls(self, question):
        return [r["url"] for r in mw.run(question)["payload"]["records"]]

    def test_keyed_results_outrank_wikipedia(self):
        self.serper(organic=[
            {"title": "Film page", "link": "https://film.example",
             "snippet": "Directed by someone."},
            {"title": "Other", "link": "https://other.example",
             "snippet": "Nolan directed."}])
        self.assertEqual(self.urls("who directed Nolan")[:2],
                         ["https://film.example", "https://other.example"])

    def test_wikipedia_leads_when_it_is_the_thing_defined(self):
        self.serper(organic=[
            {"title": "Blog", "link": "https://b.example",
             "snippet": "About Nolan."},
            {"title": "Nolan - Wikipedia", "link": self.WIKI["url"],
             "snippet": "Nolan is a surname."}])
        self.assertEqual(self.urls("what is Nolan")[0], self.WIKI["url"])

    def test_answer_box_is_first(self):
        self.serper(answerBox={"answer": "6.21 miles",
                               "link": "https://conv.example"},
                    organic=[{"title": "x", "link": "https://x.example"}])
        self.assertEqual(self.urls("10 km in miles")[0],
                         "https://conv.example")


class TestSlowSources(PipelineTest):
    def setUp(self):
        super().setUp()
        os.environ["SERPER_API_KEY"] = "test-key"
        os.environ["THRIFTY_SEARCH_DEADLINE_S"] = "2"
        self.release = threading.Event()
        self.addCleanup(self.release.set)
        self.patch(mw, "FINISH_MARGIN_S", 0.3)
        self.patch(mw, "FREE_GRACE_S", 0.1)
        self.patch(fallback, "_backup_search",
                   mock.Mock(return_value=([], None, [])))
        data = {"organic": [{"title": "Airport hotels",
                             "link": "https://h.example",
                             "snippet": "Hotels near the airport with a "
                                        "shuttle."}]}
        self.fake_post(side_effect=lambda url, **kw: response(url, data=data))
        self.search()

    def stall(self, *args, **kwargs):
        self.release.wait(10)
        return ""

    def ask(self):
        return fallback.answer("airport hotel shuttle options")

    def test_slow_page_leaves_the_snippet(self):
        self.patch(mw, "fetch_extract", self.stall)
        res = self.ask()
        self.assertIsNone(res.get("fallback"))
        self.assertEqual(res["payload"]["records"][0]["url"],
                         "https://h.example")
        self.assertEqual(self.cached_payloads("q"), [])

    def test_slow_free_engine_is_not_waited_for(self):
        # a list, as search returns: the abandoned thread still caches it
        self.patch(mw, "search", lambda *a, **kw: (self.stall(), [])[1])
        res = self.ask()
        self.assertIsNone(res.get("fallback"))
        self.assertTrue(res["payload"]["records"])

    def test_timeout_returns_what_arrived(self):
        self.patch(mw, "_order_records", self.stall)
        res = self.ask()
        self.assertEqual(res["fallback"]["type"], "partial_search")
        self.assertEqual(res["payload"]["records"][0]["url"],
                         "https://h.example")


def epoch(text):
    return int(datetime.fromisoformat(text).timestamp())


class TestYahoo(OfflineTest):
    CHART = {"chart": {"result": [{"meta": {
        "symbol": "AAPL", "longName": "Apple Inc.", "currency": "USD",
        "regularMarketPrice": 202.0, "chartPreviousClose": 200.0,
        "regularMarketTime": epoch("2026-12-29T21:00:00+00:00"),
        "exchangeTimezoneName": "America/New_York",
        "currentTradingPeriod": {"regular": {"start": 0, "end": 1}}}}]}}

    def serve(self, *quotes):
        def reply(url, **kwargs):
            data = self.CHART if "/chart/" in url else {"quotes": list(quotes)}
            return response(url, data=data)
        return self.patch(httpx, "get", mock.Mock(side_effect=reply))

    def listing(self, symbol, name, score=1000):
        return {"symbol": symbol, "shortname": name, "score": score,
                "quoteType": "EQUITY"}

    def test_quote_by_company_name(self):
        self.serve(self.listing("AAPL", "Apple Inc."),
                   self.listing("APLE", "Apple Hospitality REIT"))
        [record] = V.lookup("Apple stock price")["payload"]["records"]
        self.assertIn("202.00 USD, +2.00 (+1.00%)", record["snippet"])
        self.assertIn("2026-12-29 16:00 EST; market closed", record["snippet"])

    def test_weak_or_shared_name_is_not_guessed(self):
        self.serve(self.listing("AAL", "American Airlines Group", 900),
                   self.listing("AXP", "American Express Company", 800))
        self.assertIsNone(livedata.resolve_symbol("american"))
        self.serve(self.listing("XYZ", "Unrelated Corp"))
        self.assertIsNone(livedata.resolve_symbol("zorbo"))

    def test_name_beats_a_lookalike_ticker(self):
        self.serve(self.listing("F", "Ford Motor Company", 90000),
                   self.listing("FORD", "Forward Industries", 100))
        self.assertEqual(livedata.resolve_symbol("ford"), "F")

    def test_better_known_namesake_is_not_overridden(self):
        self.serve(self.listing("RELIANCE.NS", "Reliance Industries", 21000),
                   self.listing("RS", "Reliance, Inc.", 20000))
        self.assertIsNone(livedata.resolve_symbol("reliance"))

    def test_index_and_dollar_ticker_skip_the_search(self):
        get = self.patch(httpx, "get", mock.Mock())
        self.assertEqual(livedata.resolve_symbol("s&p 500"), "^GSPC")
        self.assertEqual(livedata.resolve_symbol("nvda", explicit=True),
                         "NVDA")
        get.assert_not_called()

    def test_switched_off_or_failing_feed(self):
        get = self.patch(httpx, "get", mock.Mock(
            side_effect=lambda url, **kw: response(url, 429, data={})))
        self.assertIsNone(V.lookup("Apple stock price"))
        get.reset_mock()
        self.patch(V.config, "route_enabled", lambda name: name != "yahoo")
        self.assertIsNone(V.lookup("Apple stock price"))
        get.assert_not_called()


class TestEspn(OfflineTest):
    NOW = datetime(2026, 12, 30, 15, tzinfo=timezone.utc)
    EVENT = {"date": "2026-12-30T00:30Z",
             "status": {"type": {"state": "post", "shortDetail": "Final"}},
             "competitions": [{"competitors": [
                 {"homeAway": "home", "score": "99",
                  "team": {"id": "2", "displayName": "Boston Celtics"}},
                 {"homeAway": "away", "score": "101",
                  "team": {"id": "1", "displayName": "Los Angeles Lakers"}}]}]}

    def serve(self, events):
        def reply(url, **kwargs):
            if url.endswith("/teams"):
                teams = []
                if "nba" in url:
                    teams = [{"team": {
                        "id": i, "displayName": f"{city} {name}",
                        "name": name, "location": city,
                        "shortDisplayName": name}} for i, city, name in (
                            ("1", "Los Angeles", "Lakers"),
                            ("2", "Boston", "Celtics"))]
                return response(url, data={"sports": [{"leagues": [
                    {"teams": teams}]}]})
            return response(url, data={"events": events})
        return self.patch(httpx, "get", mock.Mock(side_effect=reply))

    def test_last_night_states_the_date(self):
        get = self.serve([self.EVENT])
        [record] = livedata.sports_records("Lakers score last night", self.NOW)
        self.assertIn("2026-12-29: Los Angeles Lakers 101, Boston Celtics 99 "
                      "(Final)", record["snippet"])
        self.assertEqual(get.call_args.kwargs["params"]["dates"], "20261229")

    def test_undated_question_asks_day_by_day(self):
        get = self.serve([self.EVENT])
        [record] = livedata.sports_records("Lakers score", self.NOW)
        self.assertIn("101", record["snippet"])
        asked = sorted(c.kwargs["params"]["dates"] for c in get.call_args_list
                       if "scoreboard" in c.args[0])
        self.assertEqual((len(asked), asked[0], asked[-1]),
                         (8, "20261223", "20261230"))

    def test_no_game_is_said_not_replaced(self):
        self.serve([])
        [record] = livedata.sports_records("Lakers score last night", self.NOW)
        self.assertEqual(record["title"], "No game found")
        self.assertIn("2026-12-29", record["snippet"])

    def test_unknown_team_is_left_to_others(self):
        self.serve([])
        self.assertIsNone(livedata.sports_records(
            "India vs Australia score today", self.NOW))

    def test_standings(self):
        stats = [{"name": "rank", "value": 1}, {"name": "points", "value": 44},
                 {"name": "wins", "value": 14}]
        data = {"name": "Premier League", "children": [{"standings": {
            "entries": [{"team": {"displayName": "Arsenal"},
                         "stats": stats}]}}]}
        self.patch(httpx, "get", mock.Mock(
            side_effect=lambda url, **kw: response(url, data=data)))
        [record] = V.lookup("premier league standings")["payload"]["records"]
        self.assertIn("1. Arsenal 44pts 14", record["snippet"])

    def test_nickname_score_is_sports_but_other_scores_are_not(self):
        self.assertEqual(intents.kind("lakers score"), "sports")
        self.assertEqual(intents.kind("pagerank score"), "")


class TestLivePhrasings(unittest.TestCase):
    def test_reach_the_live_routes(self):
        for question, kind in (
                ("what is Nvidia trading at", "quote"),
                ("what is Tesla stock trading at right now", "quote"),
                ("nasdaq today", "quote"),
                ("how is the dow doing today", "quote"),
                ("what is bitcoin trading at", "crypto"),
                ("Knicks game today", "sports"),
                ("Seahawks score", "sports"),
                ("Kansas City Chiefs score", "sports")):
            with self.subTest(question):
                self.assertEqual(intents.kind(question), kind)

    def test_ordinary_words_are_not_games(self):
        for question in ("how to lower a heat stress score",
                         "what is magic trading card game",
                         "why are electricity bills high today"):
            with self.subTest(question):
                self.assertNotEqual(intents.kind(question), "sports")


class TestYearlyReported(unittest.TestCase):
    def test_total_additions_are_not_the_employee_limit(self):
        question = "2026 401k employee contribution limit"
        for text in (
                "The 2026 401(k) defined contribution plan limit is $72,000.",
                "For 2026 the 401(k) limit is $72,000 for combined employee "
                "and employer contributions.",
                "Total annual additions to a 401(k) in 2026: $72,000."):
            self.assertEqual(amount(question, text), "")
        self.assertEqual(amount(
            question, "The 2026 401(k) employee contribution limit is "
            "$24,500. Total annual additions are capped at $72,000."),
            "$24,500")

    def test_age_amount_is_not_a_candidate(self):
        question = "2026 standard deduction married filing jointly"
        for text in (
                "In 2026 married filing jointly filers get an extra $1,700.",
                "For 2026 the standard deduction rises by age: married filing "
                "jointly, $1,700.",
                "2026 standard deduction, married filing jointly, 65+: $1,700."):
            self.assertEqual(amount(question, text), "")


class TestOutput(OfflineTest):
    def test_compact_has_no_empty_or_internal_fields(self):
        records = [{"title": "t", "url": "u", "snippet": "a" * 900,
                    "key_facts": "", "sub_query": "q"}] * 12
        out = render.compact(records, 600)
        self.assertLessEqual(mw.est_tokens(render.dumps(out)), 600)
        self.assertNotIn("sub_query", out[0])
        self.assertNotIn("key_facts", out[0])

    def test_web_search_reply(self):
        def send(url, **kwargs):
            return response(url, data={"answerBox": {"answer": "412.30"}})
        os.environ["SERPER_API_KEY"] = "test-key"
        self.fake_post(side_effect=send)
        text = server.web_search("Tesla stock price")
        self.assertNotIn("\n", text)
        out = json.loads(text)
        self.assertLess(mw.est_tokens(text), 150)
        self.assertNotIn("notice", out)
        self.assertNotIn("fallback", out["meta"])

    def test_live_kinds_are_not_day_cached(self):
        for question in ("Tesla stock price", "nfl standings",
                         "bitcoin price"):
            self.assertTrue(router.is_volatile(question))

    def test_backup_skips_wikipedia_for_quotes(self):
        wiki = self.patch(fallback, "_wikipedia", mock.Mock())
        self.patch(fallback, "_duckduckgo", mock.Mock(return_value=[]))
        fallback._backup_search("Tesla stock price",
                                __import__("time").monotonic() + 2)
        wiki.assert_not_called()


class TestWeatherDays(unittest.TestCase):
    TODAY = datetime(2026, 12, 29, 12, tzinfo=timezone.utc)  # a Tuesday

    def record(self, question):
        intent = W.detect(question, today=self.TODAY.date())
        self.assertIsNotNone(intent, question)
        days = [f"2026-12-{d}" for d in (29, 30, 31)]
        days += [f"2027-01-{d:02}" for d in range(1, 8)]
        daily = {key: [1] * len(days) for key in (
            "weather_code", "temperature_2m_max", "temperature_2m_min",
            "precipitation_probability_max", "wind_speed_10m_max")}
        daily["time"] = days
        data = {"place": {"name": "Oslo", "latitude": 1.0, "longitude": 2.0},
                "forecast": {"daily": daily, "daily_units": {
                    "temperature_2m_max": "C", "wind_speed_10m_max": "km/h"}}}
        return intent, W._build_record(intent, data, self.TODAY.date())

    def test_weekend(self):
        intent, record = self.record("weather in Oslo this weekend")
        self.assertEqual(intent.location, "Oslo")
        self.assertIn("2027-01-02 to 2027-01-03", record["title"])

    def test_weekday(self):
        intent, record = self.record("will it rain in Oslo on Friday")
        self.assertEqual(intent.location, "Oslo")
        self.assertIn("Fri 2027-01-01", record["title"])

    def test_next_week_is_still_left_to_search(self):
        self.assertIsNone(W.detect("weather in Oslo next Friday"))


if __name__ == "__main__":
    unittest.main()
