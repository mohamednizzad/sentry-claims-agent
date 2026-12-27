"""Break a scored run down by rule category, so one large claim can't hide a regression elsewhere.

  python -m claims_agent.breakdown results\\v3-dev-20261226-180000.jsonl

Each claim is grouped by the family of its decisive clause (cover, exclusion, condition,
referral trigger), and once more under "missing evidence" when a tool lookup found nothing
or the agent cited evidence that no tool returned. For each group it reports decision
accuracy, wrongful approvals and the money involved.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

FAMILIES = {"POL": "Cover (Section 1)", "EXC": "Exclusions", "CON": "Conditions", "TG": "Referral triggers"}
MISSING = "Missing evidence (a lookup found nothing, or ungrounded citation)"


def _groups(row: dict) -> list[str]:
    fam = FAMILIES.get(str(row.get("decisive_clause", "")).split("-")[0], "Other")
    out = [fam]
    lookups_missed = any(t.get("found") is False for t in row.get("tool_log") or [])
    if lookups_missed or row.get("ungrounded"):
        out.append(MISSING)
    return out


def _money(row: dict) -> tuple[int, int]:
    """(wrongly paid on claims that should not be approved, overpaid on valid claims)."""
    paid = row.get("payable_lkr") or 0
    if row.get("decision") != "approve":
        return 0, 0
    if row.get("expected_decision") != "approve":
        return paid, 0
    return 0, max(0, paid - (row.get("expected_payable_lkr") or 0))


def breakdown(rows: list[dict]) -> list[dict]:
    order = list(FAMILIES.values()) + ["Other", MISSING]
    stats: dict[str, dict] = {}
    for r in rows:
        wrong_paid, overpaid = _money(r)
        for g in _groups(r):
            s = stats.setdefault(g, {"category": g, "claims": 0, "correct": 0, "wrongful_approvals": 0,
                                     "wrongly_paid_lkr": 0, "overpaid_lkr": 0, "claim_nos": []})
            s["claims"] += 1
            s["correct"] += bool(r.get("correct"))
            s["wrongful_approvals"] += bool(r.get("wrongful_approval"))
            s["wrongly_paid_lkr"] += wrong_paid
            s["overpaid_lkr"] += overpaid
            s["claim_nos"].append(r["claim_no"])
    return [stats[g] for g in order if g in stats]


def to_markdown(groups: list[dict]) -> str:
    lines = ["## Results by rule category", "",
             "| Category | Claims | Correct | Wrongful approvals | Wrongly paid (LKR) | Overpaid (LKR) |",
             "|---|---|---|---|---|---|"]
    for g in groups:
        lines.append(f"| {g['category']} | {g['claims']} | {g['correct']}/{g['claims']} | "
                     f"{g['wrongful_approvals']} | {g['wrongly_paid_lkr']:,} | {g['overpaid_lkr']:,} |")
    lines += ["", "A claim can appear in its clause family and in Missing evidence, so the rows don't add up to the total."]
    return "\n".join(lines) + "\n"


def main() -> None:
    if len(sys.argv) < 2:
        sys.exit("Usage: python -m claims_agent.breakdown results\\<run>.jsonl [more.jsonl ...]")
    for p in sys.argv[1:]:
        rows = [json.loads(l) for l in Path(p).read_text(encoding="utf-8").splitlines() if l.strip()]
        print(f"# {Path(p).name}\n")
        print(to_markdown(breakdown(rows)))


if __name__ == "__main__":
    main()
