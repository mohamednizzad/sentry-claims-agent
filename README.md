# Lotus Shield claims triage agent, traced with Sentry

An AI agent that triages Sri Lankan motor insurance claims: it reads the claim form, the
policy schedule, the police report and the assessor's report through an MCP server, then
recommends **approve**, **refer** or **decline** with the payable amount and the evidence
behind every reason.

Built for the [DEV Sentry Agent Tracing Challenge](https://dev.to/challenges/sentry-2026-12-02).
The point of the project is what Sentry Agent Tracing shows about it across three releases.

> All data is synthetic. Lotus Shield Insurance, the people, NIC numbers and vehicle numbers are
> invented. NIC numbers start with zeros so they cannot belong to anyone.

## What the three releases are

| Release | What changed | What the traces are expected to show |
|---|---|---|
| `claims-triage@1.0.0` (v1) | Two tools: claim form and policy wording search | The agent trusts the claimant's form. It never sees the schedule, police or assessor report, so excluded claims get approved. |
| `claims-triage@2.0.0` (v2) | Adds schedule, police report, assessor report and clause tools, and a detailed prompt | Much better, but `get_police_report` returns `found: false` when the claimant wrote the vehicle number as `WP CAH-7782` and the police index files it as `CAH-7782`. The tool span is green, the answer is wrong. |
| `claims-triage@3.0.0` (v3) | Vehicle numbers normalised in the MCP server, a `check_coverage` rules tool, and a coverage guard that blocks approvals the rules don't support | Wrongful approvals should drop to zero, measured on the dev set and on a holdout set written after the fix. |

These are the designed failure points. Report only what your own runs and traces show.

## How it is traced

One claim = one trace = one conversation, across two processes:

```
invoke_agent claims-triage                gen_ai.invoke_agent   agent process
├─ chat gemini-3.5-flash-lite             gen_ai.chat           Sentry Google GenAI integration (tokens, prompts)
├─ execute_tool get_police_report         gen_ai.execute_tool   + claims.lookup.found
│   └─ tools/call get_police_report       mcp.server            MCP server process (Sentry MCP integration)
├─ ...
└─ guard coverage                         guard.coverage        shadow in v1/v2, enforced in v3
```

- **Agent, model and tool spans**: the Gemini (or OpenAI-compatible) integration records model calls
  and token usage; `claims_agent/agent.py` adds the agent span and tool spans.
- **MCP spans in the same trace**: the agent passes `sentry-trace` and `baggage` in each MCP request's
  `_meta`; the server continues the trace (`claims_agent/mcp_server.py`).
- **Evidence ids**: every record has an evidence prefix (`CF:CLM-D03`, `SCH:PL-26003`,
  `POL:POLREP-1003`, clause ids like `EXC-3.3`). The agent span records how many cited ids no tool
  ever returned (`claims.evidence.ungrounded`).
- **Guard span and issues**: `UncoveredApprovalError` with tag `guard.action=shipped` when an
  approval goes out that the rules don't support (v1/v2), or `guard.action=blocked` when v3 stops it.
  `UngroundedCitationError` when the agent cites evidence it never retrieved.
- **Releases and environments**: `claims-triage@1.0.0/2.0.0/3.0.0`; environment `dev` or `holdout`.
- **Conversations**: `gen_ai.conversation.id` is set per claim, in both processes.
- **Scrubbing**: before anything leaves your machine, names, NIC numbers and e-mail addresses are
  replaced, and vehicle numbers are masked but keep their shape (`WP CAH-7782` becomes
  `WP XXX-9999`), so the format bug is still visible in Sentry. See `claims_agent/telemetry.py`.

## Setup on Windows (nothing on drive C)

Everything lives in one folder on another drive: the code, Python itself, the packages, the
caches and even the temp files. Deleting the folder removes all of it.

1. **Put the project on a non-C drive.** Unzip it to, for example, `D:\sentry-claims-agent`
   (any drive letter other than C works; the setup refuses to run from C).
2. **Run the setup.** Open Command Prompt (or PowerShell), then:
   ```
   D:
   cd \sentry-claims-agent
   setup.cmd
   ```
   It downloads `uv` (a small Python manager) into `.tools\uv`, installs Python 3.13 into
   `.tools\python` without touching the Windows registry or PATH, creates `.venv`, installs the
   packages and copies `.env.example` to `.env`.
   If the download is blocked, get `uv-x86_64-pc-windows-msvc.zip` from
   https://github.com/astral-sh/uv/releases yourself, unzip it so that
   `.tools\uv\uv.exe` exists, and run `setup.cmd` again.
3. **Check it works without any keys:** `run.cmd test` (about 10 seconds, 45 tests).
4. **Create the Sentry project.** In Sentry: Projects, Create Project, platform **Python**, name it
   `claims-triage-agent`. Then Settings, Projects, `claims-triage-agent`, **Client Keys (DSN)**, and copy the DSN.
5. **Get a free Gemini key** at https://aistudio.google.com/apikey
6. **Add both to `.env`.** Open `.env` in Notepad (`notepad .env`) and fill in `SENTRY_DSN=` and
   `GEMINI_API_KEY=`. Save. The file stays on your machine and is in `.gitignore`.
7. **First traced run:** `run.cmd demo --version v1 --claim CLM-D03`. Then open Sentry,
   **Insights, AI, Agents** (or **Explore, Traces**) and you should see the trace within a minute.

### Running the experiment

```
run.cmd evaluate --version v1 --set dev
run.cmd evaluate --version v2 --set dev
run.cmd evaluate --version v3 --set dev
run.cmd evaluate --version v1 --set holdout
run.cmd evaluate --version v2 --set holdout
run.cmd evaluate --version v3 --set holdout
run.cmd report
```

`results\comparison.md` then holds the before-and-after table for your post. Each run also
writes a per-claim table with the trace id of every claim, so you can open the exact trace in
Sentry (search the trace id in Explore, Traces).

**Free-tier limits.** The six runs make roughly 500 model calls. The default pause of 4.5 s between
calls keeps you under the per-minute limit; the whole experiment takes about 45 minutes. Free daily
limits change, so check yours on the [AI Studio rate-limit page](https://aistudio.google.com/rate-limit)
before you start, and try `run.cmd evaluate --version v1 --set dev --limit 3` first. If you hit the
daily limit, run the rest the next day, or use `--claims CLM-D01,CLM-D02` to rerun a few.

### Option B: a local model with Ollama

Install Ollama to a non-C folder (its Windows installer accepts `OllamaSetup.exe /DIR="D:\Ollama"`).
Quit the Ollama tray app, then in a Command Prompt run `set OLLAMA_MODELS=D:\Ollama\models` and
`ollama serve`, so the model files stay off C. In a second window pull a model that supports tool
calling, e.g. `ollama pull qwen3:8b`, then in `.env`:

```
LLM_PROVIDER=openai_compat
LLM_MODEL=qwen3:8b
OPENAI_BASE_URL=http://localhost:11434/v1
LLM_MIN_INTERVAL_S=0
```

Ollama's own installer still adds a Start-menu entry and an uninstaller record on C; the
Gemini route doesn't need either.

### What stays on drive C

With the steps above: nothing from this project. `setup.cmd` and `run.cmd` point uv's cache,
Python downloads, pip's cache, Python's bytecode cache and the TEMP folder into `.tools`. Your
browser's own download folder is the one exception if you download the zip there; move it after.

## Project layout

```
claims_agent/
  agent.py        agent loop, tool spans, evidence tracking, coverage guard, issues
  mcp_server.py   MCP server with the claims tools (CLAIMS_TOOLSET=v1|v2|v3)
  rules.py        deterministic coverage rules (check_coverage tool and the guard)
  telemetry.py    Sentry init, trace propagation to MCP, scrubbing
  llm.py          Gemini, OpenAI-compatible and offline providers
  prompts.py      the three system prompts
  evaluate.py     run a release over a test set and score it
  report.py       comparison table across releases
  demo.py         triage one claim, verbose (for the video)
data/             synthetic policy wording, schedules, claim forms, police and assessor reports
data/testsets/    dev (24 claims) and holdout (10 claims) with expected decisions
scripts/build_dataset.py   how the synthetic data was made
tests/            rules vs expected answers, scrubbing, offline end-to-end trace test
docs/SENTRY_WALKTHROUGH.md   what to open in Sentry, dashboards, the alert, screenshots to take
```

## Credits

Written from scratch in December 2026 for the challenge, with help from Claude (Anthropic).
Uses the Sentry Python SDK, the MCP Python SDK, Google Gen AI SDK and the OpenAI Python SDK under
their own licences. MIT licence for this repository.
