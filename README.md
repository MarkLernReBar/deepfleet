# DeepFleet

**Self-hosted mission control for LangChain Deep Agents (`create_deep_agent()`), built so teams run, approve, trace, and export multi-agent fleets without SaaS lock-in.**

DeepFleet pairs a React, Express, tRPC, and MySQL control plane with a dual execution router that dispatches runs to a Python FastAPI `deepagents` sidecar or falls back to a built-in TypeScript orchestrator when no worker is attached.

[![CI](https://github.com/MarkLernReBar/deepfleet/actions/workflows/ci.yml/badge.svg)](https://github.com/MarkLernReBar/deepfleet/actions/workflows/ci.yml)
![Node 22+](https://img.shields.io/badge/node-22%2B-339933)
![Python worker 3.12+](https://img.shields.io/badge/python%20worker-3.12%2B%20optional-3776ab)
![Tests](https://img.shields.io/badge/tests-44%20passing%20(29%20vitest%20%2B%2015%20pytest)-2ea043)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

## Why standard agent fleet setups break

| Failure mode | What naive setups do | What DeepFleet guarantees mechanically |
| --- | --- | --- |
| Hosted platform lock-in | Store prompts, subagents, and MCP endpoints in proprietary SaaS dashboards with no code exit path. | [server/codeExport.ts](server/codeExport.ts) generates standalone `create_deep_agent()` Python code with `MultiServerMCPClient`, subagents, skills, and memory from the live database record. |
| Fragile Python sidecar dependency | Fail every run when the Python runtime is offline or unconfigured during local UI work. | [server/runStream.ts](server/runStream.ts) and [server/agentRun.ts](server/agentRun.ts) probe `GET /health` on `WORKER_URL` and automatically fall back to [server/orchestrator.ts](server/orchestrator.ts) while preserving the same five SSE step types. |
| Unchecked sensitive tool execution | Let agents run shell commands, file writes, or outbound emails without an explicit approval gate. | Tools carry `requiresApproval` flags with per-agent overrides in `agentTools`. The built-in orchestrator pauses execution, creates a row in `approvals`, and resumes only after an operator approves or rejects in `/inbox`. |
| Credential sprawl across shared bots and personal assistants | Mix shared service tokens with individual user credentials in one flat environment file. | Every agent declares an `identityType` (`claw` for shared credentials or `assistant` for per-user credentials), paired with scoped `credentials` records and five-tier RBAC `shares` (`viewer`, `can-run`, `can-edit`, `can-clone`, `owner`). |
| Opaque multi-step agent failures | Collapse planning, delegation, and tool calls into a single log line after the run ends. | Both execution engines persist and stream ordered `plan`, `tool_call`, `tool_result`, `subagent`, and `message` steps into `runSteps`, with optional LangSmith deep links via `langsmithRunId`. |

## Comparison with managed fleet platforms

| Capability | LangSmith Fleet and LangGraph Platform | DeepFleet (self-hosted MIT) |
| --- | --- | --- |
| License and hosting | Commercial hosted service | MIT-licensed self-hosted Node 22 app with MySQL and optional Python sidecar |
| Agent builder and templates | Hosted no-code editor and templates | 6-step builder (`Identity`, `Model`, `Prompt`, `Tools`, `Subagents`, `Harness`) plus 4 starter templates |
| Execution engine | Managed LangGraph runtime | Dual router supporting a Python FastAPI `create_deep_agent()` worker or built-in TypeScript orchestrator |
| Code eject | Hosted deployment config | One-click `create_deep_agent()` Python snippet export per agent |
| Approval inbox and traces | Managed tracing and interrupts | Built-in SSE step traces, approval inbox (TypeScript engine), and LangSmith trace URL linking |
| Topology graph and live channel webhooks | Editable visual graph and managed inbound webhooks | Read-only topology graph and Google and Slack OAuth Connect today. Editable graph, worker HITL resume, and inbound webhooks are queued for Phase 5 |

## Verify in 30 seconds

Run the type-check, test suite, and production build offline with zero API keys and no running MySQL server.

```bash
pnpm install --frozen-lockfile
pnpm check
pnpm test
pnpm demo
pnpm build
```

Expected output from `pnpm test`:

```text
 ✓ server/catalogAndStream.test.ts (10)
 ✓ server/codeExport.test.ts (5)
 ✓ server/customModels.test.ts (2)
 ✓ server/integrationTools.test.ts (1)
 ✓ server/langsmith.test.ts (2)
 ✓ server/scheduleCron.test.ts (4)
 ✓ server/skills.test.ts (3)
 ✓ server/workerBridge.test.ts (2)

 Test Files  8 passed (8)
      Tests  29 passed (29)
```

Verify the Python worker lint, typecheck, 15 behavioral tests, and offline demo without API keys:

```bash
ruff check worker
mypy worker --ignore-missing-imports
pytest worker/tests -v
python3 worker/demo.py
```

## Architecture

```mermaid
flowchart LR
  UI["React + Vite UI (14 pages)"] -->|tRPC + SSE| API["Express + tRPC Control Plane"]
  API --> DB[("MySQL / Drizzle (17 tables)")]
  CRON["Cron Schedule Runner (60s tick)"] --> ROUTER["Dual Engine Router (runStream.ts / agentRun.ts)"]
  API --> ROUTER
  ROUTER -->|"WORKER_URL healthy"| PY["Python FastAPI Worker (POST /v1/runs/stream -> create_deep_agent)"]
  ROUTER -->|"No worker or unhealthy"| TS["Built-in TypeScript Orchestrator (orchestrator.ts + Approval Inbox)"]
  PY -->|"SSE: plan, tool_call, tool_result, subagent, message"| STREAM["POST /api/runs/stream"]
  TS -->|"SSE: plan, tool_call, tool_result, subagent, message"| STREAM
  STREAM --> UI
```

### Dual execution router

1. When a user triggers a run in the UI, chat, or cron scheduler, [server/runStream.ts](server/runStream.ts) or [server/agentRun.ts](server/agentRun.ts) calls `isWorkerConfigured()` and probes `GET /health` on `WORKER_URL` with a 4-second timeout.
2. When the worker responds with `{"status": "ok", "deepagents": true}`, [server/workerBridge.ts](server/workerBridge.ts) posts the serialized `AgentSpec` (model, custom endpoint config, system prompt, tools, `approval_tools`, subagents, `harness` flags, skills, and `AGENTS.md` memory) to `POST /v1/runs/stream` and persists streamed steps to `runSteps`.
3. When `WORKER_URL` is unset or unreachable, DeepFleet runs [server/orchestrator.ts](server/orchestrator.ts) against the configured LLM gateway, enforcing `requiresApproval` pauses via the `approvals` table before executing gated tools.
4. Both engines normalize output to the five `STEP_TYPES` in `shared/catalog.ts` (`plan`, `tool_call`, `tool_result`, `subagent`, `message`), so the trace viewer renders identical timelines regardless of backend.

## Application structure

### 14 UI pages (`client/src/pages/`)

| Page file | Route | Responsibility |
| --- | --- | --- |
| `Overview.tsx` | `/` | Fleet KPIs, run and token charts, and recent activity |
| `Chat.tsx` | `/chat` | Threaded in-app agent chat with unread and attention flags |
| `Templates.tsx` | `/templates` | Four starter blueprints (`executive-assistant`, `research-analyst`, `code-reviewer`, `customer-support`) |
| `Fleets.tsx` | `/fleets` | Fleet workspace creation, editing, and grouping |
| `Agents.tsx` | `/agents` | Filterable agent directory with `claw` and `assistant` identity tags |
| `AgentBuilder.tsx` | `/agents/new`, `/agents/:id/edit` | 6-step builder (`Identity`, `Model`, `Prompt`, `Tools`, `Subagents`, `Harness`) plus custom model registration |
| `AgentDetail.tsx` | `/agents/:id` | 8-tab inspector (`overview`, `graph`, `memory`, `tools`, `schedules`, `channels`, `sharing`, `code`) |
| `Runs.tsx` | `/runs` | Run history with status, token usage, and micro-USD cost estimates |
| `RunTrace.tsx` | `/runs/:id` | Live SSE step timeline and optional LangSmith trace deep link |
| `Inbox.tsx` | `/inbox` | Human-in-the-loop approval queue for paused tool calls |
| `Tools.tsx` | `/tools` | Built-in tool catalog, first-party integration catalog, remote MCP registry, and admin availability toggles |
| `Skills.tsx` | `/skills` | Workspace `SKILL.md` library attached to agents on demand |
| `Credentials.tsx` | `/credentials` | Masked API key and OAuth records scoped to shared (`claw`) or per-user (`assistant`) access |
| `NotFound.tsx` | Fallback | Route fallback view |

### 17 MySQL tables (`drizzle/schema.ts`)

Schema migrations live in `drizzle/migrations/` (`0001` through `0006`) and define 17 tables across four domains:

| Domain | Tables |
| --- | --- |
| Identity and workspaces | `users`, `fleets`, `credentials`, `shares` |
| Agent specification | `agents`, `tools`, `agentTools`, `subagents`, `skills`, `customModels` |
| Execution and governance | `runs`, `runSteps`, `approvals` |
| Automation and messaging | `agentSchedules`, `agentChannels`, `chatThreads`, `chatMessages` |

### One-click Python code export

Open the **Code** tab on any agent page to export its current database configuration from [server/codeExport.ts](server/codeExport.ts) as a runnable Python script.

```python
# Auto-generated by DeepFleet — reflects this agent's current configuration.
# pip install deepagents
from deepagents import create_deep_agent
from deepagents import SubAgent
from langchain_mcp_adapters.client import MultiServerMCPClient

mcp_client = MultiServerMCPClient({
    "github_mcp": {"url": "https://mcp.example.com", "transport": "streamable_http"},
})
mcp_tools = await mcp_client.get_tools()

subagents = [
    {
        "name": "web-researcher",
        "description": "Runs targeted searches and fetches pages",
        "prompt": "Gather facts from the web. Return bullet points with URLs.",
    },
]

agent = create_deep_agent(
    model="anthropic:claude-sonnet-4-6",
    system_prompt="You are a research analyst.",
    tools=[*mcp_tools],
    subagents=subagents,
    name="Research Analyst",
)

result = agent.invoke({"messages": [{"role": "user", "content": "..."}]})
print(result)
```

## Quick start

### Run the web control plane

DeepFleet requires Node 22+, pnpm 10+, and a MySQL-compatible database (MySQL or TiDB).

1. Install dependencies and create your environment file:

```bash
pnpm install --frozen-lockfile
cp .env.example .env
```

2. Edit `.env` with `DATABASE_URL`, `JWT_SECRET`, your OAuth settings, and your LLM gateway credentials.
3. Apply Drizzle migrations and start the development server on `http://localhost:3000`:

```bash
pnpm db:push
pnpm dev
```

### Attach the optional Python `deepagents` worker

To execute runs inside the real LangChain `deepagents` runtime instead of the built-in TypeScript orchestrator, start the FastAPI sidecar in `worker/` (Python 3.12+ recommended, matching `worker/Dockerfile`).

```bash
cd worker
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp env.example.txt .env
uvicorn deepfleet_worker.app:app --host 0.0.0.0 --port 8787
```

Set `WORKER_URL=http://localhost:8787` and `WORKER_TOKEN=<matching DEEPFLEET_WORKER_TOKEN>` in the root `.env` file, then confirm liveness:

```bash
curl http://localhost:8787/health
```

See [worker/README.md](worker/README.md) for Docker and `systemd` deployment instructions.

## Scripts and environment

| Command | Action |
| --- | --- |
| `pnpm dev` | Run Vite and Express in development mode with live reload |
| `pnpm check` | Run TypeScript type checking (`tsc --noEmit`) |
| `pnpm test` | Run all 29 Vitest tests across 8 test files |
| `pnpm demo` | Run the offline TypeScript code-export and cost-estimation demo |
| `pytest worker/tests -v` | Run all 15 Python worker tests |
| `python3 worker/demo.py` | Run the offline Python worker SSE and tool demo |
| `pnpm build` | Build the Vite client bundle and `esbuild` Node server into `dist/` |
| `pnpm start` | Start the compiled production server from `dist/index.js` |
| `pnpm db:push` | Generate and apply Drizzle MySQL migrations |

Key environment variables from [.env.example](.env.example):

| Variables | Purpose |
| --- | --- |
| `DATABASE_URL` | MySQL connection string |
| `JWT_SECRET` | Secret used to sign session cookies and channel OAuth state JWTs |
| `VITE_APP_ID`, `OAUTH_SERVER_URL`, `VITE_OAUTH_PORTAL_URL` | External OAuth portal configuration for user sign-in |
| `BUILT_IN_FORGE_API_URL`, `BUILT_IN_FORGE_API_KEY` | LLM gateway endpoint and key for the built-in TypeScript orchestrator |
| `WORKER_URL`, `WORKER_TOKEN` | Optional Python `deepagents` FastAPI worker endpoint and bearer secret |
| `LANGSMITH_ORG`, `LANGSMITH_PROJECT`, `LANGSMITH_HOST` | Optional settings enabling external LangSmith trace links on `/runs/:id` |
| `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, `SLACK_CLIENT_ID`, `SLACK_CLIENT_SECRET`, `APP_BASE_URL` | Optional credentials enabling OAuth Connect routes in [server/integrations.ts](server/integrations.ts) |

## Current scope and Phase 5 roadmap

DeepFleet shipped four parity phases documented in [DESIGN.md](DESIGN.md) and [docs/plans/fleet-parity-phase-1.md](docs/plans/fleet-parity-phase-1.md) through [docs/plans/fleet-parity-phase-4.md](docs/plans/fleet-parity-phase-4.md). The following constraints apply at the current revision:

- **External OAuth portal sign-in.** User authentication relies on an external OAuth portal configured via `OAUTH_SERVER_URL`, `VITE_OAUTH_PORTAL_URL`, and `VITE_APP_ID`.
- **Read-only topology graph.** [client/src/components/AgentGraph.tsx](client/src/components/AgentGraph.tsx) renders schedules, channels, tools, subagents, and skills in a read-only layout. Interactive drag-and-drop editing is queued for Phase 5.
- **Python worker HITL resume.** The built-in TypeScript orchestrator pauses and resumes through `/inbox`. The Python worker configures `interrupt_on` inside `create_deep_agent()`, and wiring a live `/v1/runs/{id}/resume` bridge from `/inbox` to the worker is queued for Phase 5.
- **Channel webhooks and MCP execution.** Slack and Gmail OAuth Connect flows persist OAuth credentials and link channel configs, and five first-party tools (`gmail_read`, `gmail_send`, `slack_post`, `tavily_search`, `google_calendar`) seed into the catalog. Live inbound Slack and Gmail webhooks and full MCP server handlers are queued for Phase 5.
- **Credential storage.** `credentials.secretValue` persists raw secrets in MySQL for self-hosted simplicity. Replace that column with an external secret manager before multi-tenant production exposure.
- **Worker token estimates.** When the Python worker completes a run without token usage metadata, [server/workerBridge.ts](server/workerBridge.ts) estimates tokens from input and output text length to populate cost charts.

## License

MIT. See [LICENSE](LICENSE).

<!-- PORTFOLIO_STACK_START -->
## Part of the Proof-Carrying Agents stack

This repository belongs to **Layer 6. Fleet operations, durable kernels, billing, and economics** in Mark Lerner's open-source [Proof-Carrying Agents portfolio](https://github.com/MarkLernReBar). Every repository replaces prompt guesswork with a mechanical check you can verify offline.

| Repository | Mechanical guarantee |
| --- | --- |
| **deepfleet** (this repo) | Self-hostable mission control for LangChain Deep Agents with Python worker and code eject |
| [antigravity-plugin-openrouter](https://github.com/MarkLernReBar/antigravity-plugin-openrouter) | Native multi-model OpenRouter subagents and live CoT/cost MCP App telemetry |
| [sender-lifecycle-guard](https://github.com/MarkLernReBar/sender-lifecycle-guard) | Pin-first multi-rep sender identity routing and advisory-locked departed-sender freeze and atomic reassignment engine |
| [pg-stripe-credit-guard](https://github.com/MarkLernReBar/pg-stripe-credit-guard) | Monotonic Stripe webhook watermarks, subscription tombstones, and atomic PostgreSQL credit deduction guards in TypeScript and SQL |
| [agent-motion-runtime](https://github.com/MarkLernReBar/agent-motion-runtime) | Motion-routed LangGraph middleware, prose-first gate, and algebraic capability gates |
| [durable-agent-kernel](https://github.com/MarkLernReBar/durable-agent-kernel) | Crash-resumable batch kernel with fencing tokens, canary circuit breakers, and redaction |
| [agent-bandit-policy](https://github.com/MarkLernReBar/agent-bandit-policy) | Stdlib contextual-bandit step selection, early-stop guardrails, and SQLite audit logs |
| [bb-change-gate](https://github.com/MarkLernReBar/bb-change-gate) | Zero-LLM flock SHA-256 cron change gate skipping idle wakes at $0 |
| [survive-cap](https://github.com/MarkLernReBar/survive-cap) | Pure-Python Kaplan-Meier survival curves preventing 2.4x multi-step queue overbooking |

Explore all 6 layers and the complete 50-repository architecture map on the [MarkLernReBar profile](https://github.com/MarkLernReBar).
<!-- PORTFOLIO_STACK_END -->
