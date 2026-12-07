"""Behavioral tests for the DeepFleet Python deepagents worker."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any

import pytest
from deepfleet_worker import app as app_mod
from deepfleet_worker import builder, models, streaming, tools
from fastapi.testclient import TestClient


def _invoke_tool(tool_fn: Any, **kwargs: Any) -> str:
    """Call a tool whether decorated by langchain_core @tool or plain function."""
    if hasattr(tool_fn, "invoke"):
        return str(tool_fn.invoke(kwargs))
    return str(tool_fn(**kwargs))


def _parse_sse(body: str) -> list[tuple[str, dict[str, Any]]]:
    events: list[tuple[str, dict[str, Any]]] = []
    for block in body.strip().split("\n\n"):
        if not block.strip():
            continue
        event_name = "message"
        data_lines: list[str] = []
        for line in block.splitlines():
            if line.startswith("event:"):
                event_name = line.split(":", 1)[1].strip()
            elif line.startswith("data:"):
                data_lines.append(line.split(":", 1)[1].strip())
        if data_lines:
            events.append((event_name, json.loads("".join(data_lines))))
    return events


class _FakeAgent:
    """Minimal LangGraph-compatible async event source for offline testing."""

    def __init__(self, events: list[dict[str, Any]], fail_after: int | None = None) -> None:
        self._events = events
        self._fail_after = fail_after
        self.received_inputs: list[dict[str, Any]] = []

    async def astream_events(self, inputs: dict[str, Any], version: str = "v2"):
        assert version == "v2"
        self.received_inputs.append(inputs)
        for idx, ev in enumerate(self._events):
            if self._fail_after is not None and idx >= self._fail_after:
                raise RuntimeError("simulated runtime failure")
            yield ev


def test_agent_spec_from_json_gates_memory_by_harness_flag() -> None:
    enabled = builder.AgentSpec.from_json(
        {
            "name": "Analyst",
            "model": "anthropic:claude-sonnet-4-6",
            "system_prompt": "Analyze carefully.",
            "tools": ["calculator", "run_query"],
            "approval_tools": ["send_email"],
            "subagents": [
                {
                    "name": "researcher",
                    "description": "Searches docs",
                    "prompt": "Find primary sources.",
                    "tools": ["calculator"],
                }
            ],
            "harness": {"memory": True, "planning": True},
            "memory_content": "Always cite dates.",
            "memory_approval_required": False,
        }
    )
    assert enabled.memory_content == "Always cite dates."
    assert enabled.memory_approval_required is False
    assert len(enabled.subagents) == 1
    assert enabled.subagents[0].name == "researcher"

    disabled = builder.AgentSpec.from_json(
        {
            "name": "Stateless",
            "model": "openai:gpt-5",
            "harness": {"memory": False},
            "memory_content": "Should not load",
        }
    )
    assert disabled.memory_content == ""


def test_build_agent_wires_memory_subagents_and_interrupts(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, Any] = {}

    def fake_create_deep_agent(**kwargs: Any) -> dict[str, Any]:
        captured.update(kwargs)
        return {"compiled": True}

    monkeypatch.setattr(builder, "create_deep_agent", fake_create_deep_agent)

    spec = builder.AgentSpec.from_json(
        {
            "name": "Ops Assistant",
            "model": "openai:gpt-5",
            "system_prompt": "Handle ops tasks.",
            "tools": ["calculator", "send_email", "nonexistent_slug"],
            "approval_tools": ["send_email"],
            "subagents": [
                {
                    "name": "auditor",
                    "description": "Reviews SQL queries",
                    "prompt": "Check read-only safety.",
                    "model": "anthropic:claude-haiku-4-5",
                    "tools": ["run_query"],
                }
            ],
            "harness": {"memory": True},
            "memory_content": "Prefer UTC timestamps.",
            "memory_approval_required": True,
        }
    )

    result = builder.build_agent(spec)
    assert result == {"compiled": True}
    assert captured["model"] == "openai:gpt-5"
    assert "## Agent memory (AGENTS.md)" in captured["system_prompt"]
    assert "Prefer UTC timestamps." in captured["system_prompt"]
    assert len(captured["tools"]) == 2
    assert captured["interrupt_on"] == {"send_email": True, "write_file": True}
    assert captured["subagents"][0]["name"] == "auditor"
    assert captured["subagents"][0]["model"] == "anthropic:claude-haiku-4-5"
    assert len(captured["subagents"][0]["tools"]) == 1


def test_build_agent_retries_without_interrupt_on_type_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict[str, Any]] = []

    def legacy_create_deep_agent(**kwargs: Any) -> str:
        calls.append(dict(kwargs))
        if "interrupt_on" in kwargs:
            raise TypeError("unexpected keyword argument 'interrupt_on'")
        return "legacy-agent"

    monkeypatch.setattr(builder, "create_deep_agent", legacy_create_deep_agent)
    spec = builder.AgentSpec(
        name="Legacy",
        model="openai:gpt-5",
        approval_tools=["run_shell"],
    )

    assert builder.build_agent(spec) == "legacy-agent"
    assert len(calls) == 2
    assert "interrupt_on" in calls[0]
    assert "interrupt_on" not in calls[1]


def test_build_agent_raises_when_deepagents_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(builder, "create_deep_agent", None)
    spec = builder.AgentSpec(name="Offline", model="openai:gpt-5")
    with pytest.raises(RuntimeError, match="deepagents is not installed"):
        builder.build_agent(spec)


def test_resolve_model_defaults_and_provider_stripping(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DEEPFLEET_OPENAI_BASE_URL", raising=False)
    assert models.strip_provider("anthropic:claude-sonnet-4-6") == "claude-sonnet-4-6"
    assert models.strip_provider("gpt-5") == "gpt-5"
    assert models.resolve_model("google_genai:gemini-3.1-pro-preview") == (
        "google_genai:gemini-3.1-pro-preview"
    )


def test_stream_agent_events_maps_all_five_step_types() -> None:
    command_like = SimpleNamespace(
        update={"messages": [SimpleNamespace(content="Subagent finished research")]}
    )
    fake_events = [
        {
            "event": "on_tool_start",
            "name": "write_todos",
            "run_id": "r1",
            "data": {"input": {"todos": ["Gather facts", "Compute total"]}},
        },
        {
            "event": "on_tool_start",
            "name": "Task",
            "run_id": "r2",
            "data": {"input": {"subagent_type": "web-researcher", "description": "Find revenue"}},
        },
        {
            "event": "on_tool_end",
            "name": "Task",
            "run_id": "r2",
            "data": {"output": command_like},
        },
        {
            "event": "on_tool_start",
            "name": "calculator",
            "run_id": "r3",
            "data": {"input": {"expression": "6 * 7"}},
        },
        {
            "event": "on_tool_end",
            "name": "calculator",
            "run_id": "r3",
            "data": {"output": SimpleNamespace(content="42")},
        },
        {
            "event": "on_chat_model_end",
            "name": "ChatModel",
            "run_id": "r4",
            "data": {
                "output": SimpleNamespace(
                    content=[{"type": "text", "text": "The final answer is 42."}]
                )
            },
        },
    ]

    agent = _FakeAgent(fake_events)

    async def collect() -> list[dict[str, Any]]:
        return [step async for step in streaming.stream_agent_events(agent, "Compute total")]

    steps = asyncio.run(collect())
    assert [s["type"] for s in steps] == [
        "plan",
        "subagent",
        "subagent",
        "tool_call",
        "tool_result",
        "message",
    ]
    assert steps[0]["content"]["raw"] == ["Gather facts", "Compute total"]
    assert steps[1]["content"]["name"] == "web-researcher"
    assert steps[2]["content"]["result"] == "Subagent finished research"
    assert steps[3]["content"] == {"tool": "calculator", "args": {"expression": "6 * 7"}}
    assert steps[4]["content"] == {"tool": "calculator", "result": "42"}
    assert steps[5]["final"] is True
    assert steps[5]["content"]["message"] == "The final answer is 42."
    assert agent.received_inputs == [{"messages": [{"role": "user", "content": "Compute total"}]}]


def test_stream_agent_events_truncates_large_tool_outputs() -> None:
    huge = "x" * 9000
    agent = _FakeAgent(
        [
            {"event": "on_tool_start", "name": "http_fetch", "run_id": "r1", "data": {"input": {}}},
            {
                "event": "on_tool_end",
                "name": "http_fetch",
                "run_id": "r1",
                "data": {"output": huge},
            },
        ]
    )

    async def collect() -> list[dict[str, Any]]:
        return [step async for step in streaming.stream_agent_events(agent, "Fetch page")]

    steps = asyncio.run(collect())
    tool_result = next(s for s in steps if s["type"] == "tool_result")
    assert len(tool_result["content"]["result"]) == 6000


def test_calculator_evaluates_arithmetic_and_rejects_unsafe_input() -> None:
    assert _invoke_tool(tools.calculator, expression="(2 + 3) * 4 - 5") == "15"
    assert _invoke_tool(tools.calculator, expression="7 / 2") == "3.5"
    assert "unsupported characters" in _invoke_tool(
        tools.calculator, expression="__import__('os').system('id')"
    )
    assert "calculator error" in _invoke_tool(tools.calculator, expression="1 / 0")


def test_run_query_enforces_read_only_select() -> None:
    ok = _invoke_tool(tools.run_query, query="  SELECT id, name FROM agents LIMIT 5")
    assert "would execute (read-only)" in ok
    rejected = _invoke_tool(tools.run_query, query="DELETE FROM agents")
    assert "only SELECT statements are permitted" in rejected


def test_run_shell_respects_allow_flag(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DEEPFLEET_ALLOW_SHELL", raising=False)
    blocked = _invoke_tool(tools.run_shell, command="echo hello")
    assert "run_shell disabled" in blocked

    monkeypatch.setenv("DEEPFLEET_ALLOW_SHELL", "1")
    allowed = _invoke_tool(tools.run_shell, command="echo deepfleet-ok")
    assert "deepfleet-ok" in allowed


def test_send_email_and_resolve_tools() -> None:
    receipt = _invoke_tool(
        tools.send_email,
        to="ops@example.com",
        subject="Daily Digest",
        body="All fleets healthy.",
    )
    assert "ops@example.com" in receipt
    assert "Daily Digest" in receipt

    resolved = tools.resolve_tools(["calculator", "unknown_tool", "run_query"])
    assert len(resolved) == 2


def test_health_endpoint_reports_auth_and_deepagents_status(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DEEPFLEET_WORKER_TOKEN", "secret-token")
    monkeypatch.setattr(app_mod, "_deepagents_available", lambda: False)

    client = TestClient(app_mod.app)
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok", "deepagents": False, "auth": True}


def test_runs_stream_enforces_bearer_auth_and_availability(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DEEPFLEET_WORKER_TOKEN", "top-secret")
    monkeypatch.setattr(app_mod, "_deepagents_available", lambda: False)
    client = TestClient(app_mod.app)
    payload = {"run_id": 7, "model": "openai:gpt-5", "input": "ping"}

    missing = client.post("/v1/runs/stream", json=payload)
    assert missing.status_code == 401

    wrong = client.post(
        "/v1/runs/stream",
        json=payload,
        headers={"Authorization": "Bearer wrong-secret"},
    )
    assert wrong.status_code == 401

    unavailable = client.post(
        "/v1/runs/stream",
        json=payload,
        headers={"Authorization": "Bearer top-secret"},
    )
    assert unavailable.status_code == 503


def test_runs_stream_emits_sse_steps_and_done(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DEEPFLEET_WORKER_TOKEN", raising=False)
    monkeypatch.setattr(app_mod, "_deepagents_available", lambda: True)

    fake_agent = _FakeAgent(
        [
            {
                "event": "on_tool_start",
                "name": "calculator",
                "run_id": "t1",
                "data": {"input": {"expression": "10 + 5"}},
            },
            {
                "event": "on_tool_end",
                "name": "calculator",
                "run_id": "t1",
                "data": {"output": "15"},
            },
            {
                "event": "on_chat_model_end",
                "name": "ChatModel",
                "run_id": "t2",
                "data": {"output": SimpleNamespace(content="Result is 15.")},
            },
        ]
    )
    captured_specs: list[builder.AgentSpec] = []

    def fake_build(spec: builder.AgentSpec) -> _FakeAgent:
        captured_specs.append(spec)
        return fake_agent

    monkeypatch.setattr(app_mod, "build_agent", fake_build)
    client = TestClient(app_mod.app)
    resp = client.post(
        "/v1/runs/stream",
        json={
            "run_id": 101,
            "name": "Finance Bot",
            "model": "anthropic:claude-sonnet-4-6",
            "tools": ["calculator"],
            "harness": {"memory": True},
            "memory_content": "Round to 2 decimals.",
            "input": "Add 10 and 5",
        },
    )

    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/event-stream")
    events = _parse_sse(resp.text)
    assert [name for name, _ in events] == ["run", "step", "step", "done"]
    assert events[0][1]["runId"] == 101
    assert events[1][1]["type"] == "tool_call"
    assert events[2][1]["type"] == "tool_result"
    assert events[3][1]["status"] == "succeeded"
    assert events[3][1]["output"] == "Result is 15."
    assert captured_specs[0].memory_content == "Round to 2 decimals."


def test_runs_stream_emits_error_event_when_agent_crashes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("DEEPFLEET_WORKER_TOKEN", raising=False)
    monkeypatch.setattr(app_mod, "_deepagents_available", lambda: True)

    crashing_agent = _FakeAgent(
        [{"event": "on_tool_start", "name": "calculator", "run_id": "t1", "data": {"input": {}}}],
        fail_after=0,
    )
    monkeypatch.setattr(app_mod, "build_agent", lambda _spec: crashing_agent)

    client = TestClient(app_mod.app)
    resp = client.post(
        "/v1/runs/stream",
        json={"run_id": 202, "model": "openai:gpt-5", "input": "Trigger failure"},
    )
    assert resp.status_code == 200
    events = _parse_sse(resp.text)
    assert [name for name, _ in events] == ["run", "error"]
    assert events[1][1]["status"] == "failed"
    assert "simulated runtime failure" in events[1][1]["error"]
