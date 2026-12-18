import { afterEach, describe, expect, it, vi } from "vitest";
import type {
  AssetNode,
  BacktestConfig,
  Condition,
  FilterRankNode,
  IfElseNode,
  IndicatorKind,
  Operand,
  StrategyNode,
  WeightNode,
} from "../../api/types";
import { createDefaultConfig } from "../../api/client";
import {
  collectNodeErrors,
  estimateOperandWarmupDays,
  estimateTreeWarmupDays,
  formatShortValidationError,
} from "../../components/StrategyTreeEditor";
import {
  WORKSPACE_STORAGE_KEY,
  loadWorkspaceState,
  parseStrategyJson,
  saveWorkspaceState,
} from "../workspace";

/* ─────────────────── helpers ─────────────────── */

const asset = (symbol: string): AssetNode => ({ type: "asset", symbol });

const ind = (indicator: IndicatorKind, window: number | null = null, timeframe?: "daily" | "weekly"): Operand => ({
  kind: "indicator",
  symbol: "SPY",
  indicator,
  window,
  ...(timeframe ? { timeframe } : {}),
});

const macro = (window: number | null): Operand => ({ kind: "macro", series: "CPI_YOY", window });

const constant = (value: number): Operand => ({ kind: "constant", value });

function ifElseWarmup(left: Operand, right: Operand): number {
  const conditions: Condition[] = [{ left, operator: ">", right }];
  const node: IfElseNode = {
    type: "if_else",
    combinator: "AND",
    conditions,
    then_branch: asset("SPY"),
    else_branch: asset("IEF"),
  };
  return estimateTreeWarmupDays(node);
}

const weight = (method: WeightNode["method"], lookback_days: number | undefined, children: StrategyNode[]): WeightNode => ({
  type: "weight",
  method,
  lookback_days,
  children,
});

const filterRank = (
  window: number,
  weight_method: FilterRankNode["weight_method"],
  vol_lookback_days: number | undefined,
): FilterRankNode => ({
  type: "filter_rank",
  metric: "cum_return",
  window,
  select: "top",
  count: 1,
  weight_method,
  vol_lookback_days,
  candidates: [asset("SPY"), asset("QQQ")],
});

/* ─────────────────── estimateTreeWarmupDays ─────────────────── */

describe("estimateTreeWarmupDays - leaf and weight nodes", () => {
  it("returns 0 for a leaf AssetNode", () => {
    expect(estimateTreeWarmupDays(asset("SPY"))).toBe(0);
  });

  it("WeightNode with method 'equal' ignores lookback_days", () => {
    expect(estimateTreeWarmupDays(weight("equal", 60, [asset("SPY"), asset("AGG")]))).toBe(0);
  });

  it("WeightNode with method 'specified' ignores lookback_days", () => {
    expect(estimateTreeWarmupDays(weight("specified", 100, [asset("SPY")]))).toBe(0);
  });

  it("WeightNode with method 'inverse_vol' uses its own lookback_days plus one", () => {
    expect(estimateTreeWarmupDays(weight("inverse_vol", 40, [asset("SPY")]))).toBe(41);
  });

  it("WeightNode 'inverse_vol' takes max of its lookback and child warmups", () => {
    const childWt = weight("inverse_vol", 50, [asset("QQQ")]);
    expect(estimateTreeWarmupDays(weight("inverse_vol", 40, [childWt, asset("AGG")]))).toBe(51);
  });

  it("WeightNode 'inverse_vol' with missing lookback_days contributes 0", () => {
    expect(estimateTreeWarmupDays(weight("inverse_vol", undefined, [asset("SPY")]))).toBe(0);
  });
});

describe("estimateTreeWarmupDays - filter_rank nodes", () => {
  it("uses its window for 'equal' weight_method", () => {
    expect(estimateTreeWarmupDays(filterRank(126, "equal", 60))).toBe(127);
  });

  it("takes max of window and vol_lookback_days for 'inverse_vol'", () => {
    expect(estimateTreeWarmupDays(filterRank(126, "inverse_vol", 200))).toBe(201);
    expect(estimateTreeWarmupDays(filterRank(126, "inverse_vol", 60))).toBe(127);
  });

  it("ignores vol_lookback_days for 'equal' weight_method", () => {
    expect(estimateTreeWarmupDays(filterRank(30, "equal", 999))).toBe(31);
  });
});

