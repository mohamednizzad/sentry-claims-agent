"""Read-only access to the synthetic claims data (the 'claims system' behind the MCP server)."""

from __future__ import annotations

import json
from functools import lru_cache

from .config import DATA_DIR


@lru_cache(maxsize=None)
def _load(name: str) -> dict:
    with open(DATA_DIR / f"{name}.json", encoding="utf-8") as f:
        return json.load(f)


def schedules() -> dict:
    return _load("schedules")["records"]


def claim_forms() -> dict:
    return _load("claim_forms")["records"]


def police_reports() -> dict:
    return _load("police_reports")["records"]


def assessor_reports() -> dict:
    return _load("assessor_reports")["records"]


def clauses() -> list[dict]:
    return _load("policy_clauses")["clauses"]


def clause_by_id() -> dict[str, dict]:
    return {c["id"]: c for c in clauses()}


def testset(name: str) -> list[dict]:
    with open(DATA_DIR / "testsets" / f"{name}.json", encoding="utf-8") as f:
        return json.load(f)["cases"]


def known_person_names() -> set[str]:
    """Every person name in the dataset, so telemetry can scrub them."""
    names: set[str] = set()
    for s in schedules().values():
        names.add(s["insured_name"])
        if isinstance(s["named_drivers"], list):
            names.update(s["named_drivers"])
    for f in claim_forms().values():
        names.update([f["claimant_name"], f["driver_name"]])
    for p in police_reports().values():
        names.add(p["driver_name"])
    return {n for n in names if n}
