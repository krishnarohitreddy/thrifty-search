"""LLM-assist stack for the search pipeline (the "pro" tier).

Needs the optional dependency (pip install -e '.[pro]') and
ANTHROPIC_API_KEY; without the key nothing here runs.

Three assists, all Claude Haiku 4.5, temperature 0, wired into
middleware._run_once ONLY on the pro tier (tiers.py: THRIFTY_SEARCH_TIER=pro,
or the legacy override LLM_ASSIST=on; default tier is core — the
deterministic pipeline is unchanged and needs no API key):

  V1 query repair   — reformulate a weak sub-query once,
                      entity-focused; the caller re-fetches and
                      merges the repaired pool into the candidates
  V4 LLM extraction — verbatim quotes from the already-fetched page
                      texts; a deterministic substring check discards
                      any quote not literally present in its source,
                      so no unverified text can enter a record
  V2 record ranking — order candidate records by "contains the
                      direct, complete answer" before the
                      deterministic budget trim

(V3 sense check was evaluated in the study and DROPPED — it changed
zero outcomes; it is deliberately not ported.)

Each question costs money on your Anthropic account. Every call is
logged (tokens, estimated cost, latency) to $LLM_ASSIST_LOG when set.
"""
import json
import os
import re
import time

MODEL = "claude-haiku-4-5-20251001"
IN_PER_M = 1.0
OUT_PER_M = 5.0


def api_key() -> str:
    """Anthropic key, from the environment only."""
    return os.environ.get("ANTHROPIC_API_KEY", "").strip()


def assist_enabled() -> bool:
    """The stack runs only on the pro tier (tiers.py) and only when
    ANTHROPIC_API_KEY is set."""
    from . import tiers
    return tiers.assist_enabled() and bool(api_key())


def cost_usd(input_tokens: int, output_tokens: int) -> float:
    return input_tokens / 1e6 * IN_PER_M + output_tokens / 1e6 * OUT_PER_M


class HaikuClient:
    """One Messages call per invocation via the official SDK."""

    def __init__(self, log_path: str = None):
        if log_path is None:
            log_path = os.environ.get("LLM_ASSIST_LOG") or None
        self.log_path = log_path
        self.calls = []

    def call(self, system: str, user: str, max_tokens: int = 300,
             tag: str = "") -> str:
        import anthropic  # optional dependency: the "pro" extra

        client = anthropic.Anthropic(api_key=api_key(), timeout=120)
        t0 = time.perf_counter()
        message = client.messages.create(
            model=MODEL, max_tokens=max_tokens, system=system,
            messages=[{"role": "user", "content": user}],
            # not a named argument in current SDKs; the model accepts it
            extra_body={"temperature": 0})
        ms = (time.perf_counter() - t0) * 1000
        text = "".join(b.text for b in message.content if b.type == "text")
        usage = {"input_tokens": message.usage.input_tokens,
                 "output_tokens": message.usage.output_tokens}
        rec = {"tag": tag, "model": MODEL,
               "input_tokens": usage.get("input_tokens", 0),
               "output_tokens": usage.get("output_tokens", 0),
               "cost_usd": round(cost_usd(usage.get("input_tokens", 0),
                                           usage.get("output_tokens", 0)), 6),
               "latency_ms": round(ms, 1)}
        self.calls.append(rec)
        if self.log_path:
            with open(self.log_path, "a") as fh:
                fh.write(json.dumps(rec) + "\n")
        return text

    def totals(self) -> dict:
        return {"calls": len(self.calls),
                "input_tokens": sum(c["input_tokens"] for c in self.calls),
                "output_tokens": sum(c["output_tokens"] for c in self.calls),
                "cost_usd": round(sum(c["cost_usd"] for c in self.calls), 4),
                "latency_ms": round(sum(c["latency_ms"] for c in self.calls), 1)}


def _json_from(text: str):
    m = re.search(r"(\[.*\]|\{.*\})", text, re.S)
    if not m:
        return None
    try:
        return json.loads(m.group(1))
    except Exception:
        return None


