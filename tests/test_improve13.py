"""Phase-3 round-13 fixes (batch-13 diagnosis).

Batch 13 (36/50) split into three fixable mechanics:

1. The capital/capital-punishment collision a third time
   (#707 Romania: the part-0 sub 'capital of Romania' pulled
   'Capital punishment in Romania' into the records).
   -> extract.title_adjust demotes punishment titles -3.0 on
   capital-city questions.
2. The incumbent's name still sat deeper in the office lead
   than the batch-11 role take reached (#732 South Africa:
   key_facts cut mid-third-sentence). -> middleware role take
   widened to 5 sentences / 700 chars (cap 900); exercised
   here through extract.answer_sentences at the new
   parameters, per the test_improve11 pattern.
3. 'First ...' questions pooled recent year-articles (#714
   Lagerlof, #742 Bunche: '2022/2025 Nobel Prize ...'
   titles). -> title_adjust demotes year-headed titles -2.0
   when the question asks for a first/earliest.
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from thrifty_search import extract  # noqa: E402

SA_LEAD = (
    "The president of South Africa is the head of state and head of "
    "government of the Republic of South Africa. The president "
    "directs the executive branch of the government and is the "
    "commander-in-chief of the defence force. The president is "
    "elected by the National Assembly, the lower house of "
    "Parliament, and is usually the leader of the largest party. "
    "Along with F. W. de Klerk, the last apartheid president, the "
    "office has been held by figures central to the country's "
    "transition to democracy. The current president is Cyril "
    "Ramaphosa, who took office on 25 May 2019 following the "
    "general election of that year.")


class TestCapitalPunishmentDemote(unittest.TestCase):
    def test_punishment_title_demoted_on_capital_question(self):
        adj = extract.title_adjust(
            "Capital punishment in Romania",
            "What is the capital of Romania and what is its "
            "currency?")
        self.assertLessEqual(adj, -3.0)

    def test_punishment_title_kept_on_punishment_question(self):
        adj = extract.title_adjust(
            "Capital punishment in Romania",
            "When was capital punishment abolished in Romania?")
        self.assertGreater(adj, -3.0)

    def test_country_title_not_demoted(self):
        adj = extract.title_adjust(
            "Romania", "What is the capital of Romania?")
        self.assertGreater(adj, -3.0)


class TestYearTitleDemote(unittest.TestCase):
    def test_year_title_demoted_on_first_question(self):
        adj = extract.title_adjust(
            "2022 Nobel Prize in Literature",
            "Who was the first woman to receive a Nobel Prize in "
            "Literature?")
        self.assertLessEqual(adj, -1.0)

    def test_year_title_kept_on_year_question(self):
        adj = extract.title_adjust(
            "2022 Nobel Prize in Literature",
            "Who won the Nobel Prize in Literature in 2022?")
        self.assertGreaterEqual(adj, 0.0)


class TestRoleLeadDepthRound2(unittest.TestCase):
    def test_name_reachable_at_new_role_parameters(self):
        picked = extract.answer_sentences(
            SA_LEAD, "Who is the President of South Africa?",
            "President of South Africa", limit=700, max_sentences=5)
        self.assertIn("Ramaphosa", picked)

    def test_wider_take_keeps_more_lead_sentences(self):
        # answer_sentences is score-based, not positional: the
        # live #732 miss came from the char/sentence caps cutting
        # the joined facts, so the honest check is that the new
        # parameters retain at least as much of the lead, name
        # included, as the old ones did.
        old = extract.answer_sentences(
            SA_LEAD, "Who is the President of South Africa?",
            "President of South Africa", limit=420, max_sentences=3)
        new = extract.answer_sentences(
            SA_LEAD, "Who is the President of South Africa?",
            "President of South Africa", limit=700, max_sentences=5)
        self.assertGreaterEqual(len(new), len(old))


if __name__ == "__main__":
    unittest.main()
