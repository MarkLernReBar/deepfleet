/**
 * Offline DeepFleet TypeScript demo.
 * Runs with zero API keys and no database: exports a create_deep_agent() script
 * from a starter template and computes model token cost estimates.
 */
import { AGENT_TEMPLATES } from "../shared/agentTemplates";
import { estimateCostMicroUsd, toProviderModelString, type ModelProvider } from "../shared/catalog";
import { generateAgentCode } from "../server/codeExport";
import type { Agent, Subagent } from "../drizzle/schema";

const template = AGENT_TEMPLATES[1]; // Research Analyst
const syntheticAgent = {
  id: 1,
  fleetId: 1,
  name: template.name,
  description: template.description,
  identityType: template.identityType,
  modelProvider: template.modelProvider,
  model: template.model,
  systemPrompt: template.systemPrompt,
  status: "active",
  harness: template.harness,
  skills: template.skills,
  memoryContent: null,
  memoryApprovalRequired: true,
  credentialId: null,
  createdBy: 1,
  createdAt: new Date(),
  updatedAt: new Date(),
} as unknown as Agent;

const subagents = template.subagents.map((s, idx) => ({
  id: idx + 1,
  agentId: 1,
  name: s.name,
  description: s.description,
  prompt: s.prompt,
  model: s.model ?? null,
  tools: s.tools ?? [],
  createdAt: new Date(),
})) as unknown as Subagent[];

const providerModel = toProviderModelString(
  template.modelProvider as ModelProvider,
  template.model
);
const costMicroUsd = estimateCostMicroUsd(template.model, 2500);
const exported = generateAgentCode(
  syntheticAgent,
  template.toolSlugs.map((slug) => ({ slug, type: "builtin" as const })),
  subagents
);

console.log(`DeepFleet offline demo: ${template.name} (${providerModel})`);
console.log(`Estimated cost for 2,500 tokens: $${(costMicroUsd / 1_000_000).toFixed(4)}`);
console.log(`Generated create_deep_agent() script (${exported.split("\n").length} lines):`);
console.log(exported);
