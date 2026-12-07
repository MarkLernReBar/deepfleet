import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  BUILTIN_TOOLS,
  CREDENTIAL_PROVIDERS,
  FIRST_PARTY_INTEGRATION_TOOLS,
  HARNESS_DEFAULTS,
  MODEL_PROVIDERS,
  MODELS_BY_PROVIDER,
  SHARE_ROLES,
  STEP_TYPES,
  estimateCostMicroUsd,
} from "../shared/catalog";
import { AGENT_TEMPLATES, getAgentTemplate } from "../shared/agentTemplates";
import { runAgentStream, type StreamEvent } from "../client/src/lib/runStream";
import { executeRunViaWorker, workerHealthy } from "./workerBridge";
import { ENV } from "./_core/env";

vi.mock("./db", () => ({
  createRunStep: vi.fn(),
  getAgent: vi.fn(),
  getAgentTools: vi.fn(),
  getCustomModelByModelId: vi.fn(),
  getRun: vi.fn(),
  getSubagents: vi.fn(),
  updateRun: vi.fn(),
}));

import {
  createRunStep,
  getAgent,
  getAgentTools,
  getRun,
  getSubagents,
  updateRun,
} from "./db";

function sseStream(chunks: string[]): ReadableStream<Uint8Array> {
  const encoder = new TextEncoder();
  return new ReadableStream({
    start(controller) {
      for (const chunk of chunks) {
        controller.enqueue(encoder.encode(chunk));
      }
      controller.close();
    },
  });
}

describe("shared catalog and starter templates", () => {
  it("estimates cost in micro-USD for known and fallback models", () => {
    expect(estimateCostMicroUsd("gpt-5", 1000)).toBe(8000);
    expect(estimateCostMicroUsd("claude-sonnet-4-6", 500)).toBe(3000);
    expect(estimateCostMicroUsd("unknown-custom-model", 1000)).toBe(5000);
    expect(estimateCostMicroUsd("gpt-5", 0)).toBe(0);
  });

  it("exposes unique builtin and first-party tool slugs with approval gates on mutating tools", () => {
    const allTools = [...BUILTIN_TOOLS, ...FIRST_PARTY_INTEGRATION_TOOLS];
    const slugs = allTools.map((t) => t.slug);
    expect(new Set(slugs).size).toBe(slugs.length);

    const bySlug = new Map(allTools.map((t) => [t.slug, t]));
    expect(bySlug.get("run_shell")?.requiresApproval).toBe(true);
    expect(bySlug.get("send_email")?.requiresApproval).toBe(true);
    expect(bySlug.get("write_file")?.requiresApproval).toBe(true);
    expect(bySlug.get("calculator")?.requiresApproval).toBe(false);
    expect(bySlug.get("run_query")?.requiresApproval).toBe(false);
  });

  it("keeps starter templates aligned with built-in tools and model providers", () => {
    const knownToolSlugs = new Set(BUILTIN_TOOLS.map((t) => t.slug));
    const knownProviders = new Set(MODEL_PROVIDERS.map((p) => p.id));

    expect(AGENT_TEMPLATES.length).toBeGreaterThanOrEqual(4);
    for (const template of AGENT_TEMPLATES) {
      expect(getAgentTemplate(template.id)?.name).toBe(template.name);
      expect(knownProviders.has(template.modelProvider as never)).toBe(true);
      for (const slug of template.toolSlugs) {
        expect(knownToolSlugs.has(slug)).toBe(true);
      }
    }
    expect(getAgentTemplate("missing-template")).toBeUndefined();
  });

  it("maintains expected constants for harness defaults, roles, providers, and step types", () => {
    expect(STEP_TYPES).toEqual(["plan", "tool_call", "tool_result", "subagent", "message"]);
    expect(SHARE_ROLES).toEqual(["viewer", "can-run", "can-edit", "can-clone", "owner"]);
    expect(HARNESS_DEFAULTS.planning).toBe(true);
    expect(CREDENTIAL_PROVIDERS.length).toBeGreaterThanOrEqual(8);
    expect(MODELS_BY_PROVIDER.anthropic.length).toBeGreaterThan(0);
  });
});