def rank_records(client: HaikuClient, question: str,
                 records: list) -> list:
    """V2: return a permutation of record indices, best first."""
    lines = []
    for i, r in enumerate(records):
        lines.append(
            f"[{i}] ({r.get('sub_query', '')}) {r.get('title', '')} — "
            f"{(r.get('snippet') or '')[:200]} "
            f"{(r.get('key_facts') or '')[:260]}")
    text = client.call(
        "You rank search records for a question-answering system. "
        "Reply with ONLY a JSON array of the record indices, ordered "
        "so the records most likely to contain the DIRECT, COMPLETE "
        "answer to the question come first. A record that answers "
        "only half of a two-part question ranks below one that "
        "answers both halves. Wrong-sense records (same words, "
        "different meaning) rank last. Include every index once.",
        f"Question: {question}\n\nRecords:\n" + "\n".join(lines),
        max_tokens=200, tag="v2_rank")
    order = _json_from(text)
    if not isinstance(order, list):
        return list(range(len(records)))
    seen, out = set(), []
    for i in order:
        if isinstance(i, int) and 0 <= i < len(records) and i not in seen:
            seen.add(i)
            out.append(i)
    out += [i for i in range(len(records)) if i not in seen]
    return out


def repair_queries(client: HaikuClient, question: str,
                   weak_subs: list) -> dict:
    """V1: one reformulated, entity-focused query per weak sub-query."""
    text = client.call(
        "You repair web search queries that returned weak results. "
        "For each numbered sub-query, write ONE replacement query "
        "that names the specific entity or article most likely to "
        "contain the answer (e.g. 'Shanghai Tower height', not "
        "'how tall is the Shanghai Tower'). Keep it short. Reply "
        "with ONLY a JSON object mapping the number (as a string) "
        "to the replacement query.",
        f"Question: {question}\n\nWeak sub-queries:\n" +
        "\n".join(f"{i}. {s}" for i, s in enumerate(weak_subs)),
        max_tokens=250, tag="v1_repair")
    data = _json_from(text)
    if not isinstance(data, dict):
        return {}
    out = {}
    for k, v in data.items():
        try:
            i = int(k)
        except Exception:
            continue
        if 0 <= i < len(weak_subs) and isinstance(v, str) and v.strip():
            out[i] = v.strip()
    return out


MAX_TOTAL_CHARS = 24000


def extract_quotes(client: HaikuClient, question: str,
                   fetched: list) -> list:
    """V4: verbatim answer quotes from the fetched texts.

    `fetched` entries are dicts with lead/page/title/url (the texts
    the pipeline already fetched — no new upstream calls). Returns
    [(source_index, quote)] with every quote VERIFIED as a literal
    substring (whitespace-normalised) of its source text: unverified
    text never enters a record."""
    blocks, total = [], 0
    for i, f in enumerate(fetched):
        text = ((f.get("lead") or "") + "\n" + (f.get("page") or ""))
        text = re.sub(r"\s+", " ", text).strip()
        room = MAX_TOTAL_CHARS - total
        if room <= 400:
            break
        text = text[:min(len(text), 6000, room)]
        total += len(text)
        blocks.append(f"[{i}] {f.get('title', '')}\n{text}")
    if not blocks:
        return []
    reply = client.call(
        "You extract answer evidence for a question-answering "
        "system. From the numbered source texts, pick the sentences "
        "that DIRECTLY answer the question — for a two-part question "
        "you need evidence for BOTH parts, from any sources. Copy "
        "each sentence EXACTLY as it appears (verbatim, no "
        "paraphrase). Reply with ONLY a JSON array of objects "
        "{\"source\": <number>, \"quote\": \"<verbatim sentence>\"} "
        "— at most 4 entries, or [] if no source contains the "
        "answer.",
        f"Question: {question}\n\nSources:\n" + "\n\n".join(blocks),
        max_tokens=500, tag="v4_extract")
    data = _json_from(reply)
    if not isinstance(data, list):
        return []
    out = []
    for item in data:
        if not isinstance(item, dict):
            continue
        i, q = item.get("source"), item.get("quote")
        if not isinstance(i, int) or not (0 <= i < len(fetched)):
            continue
        if not isinstance(q, str) or len(q) < 12:
            continue
        src = re.sub(r"\s+", " ",
                     (fetched[i].get("lead") or "") + " " +
                     (fetched[i].get("page") or ""))
        if re.sub(r"\s+", " ", q).strip() in src:
            out.append((i, q.strip()))
    return out
