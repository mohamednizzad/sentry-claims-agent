"""Sentry setup shared by the agent process and the MCP server process.

- Agent Tracing: model calls are traced by Sentry's Google GenAI / OpenAI
  integrations; agent, tool and guard spans are added in agent.py; the MCP
  server's spans come from Sentry's MCP integration.
- One trace across two processes: the agent sends `sentry-trace` and `baggage`
  in the MCP request `_meta`, and the server continues that trace.
- Scrubbing: names, NIC numbers and e-mail addresses are replaced before any
  span or error leaves the machine. Vehicle numbers are masked but keep their
  shape ("WP CAB-4521" -> "WP XXX-9999"), so a format mismatch still shows in
  the trace without exposing the real number.
"""

from __future__ import annotations

import logging
import os
import re
from typing import Any

import sentry_sdk
from sentry_sdk.integrations.logging import LoggingIntegration

from . import AGENT_NAME, VERSIONS, data_store

log = logging.getLogger("claims_agent")

_NIC_OLD = re.compile(r"\b\d{9}[VvXx]\b")
_NIC_NEW = re.compile(r"\b\d{12}\b")
_EMAIL = re.compile(r"\b[\w.+-]+@[\w-]+(?:\.[\w-]+)*\.[A-Za-z]{2,}\b")
_PLATE_UPPER = re.compile(r"\b(?:([A-Z]{2})\s+)?([A-Z]{2,3})([- ])(\d{4})\b")
_PLATE_LOWER = re.compile(r"\b([a-z]{2})-([a-z]{2,3})-(\d{4})\b")
_names_pattern: re.Pattern | None = None


def _names() -> re.Pattern:
    global _names_pattern
    if _names_pattern is None:
        names = sorted(data_store.known_person_names(), key=len, reverse=True)
        parts = [re.escape(n) for n in names]
        # Also catch each first name / surname on its own (e.g. "Mr. Perera").
        singles = {w for n in names for w in n.split() if len(w) > 3 and w[0].isupper()}
        parts += [re.escape(w) for w in sorted(singles, key=len, reverse=True)]
        _names_pattern = re.compile(r"\b(" + "|".join(parts) + r")\b")
    return _names_pattern


def _mask_plate_upper(m: re.Match) -> str:
    prov = f"{m.group(1)} " if m.group(1) else ""
    return f"{prov}{'X' * len(m.group(2))}{m.group(3)}9999"


def _mask_plate_lower(m: re.Match) -> str:
    return f"{m.group(1)}-{'x' * len(m.group(2))}-9999"


def scrub_text(s: str) -> str:
    s = _NIC_OLD.sub("[NIC]", s)
    s = _NIC_NEW.sub("[NIC]", s)
    s = _EMAIL.sub("[EMAIL]", s)
    s = _names().sub("[NAME]", s)
    s = _PLATE_UPPER.sub(_mask_plate_upper, s)
    s = _PLATE_LOWER.sub(_mask_plate_lower, s)
    return s


_KEEP_KEYS = {"release", "environment", "event_id", "trace_id", "span_id", "parent_span_id", "platform"}


def _scrub(obj: Any) -> Any:
    if isinstance(obj, str):
        return scrub_text(obj)
    if isinstance(obj, dict):
        return {k: (v if (k in _KEEP_KEYS or str(k).startswith("sentry.")) else _scrub(v)) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_scrub(v) for v in obj]
    if isinstance(obj, tuple):
        return tuple(_scrub(v) for v in obj)
    return obj


def _before_send(event: dict, hint: dict) -> dict:
    return _scrub(event)


def _before_send_span(span: dict, hint: dict) -> dict:
    span["name"] = scrub_text(span.get("name", ""))
    attrs = span.get("attributes") or {}
    for k, v in list(attrs.items()):
        if isinstance(v, dict) and "value" in v:
            v = v["value"]
        attrs[k] = v if k.startswith("sentry.") else _scrub(v)
    span["attributes"] = attrs
    return span


def release_for(version: str) -> str:
    return f"{AGENT_NAME}@{VERSIONS[version]}"


def init_sentry(*, version: str, environment: str, role: str) -> bool:
    """Start Sentry. Returns False (and sends nothing) when SENTRY_DSN is not set."""
    dsn = os.environ.get("SENTRY_DSN") or None
    options: dict[str, Any] = dict(
        dsn=dsn,
        release=os.environ.get("SENTRY_RELEASE") or release_for(version),
        environment=os.environ.get("SENTRY_ENVIRONMENT") or environment,
        traces_sample_rate=1.0,          # every claim is traced; this is a local demo, not production
        # Prompts, tool arguments and results are recorded so traces and Conversations
        # are readable. before_send_span scrubs them first.
        data_collection={"gen_ai": {"inputs": True, "outputs": True},
                         "mcp": {"inputs": True, "outputs": True}},
        before_send=_before_send,
        before_send_span=_before_send_span,
        integrations=[LoggingIntegration(level=logging.INFO, event_level=logging.ERROR)],
        _experiments={"agent_setup_complete": True},
    )
    transport = os.environ.get("CLAIMS_CAPTURE_FILE")
    if transport:  # offline tests only: write envelopes to a file instead of sending them
        from .capture import FileTransport

        options["transport"] = FileTransport
        options["dsn"] = dsn or "https://public@o0.ingest.sentry.io/0"
    sentry_sdk.init(**options)
    sentry_sdk.set_tag("service", role)
    return bool(options["dsn"])


def trace_meta(conversation_id: str | None = None) -> dict[str, str]:
    """Trace headers to put in an MCP request's _meta, so the server joins this trace."""
    meta = {"claims/conversation-id": conversation_id} if conversation_id else {}
    tp = sentry_sdk.get_traceparent()
    if tp:
        meta["sentry-trace"] = tp
    bg = sentry_sdk.get_baggage()
    if bg:
        meta["baggage"] = bg
    return meta
