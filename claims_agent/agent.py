"""The claims triage agent: model + MCP tools + evidence tracking + coverage guard, all traced.

Span tree for one claim (one trace, two processes):

  invoke_agent claims-triage                  gen_ai.invoke_agent   (agent process)
  ├─ chat gemini-...                          gen_ai.chat           (Sentry Google GenAI integration)
  ├─ execute_tool get_claim_form              gen_ai.execute_tool
  │   └─ tools/call get_claim_form            mcp.server            (MCP server process, Sentry MCP integration)
  ├─ ...
  └─ guard coverage                           guard.coverage        (shadow in v1/v2, enforced in v3)
"""

from __future__ import annotations

import json
import re
import time
from typing import Any

import sentry_sdk

from . import AGENT_NAME, rules
from .config import Settings
from .llm import Turn, _Pacer, make_chat, provider_name
from .prompts import SYSTEM, user_message
from .telemetry import trace_meta


class UncoveredApprovalError(Exception):
    """The agent approved a claim that the policy does not cover."""


class UngroundedCitationError(Exception):
    """The agent cited evidence that no tool returned in this conversation."""


class AgentOutputError(Exception):
    """The agent's final answer was not the JSON it was asked for."""


DECISIONS = {"approve", "refer", "decline"}


def _parse_tool_result(res: Any) -> dict:
    if getattr(res, "structured_content", None):
        sc = res.structured_content
        return sc.get("result", sc) if isinstance(sc, dict) else {"result": sc}
    texts = [c.text for c in (res.content or []) if getattr(c, "text", None)]
    raw = "\n".join(texts)
    try:
        val = json.loads(raw)
        return val if isinstance(val, dict) else {"result": val}
    except json.JSONDecodeError:
        return {"text": raw}


def _evidence_from(result: dict) -> set[str]:
    """Every evidence id that this tool result makes citable."""
    ids: set[str] = set()
    prefix = result.get("evidence_prefix")
    rec = result.get("record")
    if prefix and isinstance(rec, dict):
        ids.add(prefix)
        ids.update(f"{prefix}:{k}" for k in rec)
    for hit in result.get("results", []) or []:
        if isinstance(hit, dict) and hit.get("clause_id"):
            ids.add(hit["clause_id"])
    if result.get("found") and result.get("clause_id") and "text" in result:
        ids.add(result["clause_id"])
    if prefix and prefix.startswith("RULES:"):  # check_coverage
        ids.update({prefix, f"{prefix}:decision", f"{prefix}:payable_lkr"})
        for f in result.get("findings", []):
            ids.add(f["clause_id"])
            ids.update(f["evidence"])
        basis = result.get("payable_basis") or {}
        if basis:
            ids.add(basis["clause_id"])
            ids.update(basis["evidence"])
    return ids


def _parse_final(text: str) -> dict:
    text = re.sub(r"<think>.*?</think>", "", text or "", flags=re.S)  # some local models think out loud
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        raise AgentOutputError("No JSON object in the final answer")
    try:
        out = json.loads(m.group(0))
    except json.JSONDecodeError as e:
        raise AgentOutputError(f"Final answer is not valid JSON: {e}") from e
    decision = str(out.get("decision", "")).lower().strip()
    if decision not in DECISIONS:
        raise AgentOutputError(f"Unknown decision {decision!r}")
    payable = out.get("payable_lkr")
    try:
        payable = None if payable in (None, "", "null") else int(float(str(payable).replace(",", "")))
    except ValueError:
        payable = None
    reasons = out.get("reasons") or []
    if not isinstance(reasons, list):
        reasons = []
    return {"decision": decision, "payable_lkr": payable, "reasons": reasons}


def _capture(err: Exception, level: str, tags: dict) -> None:
    with sentry_sdk.new_scope() as scope:
        for k, v in tags.items():
            scope.set_tag(k, v)
        scope.set_level(level)
        sentry_sdk.capture_exception(err)


