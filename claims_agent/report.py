"""Combine the latest run of each release into one comparison table for the write-up.

  python -m claims_agent.report
Writes results/comparison.md.
"""

from __future__ import annotations

import json

from .config import RESULTS_DIR

ROWS = [("Correct decisions", lambda s: f"{s['correct']}/{s['claims']}"),
        ("Wrongful approvals", lambda s: s["wrongful_approvals"]),
        ("Correct payable amount", lambda s: f"{s['payable_correct']}/{s['approvals_expected']}"),
        ("Claims citing evidence no tool returned", lambda s: s["claims_with_ungrounded_citations"]),
        ("Police lookups that found nothing", lambda s: s["police_report_lookups_not_found"]),
        ("Guard blocked", lambda s: s["guard_blocked"]),
        ("Tokens per claim", lambda s: s["tokens_per_claim"]),
        ("Tokens per correct decision", lambda s: s["tokens_per_correct"]),
        ("Mean latency (s)", lambda s: s["latency_mean_s"]),
        ("Cost (USD)", lambda s: "n/a" if s["cost_usd"] is None else s["cost_usd"])]


def latest() -> dict:
    found: dict = {}
    for p in sorted(RESULTS_DIR.glob("*.summary.json")):
        s = json.loads(p.read_text(encoding="utf-8"))
        found[(s["set"], s["version"])] = s  # sorted by name, so the newest run wins
    return found


def main() -> None:
    runs = latest()
    out = []
    for set_name in ("dev", "holdout"):
        cols = [runs[(set_name, v)] for v in ("v1", "v2", "v3") if (set_name, v) in runs]
        if not cols:
            continue
        out.append(f"## {set_name} set ({cols[0]['claims']} claims, {cols[0]['model']})\n")
        out.append("| | " + " | ".join(c["release"] for c in cols) + " |")
        out.append("|---|" + "---|" * len(cols))
        for label, fn in ROWS:
            out.append(f"| {label} | " + " | ".join(str(fn(c)) for c in cols) + " |")
        out.append("")
    text = "\n".join(out) or "No runs yet. Run python -m claims_agent.evaluate first.\n"
    (RESULTS_DIR / "comparison.md").write_text(text, encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
