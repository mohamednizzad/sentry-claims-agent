"""Start the MCP server as a subprocess and connect to it."""

from __future__ import annotations

import os
import sys
from contextlib import asynccontextmanager

from mcp import Client
from mcp.client.stdio import StdioServerParameters

from .config import ROOT

PASS_THROUGH = ("SENTRY_DSN", "SENTRY_RELEASE", "SENTRY_ENVIRONMENT", "CLAIMS_CAPTURE_FILE",
                "SENTRY_AGENT_HINTS", "SENTRY_DEBUG")


@asynccontextmanager
async def claims_server(version: str, environment: str):
    env = {k: os.environ[k] for k in PASS_THROUGH if os.environ.get(k)}
    env.update({"CLAIMS_TOOLSET": version, "SENTRY_ENVIRONMENT": os.environ.get("SENTRY_ENVIRONMENT", environment),
                "PYTHONIOENCODING": "utf-8", "SENTRY_AGENT_HINTS": "0"})
    params = StdioServerParameters(command=sys.executable, args=["-m", "claims_agent.mcp_server"],
                                   env=env, cwd=str(ROOT))
    async with Client(params) as client:
        listing = await client.list_tools()
        tools = [{"name": t.name, "description": t.description or "", "input_schema": t.input_schema}
                 for t in listing.tools]
        yield client, tools
