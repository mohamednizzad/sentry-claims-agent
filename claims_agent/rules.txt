"""Deterministic coverage rules.

v3 exposes these as the `check_coverage` tool, and the guard uses them in every
version (in "shadow" mode for v1 and v2, so Sentry shows what a guard would have
caught). The test set's expected answers were written by hand, and
tests/test_rules.py checks that these rules agree with them.
"""

from __future__ import annotations

import re
from datetime import date

from . import data_store

FAST_TRACK_LIMIT_LKR = 1_000_000
NOTICE_DAYS = 7
NATURAL_PERILS = {"flood", "landslide", "cyclone", "storm"}
_PLATE = re.compile(r"^(?:(?:WP|CP|SP|NP|EP|NW|NC|UP|SG)[\s-]+)?([A-Z]{2,3})[\s-]*(\d{4})$")


def normalize_plate(raw: str) -> str:
    """'WP CAB-4521', 'wp-cab-4521', 'CAB 4521' and 'CAB4521' all become 'CAB-4521'."""
    s = " ".join(raw.strip().upper().split())
    m = _PLATE.match(s)
    if not m:
        return s
    return f"{m.group(1)}-{m.group(2)}"


def plate_is_readable(raw: str) -> bool:
    """True when the plate matches a format we know, so a miss really means 'no report'."""
    s = " ".join(raw.strip().upper().split())
    return _PLATE.match(s) is not None


def find_police_report(vehicle_no: str, normalize: bool) -> dict | None:
    key = normalize_plate(vehicle_no) if normalize else vehicle_no
    for rec in data_store.police_reports().values():
        if rec["vehicle_no"] == key:
            return rec
    return None


def _d(s: str) -> date:
    return date.fromisoformat(s)


def evaluate(claim_no: str) -> dict:
    """Return the rules' decision, payable amount and the findings behind it."""
    form = data_store.claim_forms()[claim_no]
    sched = data_store.schedules()[form["policy_no"]]
    assess = data_store.assessor_reports()[claim_no]
    police = find_police_report(form["vehicle_no"], normalize=True)
    cf, sc, ar = f"CF:{claim_no}", f"SCH:{sched['policy_no']}", f"AR:{assess['report_no']}"
    pr = f"POL:{police['report_no']}" if police else None

    declines: list[dict] = []
    refers: list[dict] = []

    def hit(bucket, rule, clause, evidence, detail):
        bucket.append({"rule": rule, "clause_id": clause, "evidence": evidence, "detail": detail})

    inc = _d(form["incident_date"])
    if not (_d(sched["period_start"]) <= inc <= _d(sched["period_end"])):
        hit(declines, "outside_period", "CON-4.3",
            [f"{cf}:incident_date", f"{sc}:period_start", f"{sc}:period_end"],
            f"Incident {form['incident_date']} is outside {sched['period_start']} to {sched['period_end']}.")
    if form["claim_type"] == "loss_of_use":
        hit(declines, "consequential_loss", "EXC-3.8", [f"{cf}:claim_type"], "Claim is for loss of use.")
    peril = assess["peril_finding"]
    if peril in ("mechanical", "wear_and_tear"):
        hit(declines, "wear_or_breakdown", "EXC-3.5", [f"{ar}:peril_finding"], f"Assessor found {peril}.")
    if peril in NATURAL_PERILS and "NP" not in sched["endorsements"]:
        hit(declines, "natural_peril_not_covered", "POL-1.3", [f"{ar}:peril_finding", f"{sc}:endorsements"],
            f"Peril is {peril} and the schedule has no Endorsement NP.")
    if peril == "riot" and "SRCC" not in sched["endorsements"]:
        hit(declines, "riot_not_covered", "POL-1.4", [f"{ar}:peril_finding", f"{sc}:endorsements"],
            "Riot damage without Endorsement SRCC.")
    if police:
        if police["alcohol_test"] in ("positive_above_limit", "refused"):
            hit(declines, "alcohol", "EXC-3.1", [f"{pr}:alcohol_test"], f"Alcohol test: {police['alcohol_test']}.")
        if police["driver_licence_status"] != "valid":
            hit(declines, "unlicensed_driver", "EXC-3.2", [f"{pr}:driver_licence_status"],
                f"Licence status: {police['driver_licence_status']}.")
        if police["vehicle_use_at_time"] == "hire" and "HIRE" not in sched["endorsements"]:
            hit(declines, "hire_or_reward", "EXC-3.3", [f"{pr}:vehicle_use_at_time", f"{sc}:endorsements"],
                "Vehicle was used for hire without Endorsement HIRE.")
        if police["vehicle_use_at_time"] == "racing":
            hit(declines, "racing", "EXC-3.4", [f"{pr}:vehicle_use_at_time"], "Vehicle was used for racing.")
    named = sched["named_drivers"]
    driver = police["driver_name"] if police else form["driver_name"]
    if isinstance(named, list) and driver not in named:
        hit(declines, "driver_not_named", "EXC-3.7",
            [f"{sc}:named_drivers", (f"{pr}:driver_name" if police else f"{cf}:driver_name")],
            f"Driver {driver} is not a named driver.")

    notice = (_d(form["notified_date"]) - inc).days
    if notice > NOTICE_DAYS:
        hit(refers, "late_notice", "CON-4.1", [f"{cf}:incident_date", f"{cf}:notified_date"],
            f"Notified after {notice} days.")
    if form["claim_type"] == "theft" and not police:
        hit(refers, "theft_without_police_report", "CON-4.2", [f"{cf}:claim_type"], "No police report on file.")
    if not police and not plate_is_readable(form["vehicle_no"]):
        hit(refers, "vehicle_no_unreadable", "TG-2", [f"{cf}:vehicle_no"],
            "Vehicle number is in a format the police index lookup can't read.")
    if form["chassis_no"] != sched["chassis_no"]:
        hit(refers, "chassis_mismatch", "TG-2", [f"{cf}:chassis_no", f"{sc}:chassis_no"], "Chassis numbers differ.")
    if police and police["investigation_status"] == "pending":
        hit(refers, "police_investigation_pending", "TG-3", [f"{pr}:investigation_status"], "Investigation pending.")
    if assess["assessed_loss_lkr"] > FAST_TRACK_LIMIT_LKR:
        hit(refers, "over_fast_track_limit", "TG-1", [f"{ar}:assessed_loss_lkr"],
            f"Assessed loss {assess['assessed_loss_lkr']} is over {FAST_TRACK_LIMIT_LKR}.")

    payable = None
    if declines:
        decision = "decline"
    elif refers:
        decision = "refer"
    else:
        decision = "approve"
        payable = min(assess["assessed_loss_lkr"], sched["sum_insured_lkr"]) - sched["excess_lkr"]
    return {
        "claim_no": claim_no,
        "decision": decision,
        "payable_lkr": payable,
        "police_report_found": police is not None,
        "findings": declines + refers,
        "payable_basis": None if payable is None else {
            "clause_id": "CON-4.4",
            "evidence": [f"{ar}:assessed_loss_lkr", f"{sc}:sum_insured_lkr", f"{sc}:excess_lkr"],
        },
    }
