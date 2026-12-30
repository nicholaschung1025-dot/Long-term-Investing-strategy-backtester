import { afterEach, describe, expect, it, vi } from "vitest";
import type { BacktestConfig, StrategyNode } from "../../api/types";
import { cleanBacktestConfig, createDefaultConfig } from "../../api/client";
import {
  WORKSPACE_STORAGE_KEY,
  loadWorkspaceState,
  parseStrategyJson,
  saveWorkspaceState,
  serializeStrategyJson,
} from "../workspace";

interface FakeStorage {
  getItem: (key: string) => string | null;
  setItem: (key: string, value: string) => void;
  removeItem: (key: string) => void;
  clear: () => void;
}

function stubWindowLocalStorage(): { store: Map<string, string> } {
  const store = new Map<string, string>();
  const storage: FakeStorage = {
    getItem: (key) => (store.has(key) ? store.get(key)! : null),
    setItem: (key, value) => void store.set(key, String(value)),
    removeItem: (key) => void store.delete(key),
    clear: () => void store.clear(),
  };
  vi.stubGlobal("window", { localStorage: storage });
  return { store };
}

afterEach(() => {
  vi.unstubAllGlobals();
});

const sampleTree: StrategyNode = {
  id: "if_1",
  type: "if_else",
  combinator: "AND",
  conditions: [
    {
      left: { kind: "indicator", symbol: "SPY", indicator: "sma", window: 200 },
      operator: ">",
      right: { kind: "indicator", symbol: "SPY", indicator: "price", window: null },
    },
  ],
  then_branch: { id: "a1", type: "asset", symbol: "SPY" },
  else_branch: { id: "a2", type: "asset", symbol: "IEF" },
};

const sampleConfig: BacktestConfig = createDefaultConfig();

describe("workspace persistence (localStorage)", () => {
  it("round-trips saveWorkspaceState through loadWorkspaceState", () => {
    const { store } = stubWindowLocalStorage();
    const state = {
      version: 1 as const,
      strategyName: "Dual Momentum",
      selectedPresetId: "preset-1",
      tree: sampleTree,
      config: sampleConfig,
      benchmarks: [{ kind: "ticker" as const, value: "SPY", label: "SPY" }],
      offlineOnly: true,
    };
    saveWorkspaceState(state);
    expect(store.get(WORKSPACE_STORAGE_KEY)).toBeTruthy();
    expect(loadWorkspaceState()).toEqual(state);
  });

  it("returns null when storage is empty", () => {
    stubWindowLocalStorage();
    expect(loadWorkspaceState()).toBeNull();
  });

  it("returns null safely on corrupt JSON", () => {
    stubWindowLocalStorage().store.set(WORKSPACE_STORAGE_KEY, "{not valid json");
    expect(loadWorkspaceState()).toBeNull();
  });

  it("returns null on invalid version", () => {
    const state = {
      version: 1 as const,
      strategyName: "x",
      tree: sampleTree,
      config: sampleConfig,
      benchmarks: [],
    };
    stubWindowLocalStorage().store.set(WORKSPACE_STORAGE_KEY, JSON.stringify({ ...state, version: 2 }));
    expect(loadWorkspaceState()).toBeNull();
  });

  it("returns null when tree is missing", () => {
    stubWindowLocalStorage().store.set(
      WORKSPACE_STORAGE_KEY,
      JSON.stringify({ version: 1, strategyName: "x", config: sampleConfig, benchmarks: [] }),
    );
    expect(loadWorkspaceState()).toBeNull();
  });

  it("migrates legacy preset_60_40 benchmark values", () => {
    const { store } = stubWindowLocalStorage();
    store.set(
      WORKSPACE_STORAGE_KEY,
      JSON.stringify({
        version: 1,
        strategyName: "Legacy",
        selectedPresetId: "",
        tree: sampleTree,
        config: sampleConfig,
        benchmarks: [{ kind: "preset", value: "preset_60_40", label: "60/40" }],
        offlineOnly: false,
      }),
    );
    const loaded = loadWorkspaceState();
    expect(loaded?.benchmarks).toEqual([
      { kind: "preset", value: "classic-60-40", label: "60/40" },
    ]);
  });

  it("merges missing legacy config fields with defaults", () => {
    const { store } = stubWindowLocalStorage();
    store.set(
      WORKSPACE_STORAGE_KEY,
      JSON.stringify({
        version: 1,
        strategyName: "Old Config",
        selectedPresetId: "",
        tree: sampleTree,
        config: { start_date: "2020-01-01", end_date: "2024-12-31" },
        benchmarks: [],
        offlineOnly: false,
      }),
    );
    const loaded = loadWorkspaceState();
    expect(loaded?.config.initial_capital).toBe(sampleConfig.initial_capital);
    expect(loaded?.config.dca.drawdown_boost_tiers).toEqual([]);
    expect(loaded?.config.friction.slippage_bps).toBe(sampleConfig.friction.slippage_bps);
  });
});

describe("request-ready default config", () => {
  it("always produces concrete ISO start/end dates", () => {
    const cfg = createDefaultConfig();
    expect(cfg.end_date).toMatch(/^\d{4}-\d{2}-\d{2}$/);
    const cleaned = cleanBacktestConfig({ ...cfg, start_date: null, end_date: null });
    expect(cleaned.start_date).toMatch(/^\d{4}-\d{2}-\d{2}$/);
    expect(cleaned.end_date).toMatch(/^\d{4}-\d{2}-\d{2}$/);
  });

  it("cleanBacktestConfig and createDefaultConfig share identical defaults on partial input", () => {
    const defaults = createDefaultConfig();
    const cleaned = cleanBacktestConfig({} as BacktestConfig);
    expect(cleaned).toEqual(defaults);
  });
});

describe("strategy JSON export/import round-trip", () => {
  it("serializeStrategyJson + parseStrategyJson preserves name, tree, and config", () => {
    const raw = serializeStrategyJson("Dual Momentum", sampleTree, sampleConfig);
    const parsed = parseStrategyJson(raw);
    expect(parsed.name).toBe("Dual Momentum");
    expect(parsed.tree).toEqual(sampleTree);
    expect(parsed.config).toEqual(sampleConfig);
  });

  it("parseStrategyJson allows missing config and returns undefined for it", () => {
    const parsed = parseStrategyJson(JSON.stringify({ name: "Bare", tree: { type: "asset", symbol: "SPY" } }));
    expect(parsed.name).toBe("Bare");
    expect(parsed.config).toBeUndefined();
  });

  it("throws a clear Error on invalid JSON", () => {
    expect(() => parseStrategyJson("{nope")).toThrowError(/not parseable/);
  });

  it("throws on missing or non-object tree", () => {
    expect(() => parseStrategyJson(JSON.stringify({ name: "x" }))).toThrowError(/'tree' must be an object/);
    expect(() => parseStrategyJson(JSON.stringify({ tree: "asset" }))).toThrowError(/'tree' must be an object/);
  });

  it("throws on invalid tree.type", () => {
    const raw = JSON.stringify({ name: "x", tree: { type: "banana", symbol: "SPY" } });
    expect(() => parseStrategyJson(raw)).toThrowError(/tree node type must be one of/);
  });
});
