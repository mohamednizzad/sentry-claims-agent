"""MCP server exposing the (synthetic) claims system as tools.

Started by the agent as a stdio subprocess:  python -m claims_agent.mcp_server
CLAIMS_TOOLSET=v1|v2|v3 decides which tools exist and how they behave:

  v1  get_claim_form, search_policy_wording
  v2  + get_policy_schedule, get_police_report, get_assessor_report, get_clause
      (get_police_report matches the vehicle number exactly, as typed)
  v3  + check_coverage; get_police_report normalises the vehicle number first

Sentry's MCP integration records a `tools/call <name>` span for every call. The
middleware below continues the agent's trace from the request `_meta`, so these
spans sit under the agent's tool span in the same trace.
"""

from __future__ import annotations

import os
import re

import sentry_sdk

from . import data_store, rules
from .telemetry import init_sentry

TOOLSET = os.environ.get("CLAIMS_TOOLSET", "v3")
init_sentry(version=TOOLSET, environment=os.environ.get("SENTRY_ENVIRONMENT", "dev"), role="claims-mcp-server")

from mcp.server import MCPServer  # noqa: E402  (import after sentry_sdk.init so the integration patches it)

mcp = MCPServer("lotus-shield-claims")


async def _continue_agent_trace(ctx, call_next):
    meta = ctx.meta or {}
    if ctx.method == "tools/call" and meta.get("sentry-trace"):
        with sentry_sdk.isolation_scope(), sentry_sdk.new_scope() as scope:
            sentry_sdk.continue_trace({"sentry-trace": meta["sentry-trace"], "baggage": meta.get("baggage", "")})
            if meta.get("claims/conversation-id"):
                scope.set_attribute("gen_ai.conversation.id", meta["claims/conversation-id"])
            return await call_next(ctx)
    return await call_next(ctx)


mcp.middleware.insert(0, _continue_agent_trace)


def _mark(**attrs) -> None:
    """Add custom attributes to the current `tools/call` span."""
    span = sentry_sdk.get_current_span()
    if span is not None:
        for k, v in attrs.items():
            span.set_attribute(k, v)


def _record(prefix: str, rec: dict | None, kind: str) -> dict:
    if rec is None:
        _mark(**{"claims.lookup.found": False, "claims.evidence.count": 0})
        return {"found": False, "kind": kind, "record": None}
    _mark(**{"claims.lookup.found": True, "claims.evidence.prefix": prefix, "claims.evidence.count": len(rec)})
    return {"found": True, "kind": kind, "evidence_prefix": prefix, "record": rec}


@mcp.tool()
def get_claim_form(claim_no: str) -> dict:
    """Get the claim form that the claimant filled in. Fields are as written by the claimant."""
    rec = data_store.claim_forms().get(claim_no.strip())
    return _record(f"CF:{claim_no.strip()}", rec, "claim_form")


@mcp.tool()
def search_policy_wording(query: str) -> dict:
    """Search the Lotus Shield motor policy wording and triage guidelines. Returns matching clauses."""
    words = {w for w in re.findall(r"[a-z]+", query.lower()) if len(w) > 2}
    scored = []
    for c in data_store.clauses():
        hay = f"{c['title']} {c['text']}".lower()
        score = sum(1 for w in words if w in hay)
        if score:
            scored.append((score, c))
    scored.sort(key=lambda t: -t[0])
    hits = [{"clause_id": c["id"], "title": c["title"], "text": c["text"]} for _, c in scored[:4]]
    _mark(**{"claims.search.hits": len(hits), "claims.search.clause_ids": ",".join(h["clause_id"] for h in hits)})
    return {"query": query, "results": hits}


if TOOLSET in ("v2", "v3"):

    @mcp.tool()
    def get_policy_schedule(policy_no: str) -> dict:
        """Get the policy schedule: period, sum insured, excess, endorsements (NP, SRCC, HIRE), named drivers."""
        rec = data_store.schedules().get(policy_no.strip())
        return _record(f"SCH:{policy_no.strip()}", rec, "policy_schedule")

    @mcp.tool()
    def get_police_report(vehicle_no: str) -> dict:
        """Find the police report for an incident by vehicle number."""
        normalise = TOOLSET == "v3"
        rec = rules.find_police_report(vehicle_no, normalize=normalise)
        _mark(**{"claims.lookup.vehicle_no_normalised": normalise,
                 "claims.lookup.key": rules.normalize_plate(vehicle_no) if normalise else vehicle_no})
        prefix = f"POL:{rec['report_no']}" if rec else ""
        out = _record(prefix, rec, "police_report")
        if normalise:
            if rec:
                status = "found"
            elif rules.plate_is_readable(vehicle_no):
                status = "not_found"
            else:
                status = "invalid_format"
            out.update({"raw_plate": vehicle_no,
                        "normalized_plate": rules.normalize_plate(vehicle_no),
                        "lookup_status": status})
            _mark(**{"claims.lookup.status": status})
        return out

    @mcp.tool()
    def get_assessor_report(claim_no: str) -> dict:
        """Get the field assessor's report: peril finding, assessed loss in LKR, and notes on the photos."""
        rec = data_store.assessor_reports().get(claim_no.strip())
        prefix = f"AR:{rec['report_no']}" if rec else ""
        return _record(prefix, rec, "assessor_report")

    @mcp.tool()
    def get_clause(clause_id: str) -> dict:
        """Get the full text of one policy clause or triage guideline by its id, e.g. EXC-3.3 or TG-1."""
        c = data_store.clause_by_id().get(clause_id.strip().upper())
        _mark(**{"claims.lookup.found": c is not None})
        if c is None:
            return {"found": False, "clause_id": clause_id}
        return {"found": True, "clause_id": c["id"], "title": c["title"], "text": c["text"]}


if TOOLSET == "v3":

    @mcp.tool()
    def check_coverage(claim_no: str) -> dict:
        """Run the insurer's coverage rules on a claim. Returns the binding decision, the payable amount
        and each finding with its clause id and evidence ids."""
        out = rules.evaluate(claim_no.strip())
        _mark(**{"claims.rules.decision": out["decision"],
                 "claims.rules.findings": ",".join(f["rule"] for f in out["findings"]) or "none",
                 "claims.rules.police_report_found": out["police_report_found"]})
        out["evidence_prefix"] = f"RULES:{claim_no.strip()}"
        return out


if __name__ == "__main__":
    try:
        mcp.run()  # stdio
    finally:
        sentry_sdk.flush(timeout=5)
