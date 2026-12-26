"""Triage one claim and print what happened. Good for the demo video.

  python -m claims_agent.demo --version v3 --claim CLM-D03
"""

from __future__ import annotations

import argparse
import asyncio
import json
from datetime import datetime

import sentry_sdk

from .agent import triage
from .config import load_settings
from .llm import _Pacer
from .session import claims_server
from .telemetry import init_sentry, release_for


async def main_async(version: str, claim_no: str) -> None:
    settings = load_settings()
    sending = init_sentry(version=version, environment="dev", role="claims-agent")
    print(f"{release_for(version)} | {settings.llm_provider}/{settings.llm_model} | "
          f"Sentry {'on' if sending else 'off (no SENTRY_DSN)'}")
    async with claims_server(version, "dev") as (client, tools):
        print("Tools:", ", ".join(t["name"] for t in tools))
        out = await triage(client, tools, settings, version, claim_no,
                           f"{version}-demo-{datetime.now():%H%M%S}", _Pacer(settings.min_interval_s))
    for t in out["tool_log"]:
        print(f"  tool {t['name']}({json.dumps(t['args'])}) found={t['found']} evidence={t['evidence']}")
    print(f"\nAgent said: {out['decision_model']}  |  after guard: {out['decision']}  |  "
          f"payable: {out['payable_lkr']}  |  rules: {out['rules_decision']}")
    for r in out["reasons"]:
        print(f"  - {r.get('text')}  {r.get('evidence')}")
    if out["ungrounded"]:
        print("Cited but never returned by a tool:", ", ".join(out["ungrounded"]))
    print(f"Tokens {out['input_tokens']}+{out['output_tokens']}, {out['latency_s']} s, trace {out['trace_id']}")
    sentry_sdk.flush(timeout=10)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--version", choices=["v1", "v2", "v3"], default="v3")
    ap.add_argument("--claim", default="CLM-D03")
    a = ap.parse_args()
    asyncio.run(main_async(a.version, a.claim))


if __name__ == "__main__":
    main()
