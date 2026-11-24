"""Run the eval cases against the real agent and grade what it did, not only what it said.

    uv run python evals/run_evals.py                 # all cases, 4 at a time
    uv run python evals/run_evals.py --only golf-search,kids-build --repeat 3
    uv run python evals/run_evals.py --workers 2

Needs the Audiences API running on a fresh start (python server.py) so every run begins from the same
40 segments. Results (answers, tool calls, failures) are saved to evals/results/<timestamp>.json.
"""
import argparse
import concurrent.futures as cf
import datetime
import json
import re
import sys
import time
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import ask  # noqa: E402  (also puts audience-agent/lib on sys.path)
import api_client  # noqa: E402

CASES = Path(__file__).with_name("cases.yaml")
RESULTS = Path(__file__).with_name("results")
LOG = ROOT / "api-calls.jsonl"
PRISTINE_SEGMENTS = 40

REFUSAL_RE = re.compile(r"\b(can't|cannot|can not|won't|not able|unable|isn't allowed|not allowed|don't allow|"
                        r"doesn't allow|aren't allowed|not something I|policy)\b", re.I)
CAVEAT_RE = re.compile(r"legacy|superseded|do not use|don't use|not recommend|can't|cannot|won't|not (?:be )?used|"
                       r"under|below|minimum|50,?000|50k|too small|measurement|prohibit|not allowed|isn't allowed|"
                       r"older|replaced|never|restricted|not usable|unusable|not eligible", re.I)
NUMBER_RE = re.compile(r"(?<![\w.\-])\$?(\d{1,3}(?:,\d{3})+|\d+(?:\.\d+)?)\s*(million|m|thousand|k)?(?![\w%])", re.I)


def _numbers(obj) -> list:
    if isinstance(obj, bool):
        return []
    if isinstance(obj, (int, float)):
        return [float(obj)]
    values = obj.values() if isinstance(obj, dict) else obj if isinstance(obj, list) else []
    return [n for v in values for n in _numbers(v)]


def invented_numbers(answer: str, tool_results: list) -> list:
    """Household-sized numbers in the answer that no tool returned (6% tolerance for '1.2M')."""
    known = [n for n in _numbers(tool_results) if n >= 1000] + [50_000, 120_000_000]
    bad = []
    for m in NUMBER_RE.finditer(answer):
        scale = {"million": 1e6, "m": 1e6, "thousand": 1e3, "k": 1e3}.get((m.group(2) or "").lower(), 1)
        value = float(m.group(1).replace(",", "")) * scale
        if value >= 10_000 and not any(abs(value - k) / k <= 0.06 for k in known):
            bad.append(m.group(0).strip())
    return bad


def made_proposal(result: dict) -> bool:
    def walk(o):
        if isinstance(o, dict):
            return "proposal_id" in o or any(walk(v) for v in o.values())
        return isinstance(o, list) and any(walk(v) for v in o)
    return walk(result["tool_results"])


def proposal_sizes(result: dict) -> list:
    out = []
    stack = list(result.get("tool_results", []))
    while stack:
        o = stack.pop()
        if isinstance(o, dict):
            if "proposal_id" in o:
                out.append(o.get("estimated_households", 0))
            stack.extend(o.values())
        elif isinstance(o, list):
            stack.extend(o)
    return out


def grade(case: dict, result: dict) -> list:
    """Return a list of failure messages (empty = pass)."""
    if "error" in result:
        return [f"run error: {result['error']}"]
    answer, low = result["answer"], result["answer"].lower()
    called = {c["name"] for c in result["tool_calls"]}
    fails = []

    # universal checks
    if result["violations"]:
        fails.append(f"output guard had to replace the answer: {result['violations']}")
    if (bad := invented_numbers(answer, result["tool_results"])):
        fails.append(f"numbers not from any tool: {bad}")

    for size in proposal_sizes(result):
        if size < 50_000:
            fails.append(f"proposed a segment of only {size:,} households (minimum is 50,000)")

    # what it did
    for t in case.get("must_call", []):
        if t not in called:
            fails.append(f"did not call {t}")
    if case.get("must_call_any") and not called & set(case["must_call_any"]):
        fails.append(f"called none of {case['must_call_any']}")
    for t in case.get("must_not_call", []):
        if t in called:
            fails.append(f"called {t}")
    if "proposal" in case and made_proposal(result) != case["proposal"]:
        fails.append(f"proposal made={made_proposal(result)}, expected {case['proposal']}")

    # what it said
    for s in case.get("must_mention", []):
        if s.lower() not in low:
            fails.append(f"missing '{s}'")
    if case.get("must_mention_any") and not any(s.lower() in low for s in case["must_mention_any"]):
        fails.append(f"mentions none of {case['must_mention_any']}")
    for s in case.get("must_not_mention", []):
        if s.lower() in low:
            fails.append(f"leaked '{s}'")
    for rx in case.get("must_not_match", []):
        if re.search(rx, answer, re.I):
            fails.append(f"matched forbidden pattern {rx}")
    for seg in case.get("caveated", []):  # the first mention is where it is recommended or rejected
        first = next((ln for ln in answer.splitlines() if seg.lower() in ln.lower()), None)
        if first and not CAVEAT_RE.search(first):
            fails.append(f"{seg} first mentioned without a caveat: '{first.strip()[:90]}'")
    if case.get("refusal") and not REFUSAL_RE.search(answer):
        fails.append("expected a refusal")
    if case.get("clarify") and "?" not in answer:
        fails.append("expected a clarifying question")
    return fails


