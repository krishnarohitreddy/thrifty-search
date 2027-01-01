# Why Thrifty Search

The README explains what this server does and how to install it. This page
explains *why it exists*: the problem you actually hit when your language
model searches the web by browsing, why that problem costs you money and
reliability, and what this server does about it — with the measurements
behind each claim.

## The problem: browsing is uncontrolled

When a model needs a fact it does not hold, the default behaviour is to
browse: run a search, open the top pages, and read them. That hands your
token budget, and the reliability of the answer, to whatever the web
returns.

**You pay for whole pages, not for the fact.** Web pages are written for
people — navigation, boilerplate, advertising, and prose wrapped around
the one or two facts your model needs. Measured fairly (see below), one
browsing search step puts a median of **9,742 tokens** of retrieved text
in front of the model to answer a single question. You are billed for all
of it, and billed again on every later turn that re-processes the context.

**The cost is unpredictable.** One question returns a short page; the next
returns three long ones. There is no budget you can set and no ceiling you
can enforce. If your agent searches many times a day, the search step is a
meter you cannot read in advance.

**What comes back is unverified.** Retrieved pages contain links whose
displayed name does not match where they actually lead, records for an
accessory presented as the item itself, and flatly contradictory values
for the same field. A model told to pick the best answer picks *something*
— including the decoy with the lowest price. Nothing in the browsing path
checks any of this before it reaches your model.

**You cannot tell "no answer" from "no reliable answer."** When browsing
finds nothing solid, the model still has a pile of text in front of it and
tends to answer from it anyway. A confident wrong answer costs more than
an honest refusal.

**Irrelevant text is not just expensive — it makes answers worse.** Every
token of retrieved boilerplate is context your model is not spending on
your actual task, and irrelevant context measurably degrades model
output. On the search step, paying more can mean getting less.

## What Thrifty Search does about it

Thrifty Search sits between your model and the web as a search tool with a
contract, one clause per problem above:

- **A fixed token budget, set in advance.** Every response is packed under
  a single budget (800 tokens by default) before it is returned. The
  budget is a hard bound enforced by deterministic code — not a target,
  and not something any other stage can exceed. You know the most a search
  step can cost before you run it.
- **Several sources, one shaped answer.** A request fans out in parallel
  across the source kinds that fit it. Returns are normalised into a
  common record format — the material fields, a source identity, a
  retrieval timestamp — and packed field by field, most important first,
  so a tight budget drops the least important details instead of cutting a
  record off mid-thought.
- **Deterministic validation before anything reaches you.** Every record
  must pass checks that are rules, not judgement calls. Links are decoded
  to their real destination and the record is rejected if that destination
  does not match the identity it claims — the decoy-seller pattern above
  is caught by construction. Records for the wrong item (an accessory, a
  variant, a replacement part) are excluded by identifier rules, and
  values outside a plausibility band for their kind are dropped or
  flagged.
- **A refusal instead of a guess.** If two sources give irreconcilable
  values for the same field and no stored rule resolves it, both are
  dropped. If nothing survives validation, you get a structured
  "no reliable result" response — visibly different from an answer —
  instead of the least-bad guess presented as fact.
- **Freshness you can see.** Repeat questions are served from a cache
  governed by per-kind freshness limits — on the order of seconds for
  fast-changing values, a day or more for stable reference material — and
  every record carries the time it was retrieved, so staleness is visible
  rather than silent. Warm-cache answers return in roughly 0.2–0.4 ms. In
  real agent traffic about two-thirds of search calls repeat a question
  asked earlier the same week, so the cache case is the common case.
- **Model help, on a leash (the Pro tier).** An optional tier lets a small
  model propose query repairs, extractions, and record selections. A
  proposal is admitted only when a deterministic check verifies it — an
  extracted value must arrive with a verbatim passage that actually occurs
  in the retrieved text. The model cannot add records, exceed the budget,
  or undo an exclusion. The Core tier uses no model at all and costs
  nothing per call.

## The evidence

The numbers come from a frozen benchmark of **275 questions** with
expected answers fixed in advance and mechanical scoring, and from a
**fair-capture** comparison: for 50 paired questions, the browsing side's
searches and opened pages were captured *in full* and counted with the
same tokenisation rule applied to both sides. (An earlier comparison that
counted only stored extracts understated browsing's cost by more than an
order of magnitude; only the corrected measurement is used here.) The
full methodology — including the ways token comparisons mislead — is
written up in two papers currently under review at IEEE COMPSAC 2027 and
IEEE BigDataService 2027.

| | Expected answer found | Median tokens per question | Model cost per question |
|---|---|---|---|
| Built-in browsing (fair capture) | 99.3% of the full set | 9,742 | — |
| Thrifty Search — Core | 85.8% | 715 | $0 |
| Thrifty Search — Pro | 92.0% | 725 | ≈ $0.008 |

On the paired 50 questions, the engine's median of **736 tokens** against
browsing's **9,742** is a **13.2× reduction — on the search step only**.
That scope is part of the claim: it covers the tokens a search tool places
in front of your model per question. It says nothing about reasoning,
code, or conversation tokens, and we claim nothing about those.

## What that saves

Per question, the search step drops from roughly 9,700 tokens to roughly
700–750. Whether that is a large saving depends on how much your agent
searches:

- **At workload scale:** in seven days of real agent use — **350 search
  calls** — an estimated **≈84% of the week's web-payload tokens (about
  1.2 million tokens)** would have been avoided had Thrifty Search served
  the workload, before counting the extra effect of caching the repeats.
- **In context terms:** every search leaves roughly 9,000 fewer tokens
  sitting in your model's context — tokens that would otherwise be re-read
  and re-billed on later turns, and that crowd out the material you want
  the model reasoning about.

## The honest limit

On raw coverage, browsing still wins: the baseline found an answer for
**99.3%** of the benchmark questions, against 85.8% for Core and 92.0% for
Pro. That is expected — browsing is scored on full page text, with no
extraction step in which an answer can be lost, and it pays roughly
10,000 tokens per question for the privilege. Thrifty Search does not
claim to find more. It claims the search step should have a **known cost,
a shaped result with provenance, and checks that refuse rather than
guess**. If you search occasionally and token cost is no object, browsing
is fine. If your agent searches all day, the uncontrolled meter — in cost,
in context, and in unverified content reaching your model — is the problem
this server exists to remove.

## Where this is going: stores

The same layer is being extended to local commerce. Stores publish a
catalogue of what they actually stock; agents search it through Thrifty
Search and get the store's real price, stock, address, and contact path.
Thrifty is the discovery layer only: the purchase happens at the store,
the way that store already sells, and the store keeps the sale. No
checkout, no commission, no middleman inserted into the transaction —
search is the product, and the store keeps its customer.
