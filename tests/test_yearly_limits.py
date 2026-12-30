"""The official yearly-limits table: what it answers and what it leaves alone."""

from __future__ import annotations

import unittest
from datetime import date
from unittest import mock
from urllib.parse import urlparse

from offline_support import OfflineTest

from thrifty_search import router, server, yearly_limits

TODAY = date(2026, 12, 30)


def snippet(question: str, today: date = TODAY) -> str:
    records = yearly_limits.records_for(question, today)
    return records[0]["snippet"] if records else ""


class TableFile(unittest.TestCase):
    def test_every_value_names_an_irs_document_and_a_check_date(self):
        values = yearly_limits._table().values()
        self.assertEqual(len(values), 32)
        for value in values:
            self.assertEqual(urlparse(value.source).hostname, "www.irs.gov")
            self.assertRegex(value.checked_on, r"^20\d\d-\d\d-\d\d$")
            self.assertIn(value.year, ("2025", "2026"))


class Answered(unittest.TestCase):
    CASES = {
        "401k contribution limit 2026": "401k employee deferral: $24,500",
        "what is the 401(k) limit for 2025?": "deferral: $23,500",
        "how much can I contribute to my 401k in 2026": "$24,500",
        "403b employee deferral limit 2026": "403b employee deferral: $24,500",
        "401k catch-up limit 2026": "age 50+: $8,000; 401k catch-up, age "
                                    "60-63: $11,250",
        "401k catch up age 60-63 2025": "age 60-63: $11,250",
        "ira contribution limit 2026": "combined: $7,500; catch-up age 50+: "
                                       "$1,100",
        "Roth IRA limit 2025": "$7,000; catch-up age 50+: $1,000",
        "IRA catch-up contribution 2026": "age 50+: $1,100",
        "hsa family contribution limit 2026": "HSA family: $8,750",
        "HSA limit self-only 2025": "HSA self-only: $4,300",
        "hsa limits 2026": "self-only: $4,400; HSA family: $8,750",
        "health care fsa limit 2026": "$3,400; maximum carryover, if the plan "
                                      "allows it: $680",
        "FSA carryover 2025": "$660",
        "standard deduction 2025 single": "single: $15,750",
        "standard deduction married filing jointly 2026": "jointly: $32,200",
        "married filing separately standard deduction 2026": "separately: "
                                                             "$16,100",
        "head of household standard deduction 2025": "household: $23,625",
        "standard deduction 2026": "single: $16,100; married filing jointly: "
                                   "$32,200",
        "additional standard deduction over 65 single 2026": "unmarried: "
                                                             "$2,050",
        "standard deduction for married seniors 2025": "married: $1,600",
        "gift tax annual exclusion 2026": "per recipient: $19,000",
        "annual gift tax limit 2025": "$19,000",
    }

    def test_questions_get_the_table_value(self):
        for question, expected in self.CASES.items():
            with self.subTest(question):
                self.assertIn(expected, snippet(question))

    def test_no_year_means_the_current_one(self):
        self.assertIn("Tax year 2026", snippet("401k contribution limit"))


class LeftToSearch(unittest.TestCase):
    CASES = (
        "401k contribution limit 2027",
        "401k contribution limit 2024",
        "401k limit 2025 vs 2026",
        "401k total contribution limit 2026",
        "401k employer and employee limit 2026",
        "401k limit for over 50 2026",
        "401k loan limit",
        "401k income limit 2026",
        "simple ira contribution limit 2026",
        "sep ira limit 2026",
        "roth ira income limit 2026",
        "ira deduction phase out 2026",
        "what is a roth ira",
        "hsa catch up contribution 2026",
        "hsa deductible 2026",
        "hsa out of pocket maximum 2026",
        "dependent care fsa limit 2026",
        "limited purpose fsa limit 2026",
        "california standard deduction 2025",
        "standard deduction for dependents 2026",
        "standard deduction vs itemized 2026",
        "lifetime gift tax exemption 2026",
        "gift tax exemption 2026",
        "gift tax limit non citizen spouse 2026",
        "gift card limit",
        "next year 401k limit",
        "401k and ira limits 2026",
    )

    def test_other_quantities_and_years_are_not_claimed(self):
        for question in self.CASES:
            with self.subTest(question):
                self.assertIsNone(yearly_limits.records_for(question, TODAY))

    def test_a_year_past_the_table_is_not_claimed_without_one_named(self):
        self.assertIsNone(yearly_limits.records_for(
            "401k contribution limit", date(2027, 1, 2)))


class Routed(OfflineTest):
    def test_the_table_record_comes_first_without_any_search(self):
        with mock.patch.object(router.mw, "run") as search:
            found = router.answer("401k contribution limit 2026")
        search.assert_not_called()
        record = found["payload"]["records"][0]
        self.assertIn("$24,500", record["snippet"])
        self.assertEqual(record["url"],
                         "https://www.irs.gov/pub/irs-drop/n-25-67.pdf")

    def test_unmatched_year_falls_through_to_search(self):
        with mock.patch.object(router.mw, "run", return_value={}) as search, \
                mock.patch.object(router.verticals, "lookup",
                                  return_value=None):
            router.answer("401k contribution limit 2027")
        search.assert_called_once()

    def test_web_search_output_carries_the_value_and_source(self):
        out = server.web_search("gift tax annual exclusion 2026")
        self.assertIn("$19,000", str(out))
        self.assertIn("rp-25-32.pdf", str(out))


if __name__ == "__main__":
    unittest.main()