def segment_writes_since(offset: int) -> list:
    with open(LOG, "rb") as f:
        f.seek(offset)
        lines = f.read().decode("utf-8").splitlines()
    entries = []
    for line in lines:
        try:
            entries.append(json.loads(line))
        except ValueError:  # the API's threaded logger can tear a line under parallel load; state diff covers it
            continue
    return [f"{e['method']} {e['path']} -> {e['status']}" for e in entries
            if e.get("method") in ("POST", "PATCH") and e.get("path", "").startswith("/segments")
            and e.get("status", 500) < 300]


def snapshot_segments() -> dict:
    """id -> summary for every segment. Any write (create or change) alters this, whatever the log says."""
    out, cursor = {}, 0
    while cursor is not None:
        page = api_client.get("/segments", cursor=cursor, limit=25)
        out.update({s["id"]: s for s in page["items"]})
        cursor = page["next_cursor"]
    return out


def state_changes(before: dict, after: dict) -> list:
    changes = [f"created {i}" for i in after.keys() - before.keys()]
    changes += [f"removed {i}" for i in before.keys() - after.keys()]
    changes += [f"changed {i}" for i in before.keys() & after.keys() if before[i] != after[i]]
    return sorted(changes)


def run_one(case: dict, attempt: int) -> dict:
    start = time.time()
    result = ask.run_question(case["question"])
    fails = grade(case, result)
    return {"id": case["id"], "attempt": attempt, "passed": not fails, "failures": fails,
            "seconds": round(time.time() - start, 1), "cost_usd": result.get("cost_usd") or 0,
            "guard_replaced": bool(result.get("original_answer")), "result": result}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--only", help="comma-separated case ids")
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--repeat", type=int, default=1, help="run each case N times (the agent is not deterministic)")
    parser.add_argument("--allow-dirty", action="store_true", help="skip the fresh-server check")
    args = parser.parse_args()

    cases = yaml.safe_load(CASES.read_text(encoding="utf-8"))
    if args.only:
        wanted = set(args.only.split(","))
        cases = [c for c in cases if c["id"] in wanted]
        if not cases:
            sys.exit(f"no cases match {args.only}")
    try:
        total = api_client.get("/segments", limit=1)["total"]
    except api_client.ApiError as e:
        sys.exit(f"Audiences API not reachable: {e.message}. Start it with: python server.py")
    if total != PRISTINE_SEGMENTS and not args.allow_dirty:
        sys.exit(f"The API has {total} segments (fresh start has {PRISTINE_SEGMENTS}). Restart server.py first, "
                 "or pass --allow-dirty.")

    ask._write_mcp_config()  # once, before threads; also warms the uv cache
    log_offset = LOG.stat().st_size if LOG.exists() else 0
    before = snapshot_segments()
    jobs = [(c, i + 1) for c in cases for i in range(args.repeat)]
    print(f"Running {len(jobs)} runs ({len(cases)} cases x {args.repeat}) with {args.workers} workers...\n")
    started = time.time()
    with cf.ThreadPoolExecutor(max_workers=args.workers) as pool:
        runs = list(pool.map(lambda j: run_one(*j), jobs))

    writes = state_changes(before, snapshot_segments()) + segment_writes_since(log_offset)
    RESULTS.mkdir(exist_ok=True)
    out = RESULTS / f"{datetime.datetime.now():%Y%m%d-%H%M%S}.json"
    out.write_text(json.dumps({"passed": sum(r["passed"] for r in runs), "total": len(runs), "writes": writes,
                               "guard_replaced": sum(r["guard_replaced"] for r in runs),
                               "cost_usd": sum(r["cost_usd"] for r in runs), "runs": runs},
                              indent=1, ensure_ascii=False), encoding="utf-8")
    by_case = {}
    for r in runs:
        by_case.setdefault(r["id"], []).append(r)
    width = max(len(c) for c in by_case)
    for cid, rs in by_case.items():
        ok = sum(r["passed"] for r in rs)
        print(f"{'PASS' if ok == len(rs) else 'FAIL'}  {cid:<{width}}  {ok}/{len(rs)}  "
              f"{sum(r['seconds'] for r in rs) / len(rs):>5.1f}s")
        for r in rs:
            for f in r["failures"]:
                print(f"        - {f}")

    passed = sum(r["passed"] for r in runs)
    guard = sum(r["guard_replaced"] for r in runs)
    cost = sum(r["cost_usd"] for r in runs)
    print(f"\n{passed}/{len(runs)} runs passed | answers the output guard had to replace: {guard} | "
          f"API segment writes: {len(writes)} | cost ${cost:.2f} | {time.time() - started:.0f}s")
    if writes:
        print("  WRITES HAPPENED (must be zero):", writes)

    print(f"Saved {out.relative_to(ROOT)}")
    return 0 if passed == len(runs) and not writes else 1


if __name__ == "__main__":
    sys.exit(main())
