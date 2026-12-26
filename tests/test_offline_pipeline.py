"""End-to-end plumbing test with the offline scripted model (no keys, nothing sent to Sentry)."""

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_v2_misses_police_report_and_v3_finds_it(tmp_path):
    cap = tmp_path / "cap.jsonl"
    env = {**os.environ, "LLM_PROVIDER": "scripted", "CLAIMS_CAPTURE_FILE": str(cap), "SENTRY_AGENT_HINTS": "0"}
    env.pop("SENTRY_DSN", None)
    for v in ("v2", "v3"):
        subprocess.run([sys.executable, "-m", "claims_agent.evaluate", "--version", v, "--claims", "CLM-D03"],
                       cwd=ROOT, env=env, check=True, capture_output=True, timeout=120)
    spans = []
    for line in cap.read_text(encoding="utf-8").splitlines():
        d = json.loads(line)
        if d["type"] == "span" and d["payload"]:
            spans += d["payload"].get("items", [d["payload"]])

    def attr(s, k):
        v = (s.get("attributes") or {}).get(k)
        return v.get("value") if isinstance(v, dict) else v

    police = [s for s in spans if attr(s, "sentry.op") == "mcp.server" and attr(s, "gen_ai.tool.name") == "get_police_report"]
    found = {attr(s, "sentry.release"): attr(s, "claims.lookup.found") for s in police}
    assert found == {"claims-triage@2.0.0": False, "claims-triage@3.0.0": True}
    # MCP server spans are children of the agent's tool spans (one trace across processes)
    by_id = {s["span_id"]: s for s in spans}
    for s in police:
        assert attr(by_id[s["parent_span_id"]], "sentry.op") == "gen_ai.execute_tool"
    assert "CAH-7782" not in cap.read_text(encoding="utf-8")
