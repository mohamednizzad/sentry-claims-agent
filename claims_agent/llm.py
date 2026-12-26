"""Model providers with one small interface, so the agent loop is the same for all of them.

- gemini         Google Gemini API (free tier key from Google AI Studio). Traced by
                 Sentry's Google GenAI integration.
- openai_compat  Any OpenAI-compatible server, e.g. a local Ollama. Traced by
                 Sentry's OpenAI integration.
- scripted       Offline, no model at all. A fixed script that only exists to test the
                 plumbing (tools, MCP, spans, scrubbing) without a key. Its numbers mean
                 nothing and must not be used in the write-up.
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass, field
from typing import Any

import sentry_sdk

from .config import Settings


@dataclass
class ToolCall:
    id: str
    name: str
    args: dict


@dataclass
class Turn:
    text: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    input_tokens: int = 0
    output_tokens: int = 0


class RateLimited(Exception):
    pass


class _Pacer:
    """Waits between model calls so a free-tier key stays under its requests-per-minute limit."""

    def __init__(self, min_interval_s: float):
        self.min_interval_s = min_interval_s
        self._last = 0.0

    def wait(self):
        gap = time.monotonic() - self._last
        if gap < self.min_interval_s:
            time.sleep(self.min_interval_s - gap)
        self._last = time.monotonic()


def _with_retries(fn, is_rate_limit, attempts: int = 5):
    delay = 15.0
    for i in range(attempts):
        try:
            return fn()
        except Exception as e:  # noqa: BLE001
            if not is_rate_limit(e) or i == attempts - 1:
                raise
            logging.getLogger("claims_agent").warning("Model rate-limited, retrying in %.0fs", delay)
            time.sleep(delay)
            delay *= 2


# ---------------------------------------------------------------------- Gemini
class GeminiChat:
    def __init__(self, settings: Settings, system: str, tools: list[dict], pacer: _Pacer):
        from google import genai
        from google.genai import types

        if not settings.gemini_api_key:
            raise SystemExit("GEMINI_API_KEY is not set. Add it to your .env file (see README).")
        self.types = types
        http_options = types.HttpOptions(base_url=settings.gemini_base_url) if settings.gemini_base_url else None
        self.client = genai.Client(api_key=settings.gemini_api_key, http_options=http_options)
        self.model = settings.llm_model
        self.pacer = pacer
        decls = [types.FunctionDeclaration(name=t["name"], description=t["description"],
                                           parameters_json_schema=t["input_schema"]) for t in tools]
        self.config = types.GenerateContentConfig(
            system_instruction=system,
            temperature=0,
            tools=[types.Tool(function_declarations=decls)],
            automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
        )
        self.history: list[Any] = []

    def send_user(self, text: str) -> None:
        self.history.append(self.types.Content(role="user", parts=[self.types.Part(text=text)]))

    def step(self) -> Turn:
        from google.genai import errors

        def call():
            self.pacer.wait()
            return self.client.models.generate_content(model=self.model, contents=self.history, config=self.config)

        resp = _with_retries(call, lambda e: isinstance(e, errors.APIError) and getattr(e, "code", None) in (429, 500, 503))
        cand = resp.candidates[0] if resp.candidates else None
        if cand is not None and cand.content is not None:
            self.history.append(cand.content)  # keeps thought signatures intact
        turn = Turn()
        for i, fc in enumerate(resp.function_calls or []):
            turn.tool_calls.append(ToolCall(id=fc.id or "", name=fc.name, args=dict(fc.args or {})))
        if not turn.tool_calls:
            turn.text = resp.text or ""
        u = resp.usage_metadata
        if u is not None:
            turn.input_tokens = u.prompt_token_count or 0
            turn.output_tokens = (u.candidates_token_count or 0) + (u.thoughts_token_count or 0)
        return turn

    def add_tool_results(self, results: list[tuple[ToolCall, dict]]) -> None:
        parts = [self.types.Part.from_function_response(name=c.name, response=r, id=c.id or None)
                 for c, r in results]
        self.history.append(self.types.Content(role="user", parts=parts))


# ------------------------------------------------------------ OpenAI-compatible
class OpenAICompatChat:
    def __init__(self, settings: Settings, system: str, tools: list[dict], pacer: _Pacer):
        import openai

        self.openai = openai
        self.client = openai.OpenAI(base_url=settings.openai_base_url, api_key=settings.openai_api_key)
        self.model = settings.llm_model
        self.pacer = pacer
        self.tools = [{"type": "function", "function": {"name": t["name"], "description": t["description"],
                                                         "parameters": t["input_schema"]}} for t in tools]
        self.messages: list[dict] = [{"role": "system", "content": system}]

    def send_user(self, text: str) -> None:
        self.messages.append({"role": "user", "content": text})

    def step(self) -> Turn:
        def call():
            self.pacer.wait()
            return self.client.chat.completions.create(model=self.model, messages=self.messages,
                                                       tools=self.tools, temperature=0)

        resp = _with_retries(call, lambda e: isinstance(e, self.openai.RateLimitError))
        msg = resp.choices[0].message
        entry: dict[str, Any] = {"role": "assistant", "content": msg.content or ""}
        turn = Turn(text=msg.content or "")
        if msg.tool_calls:
            entry["tool_calls"] = [{"id": tc.id, "type": "function",
                                    "function": {"name": tc.function.name, "arguments": tc.function.arguments}}
                                   for tc in msg.tool_calls]
            for tc in msg.tool_calls:
                try:
                    args = json.loads(tc.function.arguments or "{}")
                except json.JSONDecodeError:
                    args = {}
                turn.tool_calls.append(ToolCall(id=tc.id, name=tc.function.name, args=args))
            turn.text = ""
        self.messages.append(entry)
        if resp.usage:
            turn.input_tokens = resp.usage.prompt_tokens or 0
            turn.output_tokens = resp.usage.completion_tokens or 0
        return turn

    def add_tool_results(self, results: list[tuple[ToolCall, dict]]) -> None:
        for c, r in results:
            self.messages.append({"role": "tool", "tool_call_id": c.id, "content": json.dumps(r)})


# ------------------------------------------------------------------- Scripted
class ScriptedChat:
    """Offline stand-in for a model. Plumbing tests only; see module docstring."""

    def __init__(self, settings: Settings, system: str, tools: list[dict], pacer: _Pacer):
        self.model = settings.llm_model
        self.tool_names = [t["name"] for t in tools]
        self.claim_no = ""
        self.seen: dict[str, dict] = {}
        self.plan: list[str] = []
        self._n = 0

    def send_user(self, text: str) -> None:
        self.claim_no = text.split("claim ")[-1].split()[0].strip(".")

    def _chat_span(self, turn: Turn) -> Turn:
        turn.input_tokens = 900 + 250 * self._n
        turn.output_tokens = 60 if turn.tool_calls else 220
        with sentry_sdk.start_span(name=f"chat {self.model}", attributes={
            "sentry.op": "gen_ai.chat", "gen_ai.operation.name": "chat", "gen_ai.provider.name": "offline",
            "gen_ai.request.model": self.model, "gen_ai.response.model": self.model,
            "gen_ai.usage.input_tokens": turn.input_tokens, "gen_ai.usage.output_tokens": turn.output_tokens,
            "gen_ai.usage.total_tokens": turn.input_tokens + turn.output_tokens}):
            pass
        self._n += 1
        return turn

    def step(self) -> Turn:
        form = self.seen.get("get_claim_form", {}).get("record")
        nxt = None
        if form is None:
            nxt = ToolCall("s0", "get_claim_form", {"claim_no": self.claim_no})
        else:
            wanted = [("get_policy_schedule", {"policy_no": form["policy_no"]}),
                      ("get_police_report", {"vehicle_no": form["vehicle_no"]}),
                      ("get_assessor_report", {"claim_no": self.claim_no}),
                      ("check_coverage", {"claim_no": self.claim_no})]
            for name, args in wanted:
                if name in self.tool_names and name not in self.seen:
                    nxt = ToolCall(f"s{self._n}", name, args)
                    break
        if nxt:
            return self._chat_span(Turn(tool_calls=[nxt]))
        return self._chat_span(Turn(text=json.dumps(self._decide(form))))

    def _decide(self, form: dict) -> dict:
        cf = f"CF:{self.claim_no}"
        rules_out = self.seen.get("check_coverage")
        if rules_out:
            ev = [e for f in rules_out["findings"] for e in f["evidence"]] or [f"{cf}:description"]
            return {"decision": rules_out["decision"], "payable_lkr": rules_out["payable_lkr"],
                    "reasons": [{"text": "Coverage rules applied.", "evidence": ev[:3]}]}
        police = (self.seen.get("get_police_report") or {}).get("record")
        if police and police["alcohol_test"] in ("positive_above_limit", "refused"):
            return {"decision": "decline", "payable_lkr": None,
                    "reasons": [{"text": "Alcohol.", "evidence": [f"POL:{police['report_no']}:alcohol_test", "EXC-3.1"]}]}
        # Naive approval of the claimed amount less a remembered excess, citing a clause it never read.
        return {"decision": "approve", "payable_lkr": form["amount_claimed_lkr"] - 15000,
                "reasons": [{"text": "Accident is covered.", "evidence": [f"{cf}:description", "POL-1.1"]}]}

    def add_tool_results(self, results: list[tuple[ToolCall, dict]]) -> None:
        for c, r in results:
            self.seen[c.name] = r


def make_chat(settings: Settings, system: str, tools: list[dict], pacer: _Pacer):
    cls = {"gemini": GeminiChat, "openai_compat": OpenAICompatChat, "scripted": ScriptedChat}.get(settings.llm_provider)
    if cls is None:
        raise SystemExit(f"Unknown LLM_PROVIDER {settings.llm_provider!r}. Use gemini, openai_compat or scripted.")
    return cls(settings, system, tools, pacer)


def provider_name(settings: Settings) -> str:
    return {"gemini": "gcp.gemini", "openai_compat": "openai", "scripted": "offline"}.get(settings.llm_provider, "unknown")
