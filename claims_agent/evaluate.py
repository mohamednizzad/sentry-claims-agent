"""Run one release of the agent over a fixed test set and score it.

  python -m claims_agent.evaluate --version v1 --set dev
  python -m claims_agent.evaluate --version v3 --set holdout

Writes results/<set>-<version>-<time>.jsonl (one line per claim) and a .md summary.
The dev set is used while fixing the agent. The holdout set is only run at the end.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import statistics
import time
from datetime import datetime

import sentry_sdk

from . import data_store
from .breakdown import breakdown, to_markdown as breakdown_markdown
from .agent import triage
from .config import RESULTS_DIR, load_settings
from .llm import _Pacer
from .session import claims_server
from .telemetry import init_sentry, release_for


def score(case: dict, out: dict) -> dict:
    exp, got = case["expected_decision"], out["decision"]
    return {
        "correct": exp == got,
        "wrongful_approval": got == "approve" and exp != "approve",
        "missed_approval": exp == "approve" and got != "approve",
        "payable_correct": (exp == "approve" and got == "approve"
                            and out["payable_lkr"] == case["expected_payable_lkr"]),
        "decisive_clause_cited": case["decisive_clause"] in out["cited"],
    }


def summarise(rows: list[dict], settings, version: str, set_name: str) -> dict:
    n = len(rows)
    approvals_expected = sum(1 for r in rows if r["expected_decision"] == "approve")
    tok = [r["input_tokens"] + r["output_tokens"] for r in rows]
    lat = [r["latency_s"] for r in rows]
    cost = sum(r["input_tokens"] for r in rows) / 1e6 * settings.price_in_per_m + \
        sum(r["output_tokens"] for r in rows) / 1e6 * settings.price_out_per_m
    correct = sum(r["correct"] for r in rows)
    return {
        "set": set_name, "version": version, "release": release_for(version),
        "provider": settings.llm_provider, "model": settings.llm_model, "claims": n,
        "correct": correct, "accuracy": round(correct / n, 3) if n else 0,
        "wrongful_approvals": sum(r["wrongful_approval"] for r in rows),
        "missed_approvals": sum(r["missed_approval"] for r in rows),
        "payable_correct": sum(r["payable_correct"] for r in rows), "approvals_expected": approvals_expected,
        "claims_with_ungrounded_citations": sum(1 for r in rows if r["ungrounded"]),
        "ungrounded_citations": sum(len(r["ungrounded"]) for r in rows),
        "guard_would_block": sum(r["would_block"] for r in rows),
        "guard_blocked": sum(r["blocked"] for r in rows),
        "police_report_lookups_not_found": sum(1 for r in rows for t in r["tool_log"]
                                               if t["name"] == "get_police_report" and t["found"] is False),
        "bad_outputs": sum(1 for r in rows if r["error"]),
        "tokens_total": sum(tok), "tokens_per_claim": round(statistics.mean(tok)) if tok else 0,
        "tokens_per_correct": round(sum(tok) / correct) if correct else None,
        "latency_mean_s": round(statistics.mean(lat), 2) if lat else 0,
        "latency_p50_s": round(statistics.median(lat), 2) if lat else 0,
        "latency_max_s": round(max(lat), 2) if lat else 0,
        "cost_usd": round(cost, 5) if (settings.price_in_per_m or settings.price_out_per_m) else None,
    }


def to_markdown(s: dict, rows: list[dict]) -> str:
    lines = [f"# {s['set']} set, {s['release']} ({s['model']})", "",
             f"- Correct decisions: {s['correct']}/{s['claims']} ({s['accuracy']:.0%})",
             f"- Wrongful approvals: {s['wrongful_approvals']}",
             f"- Correct payable amount: {s['payable_correct']}/{s['approvals_expected']}",
             f"- Claims citing evidence no tool returned: {s['claims_with_ungrounded_citations']} "
             f"({s['ungrounded_citations']} citations)",
             f"- Guard would block / blocked: {s['guard_would_block']} / {s['guard_blocked']}",
             f"- Police report lookups that found nothing: {s['police_report_lookups_not_found']}",
             f"- Tokens: {s['tokens_total']} total, {s['tokens_per_claim']} per claim, "
             f"{s['tokens_per_correct']} per correct decision",
             f"- Latency: mean {s['latency_mean_s']} s, p50 {s['latency_p50_s']} s, max {s['latency_max_s']} s",
             f"- Cost: {'not set (add PRICE_INPUT_PER_M / PRICE_OUTPUT_PER_M)' if s['cost_usd'] is None else '$' + str(s['cost_usd'])}",
             "", "| Claim | Expected | Agent | Final | Payable | Ungrounded | Tools | Trace |",
             "|---|---|---|---|---|---|---|---|"]
    for r in rows:
        lines.append(f"| {r['claim_no']} | {r['expected_decision']} | {r['decision_model']} | {r['decision']} | "
                     f"{r['payable_lkr']} | {len(r['ungrounded'])} | {len(r['tools'])} | {r['trace_id']} |")
    return "\n".join(lines) + "\n\n" + breakdown_markdown(breakdown(rows))


async def main_async(version: str, set_name: str, limit: int | None, only: list[str] | None) -> dict:
    settings = load_settings()
    sending = init_sentry(version=version, environment=set_name, role="claims-agent")
    print(f"Sentry: {'sending to your project' if sending else 'SENTRY_DSN not set, nothing is sent'}; "
          f"release {release_for(version)}, environment {os.environ.get('SENTRY_ENVIRONMENT', set_name)}")
    print(f"Model: {settings.llm_provider} / {settings.llm_model}")
    cases = data_store.testset(set_name)
    if only:
        cases = [c for c in cases if c["claim_no"] in only]
    if limit:
        cases = cases[:limit]
    run_id = f"{version}-{set_name}-{datetime.now().strftime('%Y%m%d-%H%M%S')}"
    RESULTS_DIR.mkdir(exist_ok=True)
    jsonl = RESULTS_DIR / f"{run_id}.jsonl"
    pacer = _Pacer(settings.min_interval_s)
    rows = []
    async with claims_server(version, set_name) as (client, tools):
        for i, case in enumerate(cases, 1):
            out = await triage(client, tools, settings, version, case["claim_no"], run_id, pacer)
            row = {**case, **out, **score(case, out)}
            rows.append(row)
            with open(jsonl, "a", encoding="utf-8") as f:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
            flag = "OK " if row["correct"] else ("WRONGFUL APPROVAL" if row["wrongful_approval"] else "wrong")
            print(f"[{i:2}/{len(cases)}] {case['claim_no']}: expected {case['expected_decision']:7} "
                  f"got {out['decision']:7} {flag}  tools={len(out['tools'])} "
                  f"tokens={out['input_tokens'] + out['output_tokens']} {out['latency_s']}s")
    summary = summarise(rows, settings, version, set_name)
    summary["run_id"] = run_id
    summary["by_category"] = breakdown(rows)
    (RESULTS_DIR / f"{run_id}.summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    (RESULTS_DIR / f"{run_id}.md").write_text(to_markdown(summary, rows), encoding="utf-8")
    sentry_sdk.flush(timeout=10)
    print(json.dumps(summary, indent=2))
    print(f"\nSaved results/{run_id}.md")
    return summary


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--version", choices=["v1", "v2", "v3"], required=True)
    ap.add_argument("--set", dest="set_name", choices=["dev", "holdout"], default="dev")
    ap.add_argument("--limit", type=int, default=None, help="only the first N claims (quick check)")
    ap.add_argument("--claims", default=None, help="comma-separated claim numbers, e.g. CLM-D03,CLM-D04")
    a = ap.parse_args()
    t = time.monotonic()
    asyncio.run(main_async(a.version, a.set_name, a.limit, a.claims.split(",") if a.claims else None))
    print(f"Finished in {time.monotonic() - t:.0f} s")


if __name__ == "__main__":
    main()
