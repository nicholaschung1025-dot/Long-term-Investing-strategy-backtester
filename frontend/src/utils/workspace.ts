import type { BacktestConfig, BenchmarkSpec, StrategyNode } from "../api/types";
import { createDefaultConfig } from "../api/client";

export const WORKSPACE_STORAGE_KEY = "folio-workspace-v1";

export function mergeConfigDefaults(raw: unknown): BacktestConfig {
  const defaults = createDefaultConfig();
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return defaults;
  const cfg = raw as Partial<BacktestConfig>;
  const merge = <T extends object>(base: T, value: unknown): T =>
    value && typeof value === "object" && !Array.isArray(value)
      ? { ...base, ...(value as T) }
      : base;
  const dca = merge(defaults.dca, cfg.dca);
  if (!Array.isArray(dca.drawdown_boost_tiers)) {
    dca.drawdown_boost_tiers = defaults.dca.drawdown_boost_tiers;
  }
  return {
    ...defaults,
    ...cfg,
    symbol_currencies:
      cfg.symbol_currencies && typeof cfg.symbol_currencies === "object"
        ? cfg.symbol_currencies
        : defaults.symbol_currencies,
    dca,
    withdrawal: merge(defaults.withdrawal, cfg.withdrawal),
    dividend: merge(defaults.dividend, cfg.dividend),
    friction: merge(defaults.friction, cfg.friction),
    rebalance: merge(defaults.rebalance, cfg.rebalance),
  };
}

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
    const benchmarks = parsed.benchmarks.map((item) => {
      if (
        item &&
        typeof item === "object" &&
        item.kind === "preset" &&
        item.value === "preset_60_40"
      ) {
        return { ...item, value: "classic-60-40" };
      }
      return item;
    });
    return {
      version: 1,
      strategyName: parsed.strategyName,
      selectedPresetId: typeof parsed.selectedPresetId === "string" ? parsed.selectedPresetId : "",
      tree: parsed.tree,
      config: mergeConfigDefaults(parsed.config),
      benchmarks,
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
    config = mergeConfigDefaults(obj.config);
  }
  return {
    name: typeof obj.name === "string" ? obj.name : "",
    tree: tree as StrategyNode,
    config,
  };
}
