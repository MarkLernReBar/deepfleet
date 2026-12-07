#!/usr/bin/env python3
"""Offline demonstration of the DeepFleet worker contract.

Runs with zero API keys and no external network calls. Builds an AgentSpec,
executes safe built-in tools, and streams normalized DeepFleet SSE step events
through the same mapping layer used by POST /v1/runs/stream.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

WORKER_DIR = Path(__file__).resolve().parent
if str(WORKER_DIR) not in sys.path:
    sys.path.insert(0, str(WORKER_DIR))

from deepfleet_worker import builder, streaming, tools


class OfflineDemoAgent:
    """Deterministic LangGraph-shaped stream source for offline verification."""

    async def astream_events(self, inputs: dict[str, Any], version: str = "v2"):
        _ = (inputs, version)
        calc_fn = getattr(tools.calculator, "func", tools.calculator)
        sql_fn = getattr(tools.run_query, "func", tools.run_query)
        calc_out = calc_fn("(120 * 3) + 40")
        sql_out = sql_fn("SELECT fleet_id, COUNT(*) FROM agents GROUP BY fleet_id")
        events = [
            {
                "event": "on_tool_start",
                "name": "write_todos",
                "run_id": "demo-1",
                "data": {"input": {"todos": ["Calculate budget", "Inspect active agents"]}},
            },
            {
                "event": "on_tool_start",
                "name": "calculator",
                "run_id": "demo-2",
                "data": {"input": {"expression": "(120 * 3) + 40"}},
            },
            {
                "event": "on_tool_end",
                "name": "calculator",
                "run_id": "demo-2",
                "data": {"output": SimpleNamespace(content=calc_out)},
            },
            {
                "event": "on_tool_start",
                "name": "run_query",
                "run_id": "demo-3",
                "data": {"input": {"query": "SELECT fleet_id, COUNT(*) FROM agents GROUP BY fleet_id"}},
            },
            {
                "event": "on_tool_end",
                "name": "run_query",
                "run_id": "demo-3",
                "data": {"output": SimpleNamespace(content=sql_out)},
            },
            {
                "event": "on_chat_model_end",
                "name": "OfflineChatModel",
                "run_id": "demo-4",
                "data": {
                    "output": SimpleNamespace(
                        content=f"Monthly budget is ${calc_out}. Read-only SQL preview succeeded."
                    )
                },
            },
        ]
        for event in events:
            yield event


async def main() -> None:
    spec = builder.AgentSpec.from_json(
        {
            "name": "Fleet Ops Analyst",
            "model": "anthropic:claude-sonnet-4-6",
            "system_prompt": "Report fleet health and cost budgets concisely.",
            "tools": ["calculator", "run_query", "send_email"],
            "approval_tools": ["send_email"],
            "harness": {"planning": True, "memory": True},
            "memory_content": "Report currency in USD.",
            "memory_approval_required": True,
        }
    )
    resolved = tools.resolve_tools(spec.tools)
    print(f"DeepFleet offline worker demo: {spec.name} ({spec.model})")
    print(f"Resolved tools: {len(resolved)} | Approval-gated: {', '.join(spec.approval_tools)}")

    steps: list[dict[str, Any]] = []
    async for step in streaming.stream_agent_events(OfflineDemoAgent(), "Summarize fleet budget"):
        steps.append(step)
        print(json.dumps(step, ensure_ascii=True))

    print(f"Completed offline run with {len(steps)} normalized step events.")


if __name__ == "__main__":
    asyncio.run(main())