async def triage(client, tools: list[dict], settings: Settings, version: str, claim_no: str,
                 run_id: str, pacer: _Pacer) -> dict:
    """Triage one claim. Each claim is its own trace and its own conversation."""
    sentry_sdk.new_trace()
    conversation_id = f"{run_id}-{claim_no}"
    t0 = time.monotonic()
    tokens_in = tokens_out = steps = 0
    seen: set[str] = set()
    tool_log: list[dict] = []
    error = None
    parsed = {"decision": "refer", "payable_lkr": None, "reasons": []}

    with sentry_sdk.new_scope() as scope:
        scope.set_attribute("gen_ai.conversation.id", conversation_id)
        sentry_sdk.set_user({"id": "triage-desk-demo"})
        with sentry_sdk.start_span(name=f"invoke_agent {AGENT_NAME}", attributes={
            "sentry.op": "gen_ai.invoke_agent",
            "gen_ai.operation.name": "invoke_agent",
            "gen_ai.agent.name": AGENT_NAME,
            "gen_ai.request.model": settings.llm_model,
            "gen_ai.provider.name": provider_name(settings),
            "claims.claim_no": claim_no,
            "claims.agent_version": version,
            "claims.tools_available": ",".join(t["name"] for t in tools),
        }) as agent_span:
            chat = make_chat(settings, SYSTEM[version], tools, pacer)
            chat.send_user(user_message(claim_no))
            final_text = ""
            try:
                for _ in range(settings.max_steps):
                    steps += 1
                    turn: Turn = chat.step()
                    tokens_in += turn.input_tokens
                    tokens_out += turn.output_tokens
                    if not turn.tool_calls:
                        final_text = turn.text
                        break
                    results = []
                    for call in turn.tool_calls:
                        results.append((call, await _run_tool(client, call, seen, tool_log, conversation_id)))
                    chat.add_tool_results(results)
                else:
                    raise AgentOutputError(f"No final answer after {settings.max_steps} steps")
                parsed = _parse_final(final_text)
            except AgentOutputError as e:
                error = str(e)
                agent_span.status = "error"
                _capture(e, "error", {"claims.claim_no": claim_no, "claims.failure": "bad_output"})

            cited = [str(e).strip() for r in parsed["reasons"] if isinstance(r, dict)
                     for e in (r.get("evidence") or [])]
            ungrounded = sorted({e for e in cited if e not in seen})
            guard = _guard(version, claim_no, parsed, ungrounded)
            latency = time.monotonic() - t0

            agent_span.set_attributes({
                "claims.decision.model": parsed["decision"],
                "claims.decision.final": guard["final_decision"],
                "claims.payable_lkr": guard["final_payable"] if guard["final_payable"] is not None else -1,
                "claims.evidence.cited": len(cited),
                "claims.evidence.ungrounded": len(ungrounded),
                "claims.evidence.ungrounded_ids": ",".join(ungrounded)[:500],
                "claims.tool_calls": len(tool_log),
                "claims.steps": steps,
                "claims.tokens.input": tokens_in,
                "claims.tokens.output": tokens_out,
                "claims.rules.decision": guard["rules_decision"],
                "claims.guard.would_block": guard["would_block"],
                "claims.guard.blocked": guard["blocked"],
            })
            if guard["final_decision"] != parsed["decision"]:
                agent_span.set_attribute("gen_ai.response.text", json.dumps(
                    {"decision": guard["final_decision"], "payable_lkr": guard["final_payable"],
                     "note": "changed by coverage guard"}))
            trace_id = agent_span.trace_id

    return {
        "claim_no": claim_no, "version": version, "model": settings.llm_model,
        "decision_model": parsed["decision"], "decision": guard["final_decision"],
        "payable_model": parsed["payable_lkr"], "payable_lkr": guard["final_payable"],
        "reasons": parsed["reasons"], "cited": cited, "ungrounded": ungrounded,
        "rules_decision": guard["rules_decision"], "would_block": guard["would_block"],
        "blocked": guard["blocked"], "payable_corrected": guard["payable_corrected"],
        "tools": [t["name"] for t in tool_log], "tool_log": tool_log,
        "steps": steps, "input_tokens": tokens_in, "output_tokens": tokens_out,
        "latency_s": round(latency, 2), "error": error,
        "trace_id": trace_id, "conversation_id": conversation_id,
    }


