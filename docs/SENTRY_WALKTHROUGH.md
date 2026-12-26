# What to open in Sentry, and the screenshots to take

Sentry's menus move around; if a name below differs, search for it with the command palette (Ctrl+K).

## 1. AI Agents overview
**Insights, AI, Agents.** Filter by release (`claims-triage@1.0.0` vs `3.0.0`) and environment
(`dev`, `holdout`). Shows agent runs, model calls, tool calls, tokens and cost per model.
*Screenshot 1:* the overview with all three releases visible.

## 2. One trace, end to end
Open a v2 trace for **CLM-D03** (trace id is in `results\v2-dev-...md`). In the trace view you should
see `invoke_agent` with its `chat` spans, each `execute_tool` span, and under each one the MCP
server's `tools/call` span from the other process.
Click `tools/call get_police_report`: arguments show `WP XXX-9999`, result `found: false`, and
`claims.lookup.found = false`. Then open the same claim in v3: the key is `XXX-9999` and it is found.
*Screenshot 2:* v2 police lookup span (green, `found: false`).
*Screenshot 3:* v3 same span (`found: true`) and the `check_coverage` span.

## 3. The guard and the issues
**Issues.** Look for `UncoveredApprovalError` (tag `guard.action = shipped` for v1/v2,
`blocked` for v3) and `UngroundedCitationError`. Open one: it links back to the trace.
*Screenshot 4:* the issue with its tags and the linked trace.

**Alert:** Alerts, Create Alert, Issues. Condition: a new issue is created / an event is seen.
Filter: tag `guard.action` equals `shipped`. Action: e-mail yourself. Name it
"Claim approved that the policy does not cover". Run v1 again on one claim to see it fire.
*Screenshot 5:* the alert rule, and the e-mail or the alert's history.

**Seer (if your plan has it):** on an `UncoveredApprovalError` issue, try Seer's root-cause
analysis and note whether it points at the missing police report. If Seer isn't on your plan,
leave it out of the post.

## 4. Spans search and a custom dashboard
**Explore, Traces** (span search):
- `span.op:mcp.server claims.lookup.found:false` grouped by release: the silent lookups.
- `span.op:guard.coverage guard.would_block:true` grouped by release: approvals the rules don't support.
- `span.op:gen_ai.invoke_agent` with `avg(span.duration)` and the `claims.tokens.input` attribute per release.

Save these as widgets on a dashboard named "Claims triage: v1 vs v3".
*Screenshot 6:* the dashboard.

## 5. Conversations
**Insights, AI, Conversations** (or the conversation id on the agent span). Each claim is one
conversation, id like `v2-dev-20261226-...-CLM-D03`. Open one and show the messages and tool calls.
*Screenshot 7:* a conversation for a wrongful approval.

## 6. Scrubbing proof
Open any `chat` span's input messages: names show as `[NAME]`, NIC numbers as `[NIC]`, e-mails as
`[EMAIL]`, vehicle numbers as `XXX-9999`.
*Screenshot 8:* a scrubbed prompt.

Crop or blur anything in the browser that shows your account e-mail before you post.