describe("estimateTreeWarmupDays - indicator operand defaults via IfElseNode", () => {
  const cases: { name: string; left: Operand; expected: number }[] = [
    { name: "price defaults to 0", left: ind("price"), expected: 0 },
    { name: "obv defaults to 0", left: ind("obv"), expected: 0 },
    { name: "weekly price requires one completed week", left: ind("price", null, "weekly"), expected: 5 },
    { name: "weekly obv requires one completed week", left: ind("obv", null, "weekly"), expected: 5 },
    { name: "bb_upper defaults to 20", left: ind("bb_upper"), expected: 20 },
    { name: "cci defaults to 20", left: ind("cci"), expected: 20 },
    { name: "atr defaults to 14", left: ind("atr"), expected: 14 },
    { name: "adx defaults to 27", left: ind("adx"), expected: 27 },
    { name: "stoch_d defaults to 16", left: ind("stoch_d"), expected: 16 },
    { name: "rsi defaults to 15", left: ind("rsi"), expected: 15 },
    { name: "willr defaults to 14", left: ind("willr"), expected: 14 },
    { name: "macd defaults to 35", left: ind("macd"), expected: 35 },
    { name: "macd with custom window uses the window", left: ind("macd", 10), expected: 10 },
    { name: "drawdown with null window defaults to 0", left: ind("drawdown"), expected: 0 },
    { name: "drawdown with explicit window uses it", left: ind("drawdown", 100), expected: 100 },
    { name: "weekly timeframe multiplies default warmup by 5", left: ind("rsi", null, "weekly"), expected: 75 },
    { name: "weekly timeframe multiplies explicit window by 5", left: ind("sma", 200, "weekly"), expected: 1000 },
  ];

  for (const c of cases) {
    it(c.name, () => {
      expect(ifElseWarmup(c.left, constant(0))).toBe(c.expected);
    });
  }

  it("condition warmup is the max of both operands", () => {
    expect(ifElseWarmup(ind("sma", 200), ind("atr"))).toBe(200);
  });

  it("constant operands contribute 0", () => {
    expect(estimateOperandWarmupDays(constant(42))).toBe(0);
  });

  it("MacroOperand with null window defaults to 0", () => {
    expect(ifElseWarmup(macro(null), constant(0))).toBe(0);
    expect(estimateOperandWarmupDays(macro(null))).toBe(0);
  });

  it("MacroOperand with explicit window uses it", () => {
    expect(ifElseWarmup(macro(100), constant(0))).toBe(100);
    expect(estimateOperandWarmupDays(macro(100))).toBe(100);
  });
});

describe("estimateTreeWarmupDays - deeply nested tree", () => {
  it("IfElse -> WeightNode(inverse_vol) -> FilterRankNode resolves to the global max", () => {
    const fr = filterRank(126, "inverse_vol", 300);
    const wt = weight("inverse_vol", 40, [fr, asset("AGG")]);
    const tree: IfElseNode = {
      type: "if_else",
      combinator: "AND",
      conditions: [{ left: ind("sma", 200), operator: ">", right: constant(0) }],
      then_branch: wt,
      else_branch: asset("IEF"),
    };
    expect(estimateTreeWarmupDays(tree)).toBe(301);
  });
});

describe("estimateTreeWarmupDays - matches backend extra-bar contract", () => {
  it("GEM-like filter_rank window 252 cum_return estimates 253", () => {
    expect(estimateTreeWarmupDays(filterRank(252, "equal", 63))).toBe(253);
  });
});

/* ─────────────────── collectNodeErrors / formatShortValidationError ─────────────────── */

describe("collectNodeErrors", () => {
  it("flags an empty AssetNode inside IfElse at root.then", () => {
    const tree: IfElseNode = {
      type: "if_else",
      combinator: "AND",
      conditions: [{ left: constant(0), operator: ">", right: constant(0) }],
      then_branch: asset(""),
      else_branch: asset("SPY"),
    };
    expect(collectNodeErrors(tree)).toEqual({ "root.then": "Enter a ticker" });
  });

  it("flags WeightNode 'specified' weights summing over 100%", () => {
    const node: WeightNode = {
      type: "weight",
      method: "specified",
      weights: [0.6, 0.5],
      children: [asset("SPY"), asset("QQQ")],
    };
    expect(collectNodeErrors(node)["root"]).toBe("Weights sum to 110.0% (> 100%)");
  });

  it("flags FilterRankNode count exceeding candidates", () => {
    const node: FilterRankNode = { ...filterRank(126, "equal", undefined), count: 3 };
    expect(collectNodeErrors(node)["root"]).toBe("Count exceeds 2 candidates");
  });
});