async def _run_tool(client, call, seen: set[str], tool_log: list[dict], conversation_id: str) -> dict:
    args_json = json.dumps(call.args, ensure_ascii=False)
    with sentry_sdk.start_span(name=f"execute_tool {call.name}", attributes={
        "sentry.op": "gen_ai.execute_tool",
        "gen_ai.operation.name": "execute_tool",
        "gen_ai.tool.name": call.name,
        "gen_ai.tool.type": "function",
        "gen_ai.tool.call.arguments": args_json,
        "mcp.server.name": "lotus-shield-claims",
    }) as span:
        try:
            res = await client.call_tool(call.name, call.args, meta=trace_meta(conversation_id))
            result = _parse_tool_result(res)
            if getattr(res, "is_error", False):
                span.status = "error"
                span.set_attribute("claims.tool.error", True)
        except Exception as e:  # noqa: BLE001  the model sees the error and can recover
            span.status = "error"
            sentry_sdk.capture_exception(e)
            result = {"error": f"{type(e).__name__}: {e}"}
        new_ids = _evidence_from(result)
        seen.update(new_ids)
        found = result.get("found")
        span.set_attributes({
            "gen_ai.tool.call.result": json.dumps(result, ensure_ascii=False)[:4000],
            "claims.evidence.returned": len(new_ids),
        })
        if found is not None:
            span.set_attribute("claims.lookup.found", bool(found))
        tool_log.append({"name": call.name, "args": call.args, "found": found, "evidence": len(new_ids)})
        return result


def _guard(version: str, claim_no: str, parsed: dict, ungrounded: list[str]) -> dict:
    """Compare the agent's decision with the coverage rules. Shadow mode only records; enforce mode blocks."""
    mode = "enforce" if version == "v3" else "shadow"
    rules_out = rules.evaluate(claim_no)
    rules_decision = rules_out["decision"]
    model_decision = parsed["decision"]
    uncovered = model_decision == "approve" and rules_decision != "approve"
    ungrounded_approval = model_decision == "approve" and bool(ungrounded)
    would_block = uncovered or ungrounded_approval
    final_decision, final_payable = model_decision, parsed["payable_lkr"]
    blocked = corrected = False
    reason = "uncovered" if uncovered else ("ungrounded" if ungrounded_approval else "none")
    clauses = ",".join(sorted({f["clause_id"] for f in rules_out["findings"]})) or "none"

    with sentry_sdk.start_span(name="guard coverage", attributes={
        "sentry.op": "guard.coverage",
        "guard.mode": mode,
        "guard.model_decision": model_decision,
        "guard.rules_decision": rules_decision,
        "guard.rules_clauses": clauses,
        "guard.ungrounded_count": len(ungrounded),
    }) as span:
        if mode == "enforce":
            if would_block:
                final_decision, final_payable, blocked = "refer", None, True
            elif final_decision == "approve" and final_payable != rules_out["payable_lkr"]:
                final_payable, corrected = rules_out["payable_lkr"], True
        span.set_attributes({"guard.would_block": would_block, "guard.blocked": blocked,
                             "guard.reason": reason, "guard.payable_corrected": corrected,
                             "guard.final_decision": final_decision})

        tags = {"claims.claim_no": claim_no, "guard.mode": mode, "guard.rules_clauses": clauses}
        if uncovered and not blocked:
            _capture(UncoveredApprovalError(
                f"Approval shipped for a claim the policy does not cover (rules: {rules_decision}, {clauses})"),
                "error", {**tags, "guard.action": "shipped"})
        elif blocked:
            _capture(UncoveredApprovalError(
                f"Guard blocked an approval (reason: {reason}; rules: {rules_decision}, {clauses})"),
                "warning", {**tags, "guard.action": "blocked"})
        if ungrounded:
            _capture(UngroundedCitationError(
                f"Agent cited {len(ungrounded)} evidence id(s) that no tool returned"),
                "warning", {**tags, "claims.ungrounded_count": len(ungrounded)})

    return {"rules_decision": rules_decision, "would_block": would_block, "blocked": blocked,
            "final_decision": final_decision, "final_payable": final_payable, "payable_corrected": corrected}
