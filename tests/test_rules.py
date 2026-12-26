"""The deterministic rules must agree with the hand-written expected answers."""

import pytest

from claims_agent import data_store, rules


@pytest.mark.parametrize("case", data_store.testset("dev") + data_store.testset("holdout"),
                         ids=lambda c: c["claim_no"])
def test_rules_match_expected(case):
    out = rules.evaluate(case["claim_no"])
    assert out["decision"] == case["expected_decision"]
    assert out["payable_lkr"] == case["expected_payable_lkr"]
    clauses = {f["clause_id"] for f in out["findings"]}
    if case["expected_decision"] != "approve":
        assert case["decisive_clause"] in clauses


@pytest.mark.parametrize("raw", ["WP CAB-4521", "wp-cab-4521", "CAB 4521", "CAB4521", "cab-4521"])
def test_normalize_plate(raw):
    assert rules.normalize_plate(raw) == "CAB-4521"


def test_exact_lookup_misses_province_prefix():
    # The v2 bug: the police index files reports under the canonical number.
    assert rules.find_police_report("WP CAH-7782", normalize=False) is None
    assert rules.find_police_report("WP CAH-7782", normalize=True) is not None
