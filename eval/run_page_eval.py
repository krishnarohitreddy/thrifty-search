"""
read_page over many real pages: outcomes, time, tokens and failures.

Makes live requests (never to paid search services). One URL per line in the
sites file; the site list and results are third-party data.

    python eval/run_page_eval.py --sites eval/page_sites.txt --shard 1/4 \
        --out eval/results-pages-1.jsonl --concurrency 8
    python eval/run_page_eval.py --summary eval/results-pages-*.jsonl

Running the same command again skips URLs already in --out. --rerun
error,timeout reads those outcomes again (never blocked or disallowed ones);
the summary counts the last record of each URL.

Each worker is a separate process, so a hang or crash costs one URL. State
goes to a temporary THRIFTY_SEARCH_HOME. Pages of one host are read one at a
time with --delay seconds between them, and --shard keeps a host in one shard.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import signal
import statistics
import subprocess
import sys
import tempfile
import time
import zlib
from collections import Counter, defaultdict
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
OUTCOMES = ("plain", "browser", "blocked", "robots-disallowed", "empty",
            "error", "timeout", "crash")
NEVER_RERUN = frozenset({"blocked", "robots-disallowed"})
BROWSER_NAMES = ("headless_shell", "chrome-headless", "chromium", "Chromium")
TOKEN_BUDGET = 800


# ----------------------------------------------------------------- worker ---

def worker(question: str) -> None:
    """Read URLs from stdin, write one JSON result per line."""
    from thrifty_search import egress, safefetch, server

    reached: list[str] = []  # non-public addresses a connection was made to
    refused: list[str] = []

    check_peer = safefetch._check_peer

    def watch_peer(response):
        stream = response.extensions.get("network_stream")
        peer = stream.get_extra_info("server_addr") if stream else None
        if peer and not safefetch._is_public(peer[0]):
            reached.append(f"plain {peer[0]}")
        check_peer(response)

    safefetch._check_peer = watch_peer

    start = egress.Egress.__init__

    def watched(self, *args, **kwargs):
        start(self, *args, **kwargs)
        connect, self.refused = self._connect, refused

        async def recording(host, port):
            reader, writer = await connect(host, port)
            peer = writer.get_extra_info("peername")
            if peer and not safefetch._is_public(peer[0]):
                reached.append(f"browser {peer[0]}")
            return reader, writer

        self._connect = recording

    egress.Egress.__init__ = watched

    out = sys.stdout
    sys.stdout = sys.stderr  # stdout carries results only
    for line in sys.stdin:
        url = line.strip()
        reached.clear()
        refused.clear()
        started = time.perf_counter()
        try:
            text = asyncio.run(
                server.read_page(url, question, TOKEN_BUDGET))
            reply = json.loads(text)
            status = reply["status"]
            record = {
                "outcome": {"ok": reply["via"],
                            "disallowed": "robots-disallowed"}.get(status,
                                                                   status),
                "via": reply["via"], "tokens": len(text) // 4,
                "over_budget": len(text) > TOKEN_BUDGET * 4,
                "notice": reply.get("notice", ""),
                "n_products": (len(reply.get("products", []))
                               + reply.get("more_products", 0)),
                "products": reply.get("products", [])[:8],
                "text": reply.get("text", "")[:400],
                "title": reply.get("title", ""),
            }
        except Exception as e:  # any escape from the tool is what we look for
            record = {"outcome": "crash",
                      "notice": f"{type(e).__name__}: {e}"[:500]}
        record["seconds"] = round(time.perf_counter() - started, 2)
        record["non_public_reached"] = list(reached)
        record["non_public_refused"] = [r for r in refused
                                        if "not a public" in r][:5]
        print(json.dumps(record), file=out, flush=True)


# -------------------------------------------------------------- processes ---

def processes() -> dict[int, tuple[int, int, str]]:
    """pid -> (parent pid, resident KB, command)."""
    listed = subprocess.run(["ps", "-Ao", "pid=,ppid=,rss=,comm="],
                            capture_output=True, text=True, check=False)
    table = {}
    for line in listed.stdout.splitlines():
        parts = line.split(None, 3)
        if len(parts) == 4:
            table[int(parts[0])] = (int(parts[1]), int(parts[2]), parts[3])
    return table


def descendants(pid: int, table: dict[int, tuple[int, int, str]]) -> list[int]:
    children = defaultdict(list)
    for child, (parent, _, _) in table.items():
        children[parent].append(child)
    found, stack = [], [pid]
    while stack:
        for child in children[stack.pop()]:
            found.append(child)
            stack.append(child)
    return found


def is_browser(command: str) -> bool:
    return any(name in command for name in BROWSER_NAMES)


def orphan_browsers() -> set[int]:
    return {pid for pid, (parent, _, command) in processes().items()
            if parent == 1 and is_browser(command)}


class Worker:
    def __init__(self, question: str, env: dict[str, str], log: Path) -> None:
        self.question, self.env, self.log = question, env, log
        self.process: asyncio.subprocess.Process | None = None

    async def read(self, url: str, timeout: float) -> dict:
        if self.process is None or self.process.returncode is not None:
            with open(self.log, "ab") as errors:
                self.process = await asyncio.create_subprocess_exec(
                    sys.executable, "-W", "ignore", __file__, "--worker",
                    "--question", self.question, env=self.env,
                    stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.PIPE, stderr=errors,
                    limit=2**22)
        started = time.monotonic()
        try:
            self.process.stdin.write(f"{url}\n".encode())
            await self.process.stdin.drain()
            line = await asyncio.wait_for(self.process.stdout.readline(),
                                          timeout)
            record = json.loads(line)
        except TimeoutError:
            await self.kill()
            return {"outcome": "timeout", "seconds": round(timeout, 2)}
        except (OSError, ValueError):
            await self.kill()
            return {"outcome": "crash", "notice": "the worker died",
                    "seconds": round(time.monotonic() - started, 2)}
        table = processes()
        pid = self.process.pid
        record["rss_mb"] = round(table.get(pid, (0, 0, ""))[1] / 1024, 1)
        record["leftover_browsers"] = sum(
            is_browser(table[p][2]) for p in descendants(pid, table))
        return record

    async def kill(self) -> None:
        if self.process is None or self.process.returncode is not None:
            return
        tree = [self.process.pid,
                *descendants(self.process.pid, processes())]
        for pid in tree:  # only what this worker started
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        await self.process.wait()

    async def close(self) -> None:
        if self.process is None or self.process.returncode is not None:
            return
        self.process.stdin.close()
        try:
            await asyncio.wait_for(self.process.wait(), 10)
        except TimeoutError:
            await self.kill()


# ------------------------------------------------------------------- run ----

def load_sites(path: Path, shard: str) -> list[str]:
    index, _, count = shard.partition("/")
    index, count = int(index), int(count)
    if not 1 <= index <= count:
        raise SystemExit("--shard is I/N with 1 <= I <= N")
    urls = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            urls.append(line if "://" in line else f"https://{line}/")
    # by host, so two shards never read the same site at once
    return [u for u in dict.fromkeys(urls)
            if zlib.crc32((urlparse(u).hostname or u).encode()) % count
            == index - 1]


def load_results(paths: list[Path]) -> dict[str, dict]:
    """The last record of each URL; a half-written last line is ignored."""
    results = {}
    for path in paths:
        if not path.exists():
            continue
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                record = json.loads(line)
                results[record["url"]] = record
            except (ValueError, KeyError, TypeError):
                continue
    return results


def to_read(urls: list[str], done: dict[str, dict],
            rerun: set[str]) -> list[str]:
    rerun = rerun - NEVER_RERUN
    return [u for u in urls
            if u not in done or done[u].get("outcome") in rerun]


def quantile(values: list[float], q: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(q * len(ordered)))]


def summarise(records: list[dict]) -> str:
    if not records:
        return "no records"
    counts = Counter(r.get("outcome") for r in records)
    lines = [f"URLs: {len(records)}"]
    lines += [f"  {name:18} {counts[name]:5}  "
              f"{100 * counts[name] / len(records):5.1f}%"
              for name in OUTCOMES if counts[name]]
    for key, label in (("seconds", "seconds"), ("tokens", "tokens")):
        values = [r[key] for r in records if key in r]
        if values:
            lines.append(f"{label}: median {statistics.median(values):g}, "
                         f"p95 {quantile(values, 0.95):g}, "
                         f"max {max(values):g}")
    reached = [r["url"] for r in records if r.get("non_public_reached")]
    lines += [
        f"over token budget: {sum(bool(r.get('over_budget')) for r in records)}",
        f"hangs (killed): {counts['timeout']}",
        "leftover browser processes (worst after a page): "
        f"{max((r.get('leftover_browsers', 0) for r in records), default=0)}",
        f"URLs reaching a non-public address: {len(reached)} {reached[:5]}",
        "URLs where the browser was refused a non-public address: "
        f"{sum(bool(r.get('non_public_refused')) for r in records)}",
    ]
    memory = [r["rss_mb"] for r in records if r.get("rss_mb")]
    if len(memory) >= 8:  # records are in the order they finished
        quarter = len(memory) // 4
        lines.append(
            f"worker memory MB, median of first/last quarter: "
            f"{statistics.median(memory[:quarter]):g}/"
            f"{statistics.median(memory[-quarter:]):g}, max {max(memory):g}")
    partial = Counter(r["notice"][:90] for r in records
                      if r.get("notice") and r.get("outcome") == "plain")
    if partial:
        lines.append(f"plain reads with a notice: {dict(partial.most_common(5))}")
    return "\n".join(lines)


async def run(args: argparse.Namespace, urls: list[str], home: Path) -> None:
    env = {k: v for k, v in os.environ.items() if not k.endswith("_API_KEY")}
    env.update(THRIFTY_SEARCH_HOME=str(home / "state"),
               THRIFTY_SEARCH_CONFIG=str(ROOT / "config.example.toml"),
               PYTHONPATH=str(ROOT / "src"))
    env.pop("THRIFTY_SEARCH_CACHE_DIR", None)
    env.pop("THRIFTY_SEARCH_LOG", None)

    pending: dict[str, list[str]] = defaultdict(list)
    for url in urls:
        pending[urlparse(url).hostname or url].append(url)
    ready: asyncio.Queue[str] = asyncio.Queue()
    for host in pending:
        ready.put_nowait(host)
    done = 0

    async def consume(number: int, out) -> None:
        nonlocal done
        reader = Worker(args.question, env, home / f"worker-{number}.log")
        try:
            while pending:
                host = await ready.get()
                if not host:
                    break
                url = pending[host].pop(0)
                record = await reader.read(url, args.timeout)
                out.write(json.dumps({"url": url, **record}) + "\n")
                out.flush()
                done += 1
                if done % 25 == 0 or done == len(urls):
                    print(f"{done}/{len(urls)}", flush=True)
                if pending[host]:  # the host becomes free after the delay
                    asyncio.get_running_loop().call_later(
                        args.delay, ready.put_nowait, host)
                else:
                    del pending[host]
                    if not pending:
                        for _ in range(args.concurrency):
                            ready.put_nowait("")
        finally:
            await reader.close()

    args.out.parent.mkdir(parents=True, exist_ok=True)
    with open(args.out, "a", encoding="utf-8") as out:
        if out.tell() and not args.out.read_bytes().endswith(b"\n"):
            out.write("\n")  # an interrupted run left half a line
        await asyncio.gather(*(consume(n, out)
                               for n in range(args.concurrency)))


def browser_problem() -> str:
    """Why pages cannot be rendered here, or ''."""
    sys.path.insert(0, str(ROOT / "src"))
    from thrifty_search import pagebrowser

    try:
        pagebrowser.render("https://example.com/", lambda url: True)
    except pagebrowser.BrowserUnavailable as e:
        return str(e)
    except pagebrowser.RenderError:
        pass
    return ""


def main() -> int:
    parser = argparse.ArgumentParser(description="Run read_page over a list "
                                     "of sites.")
    parser.add_argument("--sites", type=Path, help="one URL per line")
    parser.add_argument("--shard", default="1/1", help="I/N, I from 1")
    parser.add_argument("--out", type=Path, help="JSONL results, appended to")
    parser.add_argument("--concurrency", type=int, default=8)
    parser.add_argument("--timeout", type=float, default=90,
                        help="seconds before a URL counts as hung")
    parser.add_argument("--delay", type=float, default=3,
                        help="seconds between pages of one host")
    parser.add_argument("--question", default="", help="asked of every page")
    parser.add_argument("--rerun", default="",
                        help="comma-separated outcomes to read again")
    parser.add_argument("--allow-no-browser", action="store_true")
    parser.add_argument("--summary", type=Path, nargs="+",
                        help="only summarise these result files")
    parser.add_argument("--worker", action="store_true",
                        help=argparse.SUPPRESS)
    args = parser.parse_args()

    if args.worker:
        worker(args.question)
        return 0
    if args.summary:
        print(summarise(list(load_results(args.summary).values())))
        return 0
    if not args.sites or not args.out or args.concurrency < 1:
        parser.error("--sites and --out are needed, and --concurrency >= 1")

    urls = load_sites(args.sites, args.shard)
    todo = to_read(urls, load_results([args.out]),
                   set(filter(None, args.rerun.split(","))))
    problem = "" if args.allow_no_browser or not todo else browser_problem()
    if problem:
        print(f"error: {problem} (or pass --allow-no-browser)", file=sys.stderr)
        return 1
    home = Path(tempfile.mkdtemp(prefix="thrifty-page-eval-"))
    print(f"{len(todo)} of {len(urls)} URLs to read; state and worker logs in "
          f"{home}", flush=True)
    before = orphan_browsers()
    if todo:
        asyncio.run(run(args, todo, home))
    results = load_results([args.out])
    print(summarise([r for u, r in results.items() if u in set(urls)]))
    print("orphaned browser processes that appeared during the run: "
          f"{len(orphan_browsers() - before)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
