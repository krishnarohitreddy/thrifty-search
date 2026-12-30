"""Phase-3 round-10 fixes (batch-10 diagnosis).

1. Balanced budget trim: batch 10's #552 (capital + currency of
   New Zealand) kept records from only 2 of its 4 subs — once
   every sub sat at the round-7 floor of 2, plain end-pops ate
   the globally-last sub (currency) to zero. Drops now come from
   a sub holding the maximum count, so no sub reaches zero while
   another sub holds more.
2. Multi-part split lookahead gains 'into': #562 ('...and into
   which bay does it flow?') never split at all.
3. Chemical-symbol sub: #509/#554/#564 — natural-language subs
   fill the pool with generic chemistry articles and the
   element's own article never enters; a symbol-first sub
   ('Ni chemical element') gives it a route in.
4. Creator-sub guard: only for a genuine capitalised entity —
   #561's fallback entity produced the gibberish sub
   'discovered the circulation of the blood discoverer'.
"""
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from thrifty_search import middleware  # noqa: E402
from thrifty_search.planner import plan_rules  # noqa: E402


def _fat_payload(sub_counts):
    records = []
    for sub, n in sub_counts:
        for i in range(n):
            records.append({
                "title": f"{sub} record {i}",
                "url": f"https://example.org/{sub}/{i}",
                "snippet": "s " * 60,
                "key_facts": "k " * 200,
                "sub_query": sub,
            })
    return {"question": "q", "records": records}


class TestBalancedTrim(unittest.TestCase):
    def test_no_sub_starved_while_another_holds_more(self):
        payload = _fat_payload([("a", 3), ("b", 3), ("c", 3), ("d", 3)])
        middleware._enforce_budget(payload)
        counts = {}
        for r in payload["records"]:
            counts[r["sub_query"]] = counts.get(r["sub_query"], 0) + 1
        self.assertEqual(set(counts), {"a", "b", "c", "d"})
        self.assertLessEqual(max(counts.values()) - min(counts.values()), 1)
        self.assertLessEqual(
            middleware.est_tokens(json.dumps(payload)),
            middleware.TOKEN_BUDGET + 60)  # shave loop leaves <= cap

    def test_single_sub_still_trims(self):
        payload = _fat_payload([("only", 8)])
        middleware._enforce_budget(payload)
        self.assertGreaterEqual(len(payload["records"]), 1)
        self.assertLess(
            middleware.est_tokens(json.dumps(payload)),
            middleware.est_tokens(json.dumps(_fat_payload([("only", 8)]))))


class TestIntoSplit(unittest.TestCase):
    def test_and_into_splits(self):
        subs = plan_rules(
            "What is the main river of India and into which bay "
            "does it flow?")
        self.assertTrue(any("bay" in s and "India" in s for s in subs))
        self.assertGreaterEqual(len(subs), 3)


class TestChemicalSymbolSub(unittest.TestCase):
    def test_symbol_first_sub(self):
        subs = plan_rules(
            "Which element has the chemical symbol Ni and what is "
            "its atomic number?")
        self.assertIn("Ni chemical element", subs)

    def test_no_symbol_sub_for_other_questions(self):
        subs = plan_rules("What is the chemical symbol for gold?")
        self.assertFalse(any("chemical element" == s.split()[-2] + " " +
                             s.split()[-1] and s[0].isupper()
                             for s in subs if len(s.split()) == 3))


class TestCreatorGuard(unittest.TestCase):
    def test_no_gibberish_creator_sub_for_fallback_entity(self):
        subs = plan_rules(
            "Who discovered the circulation of the blood and what "
            "was his nationality?")
        self.assertFalse(any(s.endswith("discoverer") for s in subs))

    def test_creator_sub_kept_for_named_work(self):
        subs = plan_rules(
            "Who wrote the novel The Hobbit and in which country "
            "was he born?")
        self.assertIn("The Hobbit author", subs)


if __name__ == "__main__":
    unittest.main()