describe("client runAgentStream SSE parser", () => {
  const originalFetch = globalThis.fetch;

  afterEach(() => {
    globalThis.fetch = originalFetch;
  });

  it("resolves with the run id and forwards chunked SSE events in order", async () => {
    const received: StreamEvent[] = [];
    const payload = [
      'data: {"event":"run","data":{"id":77,"status":"running"}}\n\n',
      'data: {"event":"step","data":{"id":1,"idx":0,"type":"plan","name":"Plan","content":{"plan":"Step 1"},"status":"done"}}',
      '\n\ndata: {"event":"done","data":{"status":"succeeded","output":"All set"}}\n\n',
    ];
    globalThis.fetch = vi.fn().mockResolvedValue(
      new Response(sseStream(payload), {
        status: 200,
        headers: { "Content-Type": "text/event-stream" },
      })
    );

    const runId = await runAgentStream(12, "Check fleet", (evt) => received.push(evt));
    await vi.waitFor(() => expect(received).toHaveLength(3));

    expect(runId).toBe(77);
    expect(received.map((e) => e.event)).toEqual(["run", "step", "done"]);
  });

  it("rejects with server text when HTTP response is not ok", async () => {
    globalThis.fetch = vi.fn().mockResolvedValue(new Response("Unauthorized", { status: 401 }));
    await expect(runAgentStream(12, "Check fleet", () => {})).rejects.toThrow("Unauthorized");
  });

  it("rejects when stream terminates before emitting a run event", async () => {
    globalThis.fetch = vi.fn().mockResolvedValue(
      new Response(sseStream(['data: {"event":"done","data":{"status":"succeeded","output":"ok"}}\n\n']), {
        status: 200,
      })
    );
    await expect(runAgentStream(12, "Check fleet", () => {})).rejects.toThrow(
      "Stream ended before run id was received"
    );
  });
});

describe("workerBridge health and SSE execution", () => {
  const originalFetch = globalThis.fetch;
  const originalUrl = ENV.workerUrl;
  const originalToken = ENV.workerToken;

  beforeEach(() => {
    vi.clearAllMocks();
    ENV.workerUrl = "http://worker.local:8787";
    ENV.workerToken = "bridge-token";
  });

  afterEach(() => {
    globalThis.fetch = originalFetch;
    ENV.workerUrl = originalUrl;
    ENV.workerToken = originalToken;
  });

  it("returns true from workerHealthy only when status is ok and deepagents is true", async () => {
    globalThis.fetch = vi.fn().mockResolvedValueOnce(
      new Response(JSON.stringify({ status: "ok", deepagents: true }), { status: 200 })
    );
    expect(await workerHealthy()).toBe(true);

    globalThis.fetch = vi.fn().mockResolvedValueOnce(
      new Response(JSON.stringify({ status: "ok", deepagents: false }), { status: 200 })
    );
    expect(await workerHealthy()).toBe(false);
  });

  it("persists streamed worker steps, langsmith run id, usage, and final done event", async () => {
    vi.mocked(getRun).mockResolvedValue({
      id: 99,
      agentId: 42,
      input: "Summarize active alerts",
    } as never);
    vi.mocked(getAgent).mockResolvedValue({
      id: 42,
      name: "Ops Bot",
      modelProvider: "anthropic",
      model: "claude-sonnet-4-6",
      systemPrompt: "Be concise.",
      harness: { planning: true, memory: false },
      skills: [],
    } as never);
    vi.mocked(getAgentTools).mockResolvedValue([] as never);
    vi.mocked(getSubagents).mockResolvedValue([] as never);
    let stepSeq = 1;
    vi.mocked(createRunStep).mockImplementation(async (input) => ({
      id: stepSeq++,
      ...input,
    }) as never);
    vi.mocked(updateRun).mockResolvedValue(undefined as never);

    globalThis.fetch = vi.fn().mockResolvedValue(
      new Response(
        sseStream([
          'event: step\ndata: {"type":"tool_call","content":{"tool":"calculator","args":{"expression":"2+2"}}}\n\n',
          'event: step\ndata: {"type":"tool_result","content":{"tool":"calculator","result":"4"}}\n\n',
          'event: done\ndata: {"output":"Four alerts resolved.","langsmith_run_id":"ls-run-123"}\n\n',
        ]),
        { status: 200 }
      )
    );

    const emitted: Array<{ event: string; data: unknown }> = [];
    await executeRunViaWorker(99, (evt) => emitted.push(evt));

    expect(emitted.map((e) => e.event)).toEqual(["run", "step", "step", "step", "usage", "done"]);
    expect(createRunStep).toHaveBeenCalledTimes(3);
    expect(updateRun).toHaveBeenCalledWith(99, { langsmithRunId: "ls-run-123" });
    expect(updateRun).toHaveBeenLastCalledWith(
      99,
      expect.objectContaining({ status: "succeeded", output: "Four alerts resolved." })
    );
  });

  it("propagates worker SSE error events as thrown errors", async () => {
    vi.mocked(getRun).mockResolvedValue({ id: 100, agentId: 42, input: "fail" } as never);
    vi.mocked(getAgent).mockResolvedValue({
      id: 42,
      name: "Ops Bot",
      modelProvider: "openai",
      model: "gpt-5",
      systemPrompt: "",
      harness: {},
      skills: [],
    } as never);
    vi.mocked(getAgentTools).mockResolvedValue([] as never);
    vi.mocked(getSubagents).mockResolvedValue([] as never);
    vi.mocked(updateRun).mockResolvedValue(undefined as never);

    globalThis.fetch = vi.fn().mockResolvedValue(
      new Response(sseStream(['event: error\ndata: {"error":"provider quota exceeded"}\n\n']), {
        status: 200,
      })
    );

    await expect(executeRunViaWorker(100, () => {})).rejects.toThrow("provider quota exceeded");
  });
});
