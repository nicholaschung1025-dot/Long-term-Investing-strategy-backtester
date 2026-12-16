import type { BacktestConfig, BenchmarkSpec, StrategyNode } from "../api/types";

export const WORKSPACE_STORAGE_KEY = "folio-workspace-v1";

export interface PersistedWorkspace {
  version: 1;
  strategyName: string;
  selectedPresetId: string;
  tree: StrategyNode;
  config: BacktestConfig;
  benchmarks: BenchmarkSpec[];
  offlineOnly: boolean;
}

const NODE_TYPES = ["asset", "weight", "if_else", "filter_rank"];

export function loadWorkspaceState(): PersistedWorkspace | null {
  try {
    const raw = window.localStorage.getItem(WORKSPACE_STORAGE_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as Partial<PersistedWorkspace> | null;
    if (
      !parsed ||
      parsed.version !== 1 ||
      typeof parsed.strategyName !== "string" ||
      !parsed.strategyName ||
      typeof parsed.tree !== "object" ||
      parsed.tree === null ||
      typeof (parsed.tree as { type?: unknown }).type !== "string" ||
      typeof parsed.config !== "object" ||
      parsed.config === null ||
      !Array.isArray(parsed.benchmarks)
    ) {
      return null;
    }
    return {
      version: 1,
      strategyName: parsed.strategyName,
      selectedPresetId: typeof parsed.selectedPresetId === "string" ? parsed.selectedPresetId : "",
      tree: parsed.tree,
      config: parsed.config,
      benchmarks: parsed.benchmarks,
      offlineOnly: parsed.offlineOnly === true,
    };
  } catch {
    return null;
  }
}

export function saveWorkspaceState(state: PersistedWorkspace): void {
  try {
    window.localStorage.setItem(WORKSPACE_STORAGE_KEY, JSON.stringify(state));
  } catch {
    // storage unavailable or quota exceeded - nothing safe to do
  }
}

export function serializeStrategyJson(name: string, tree: StrategyNode, config: BacktestConfig): string {
  return JSON.stringify({ schema_version: "v1", name, tree, config }, null, 2);
}

export function parseStrategyJson(raw: string): { name: string; tree: StrategyNode; config?: BacktestConfig } {
  let parsed: unknown;
  try {
    parsed = JSON.parse(raw);
  } catch {
    throw new Error("Invalid strategy JSON: input is not parseable.");
  }
  if (typeof parsed !== "object" || parsed === null || Array.isArray(parsed)) {
    throw new Error("Invalid strategy JSON: top-level value must be an object.");
  }
  const obj = parsed as Record<string, unknown>;
  const tree = obj.tree;
  if (typeof tree !== "object" || tree === null || Array.isArray(tree)) {
    throw new Error("Invalid strategy JSON: 'tree' must be an object.");
  }
  const type = (tree as { type?: unknown }).type;
  if (typeof type !== "string" || !(NODE_TYPES as string[]).includes(type)) {
    throw new Error(`Invalid strategy JSON: tree node type must be one of ${NODE_TYPES.join(", ")}.`);
  }
  let config: BacktestConfig | undefined;
  if (obj.config !== undefined) {
    if (typeof obj.config !== "object" || obj.config === null || Array.isArray(obj.config)) {
      throw new Error("Invalid strategy JSON: 'config' must be an object.");
    }
    config = obj.config as BacktestConfig;
  }
  return {
    name: typeof obj.name === "string" ? obj.name : "",
    tree: tree as StrategyNode,
    config,
  };
}