describe("formatShortValidationError", () => {
  it("strips Pydantic boilerplate from a multi-line tagged-union error", () => {
    const raw = [
      "1 validation error for BacktestRequest",
      "strategy.then_branch.union[tagged-union-0].symbol",
      "  Value error, symbol must not be empty [type=value_error, input_value='', input_type=string]",
      "For further information visit https://errors.pydantic.dev/2.10/v/value_error",
    ].join("\n");
    expect(formatShortValidationError(raw)).toBe("symbol must not be empty");
  });
});

/* ─────────────────── workspace.ts error boundaries ─────────────────── */

interface FakeStorage {
  getItem: (key: string) => string | null;
  setItem: (key: string, value: string) => void;
  removeItem: (key: string) => void;
  clear: () => void;
}

function stubThrowingLocalStorage(failOn: "getItem" | "setItem"): void {
  const error = new DOMException("storage quota exceeded", "QuotaExceededError");
  const storage: FakeStorage = {
    getItem: () => {
      if (failOn === "getItem") throw error;
      return null;
    },
    setItem: () => {
      if (failOn === "setItem") throw error;
    },
    removeItem: () => {},
    clear: () => {},
  };
  vi.stubGlobal("window", { localStorage: storage });
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("workspace persistence - throwing localStorage boundaries", () => {
  it("loadWorkspaceState returns null when getItem throws QuotaExceededError", () => {
    stubThrowingLocalStorage("getItem");
    expect(loadWorkspaceState()).toBeNull();
  });

  it("saveWorkspaceState does not throw when setItem throws QuotaExceededError", () => {
    stubThrowingLocalStorage("setItem");
    const state = {
      version: 1 as const,
      strategyName: "x",
      selectedPresetId: "",
      tree: asset("SPY"),
      config: createDefaultConfig() satisfies BacktestConfig,
      benchmarks: [],
      offlineOnly: false,
    };
    let thrown: unknown = null;
    try {
      saveWorkspaceState(state);
    } catch (err) {
      thrown = err;
    }
    expect(thrown).toBeNull();
  });
});

describe("parseStrategyJson - invalid payload boundaries", () => {
  it("rejects JSON 'null' (top-level not an object)", () => {
    expect(() => parseStrategyJson("null")).toThrowError(/top-level value must be an object/);
  });

  it("rejects JSON '[]' (array is not a valid top-level object)", () => {
    expect(() => parseStrategyJson("[]")).toThrowError(/top-level value must be an object/);
  });

  it("rejects JSON '\"hello\"' (string is not an object)", () => {
    expect(() => parseStrategyJson('"hello"')).toThrowError(/top-level value must be an object/);
  });

  it("rejects '{}' ('tree' missing / not an object)", () => {
    expect(() => parseStrategyJson("{}")).toThrowError(/'tree' must be an object/);
  });

  it("rejects '{ name, tree: null }'", () => {
    expect(() => parseStrategyJson(JSON.stringify({ name: "x", tree: null }))).toThrowError(/'tree' must be an object/);
  });

  it("rejects '{ name, tree: { type: \"unknown\" } }' (unknown node type)", () => {
    expect(() =>
      parseStrategyJson(JSON.stringify({ name: "x", tree: { type: "unknown" } })),
    ).toThrowError(/tree node type must be one of/);
  });

  it("rejects '{ name, tree: valid asset, config: [] }' ('config' must be an object)", () => {
    expect(() =>
      parseStrategyJson(JSON.stringify({ name: "x", tree: { type: "asset", symbol: "SPY" }, config: [] })),
    ).toThrowError(/'config' must be an object/);
  });

  it("keeps WORKSPACE_STORAGE_KEY stable across tests", () => {
    expect(WORKSPACE_STORAGE_KEY).toBe("folio-workspace-v1");
  });
});
