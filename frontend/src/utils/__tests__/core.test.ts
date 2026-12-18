import { describe, expect, it } from "vitest";
import { cleanBacktestConfig, cleanStrategyNode, createDefaultConfig } from "../../api/client";
import type {
  ActiveNodeInterval,
  BacktestRunResponse,
  RunDetailRecord,
  RunSummaryRecord,
  StrategyNode,
} from "../../api/types";
import { extractSweepableAstPaths } from "../astPaths";
import { escapeHtml, fmtCurrency, fmtPct, fmtVarianceUsd } from "../format";
import { findActiveInterval } from "../intervals";
import { formatRunStrategies, formatRunWindow, unwrapRunDetail } from "../runs";

describe("extractSweepableAstPaths", () => {
  it("extracts node-scoped paths for if_else, weight, and filter_rank", () => {
    const tree: StrategyNode = {
      id: "root_wt",
      type: "weight",
      method: "specified",
      weights: [0.6, 0.4],
      children: [
        {
          id: "if_1",
          type: "if_else",
          combinator: "AND",
          conditions: [
            {
              left: { kind: "indicator", symbol: "SPY", indicator: "price", window: null },
              operator: ">",
              right: { kind: "indicator", symbol: "SPY", indicator: "sma", window: 200 },
            },
          ],
          then_branch: {
            id: "rank_1",
            type: "filter_rank",
            metric: "cum_return",
            window: 126,
            select: "top",
            count: 2,
            weight_method: "inverse_vol",
            vol_lookback_days: 60,
            candidates: [
              { id: "c1", type: "asset", symbol: "SPY" },
              { id: "c2", type: "asset", symbol: "QQQ" },
              { id: "c3", type: "asset", symbol: "VTI" },
            ],
          },
          else_branch: {
            id: "wt_iv",
            type: "weight",
            method: "inverse_vol",
            lookback_days: 90,
            children: [{ id: "a1", type: "asset", symbol: "IEF" }],
          },
        },
        { id: "a2", type: "asset", symbol: "AGG" },
      ],
    };

    const paths = extractSweepableAstPaths(tree).map((c) => c.path);
    expect(paths).toContain("node:root_wt:weights[0]");
    expect(paths).toContain("node:if_1:conditions[0].right.window");
    expect(paths).toContain("node:rank_1:window");
    expect(paths).toContain("node:rank_1:count");
    expect(paths).toContain("node:rank_1:vol_lookback_days");
    expect(paths).toContain("node:wt_iv:lookback_days");
  });

  it("falls back to root dotted paths when node ids are omitted", () => {
    const tree: StrategyNode = {
      type: "if_else",
      combinator: "AND",
      conditions: [
        {
          left: { kind: "indicator", symbol: "SPY", indicator: "rsi", window: 14 },
          operator: "<",
          right: { kind: "constant", value: 30 },
        },
      ],
      then_branch: { type: "asset", symbol: "SPY" },
      else_branch: { type: "asset", symbol: "SHY" },
    };

    const paths = extractSweepableAstPaths(tree).map((c) => c.path);
    expect(paths).toContain("conditions[0].left.window");
    expect(paths).toContain("conditions[0].right.value");
  });
});

describe("API payload sanitizers", () => {
  it("strips extra unknown UI properties and normalizes symbols", () => {
    const dirtyTree = {
      id: "n1",
      type: "asset",
      symbol: " spy ",
      extraUiLabel: "should be removed",
    } as unknown as StrategyNode;
    const cleanedTree = cleanStrategyNode(dirtyTree);
    expect(cleanedTree).toEqual({ id: "n1", type: "asset", symbol: "SPY" });
    expect("extraUiLabel" in cleanedTree).toBe(false);

    const dirtyCfg = {
      ...createDefaultConfig(),
      uiOnlyField: true,
    } as ReturnType<typeof createDefaultConfig> & { uiOnlyField?: boolean };
    const cleanedCfg = cleanBacktestConfig(dirtyCfg);
    expect("uiOnlyField" in cleanedCfg).toBe(false);
    expect(cleanedCfg.initial_capital).toBe(100000);
  });

  it("preserves indicator timeframe while cleaning payloads", () => {
    const tree: StrategyNode = {
      id: "root",
      type: "if_else",
      combinator: "AND",
      conditions: [
        {
          left: { kind: "indicator", symbol: "SPY", indicator: "rsi", window: 14, timeframe: "weekly" },
          operator: ">",
          right: { kind: "constant", value: 50 },
        },
      ],
      then_branch: { id: "a", type: "asset", symbol: "SPY" },
      else_branch: { id: "b", type: "asset", symbol: "SHY" },
    };
    const cleaned = cleanStrategyNode(tree);
    expect(cleaned.type).toBe("if_else");
    if (cleaned.type === "if_else") {
      const left = cleaned.conditions[0].left;
      expect(left.kind).toBe("indicator");
      if (left.kind === "indicator") {
        expect(left.timeframe).toBe("weekly");
      }
    }
  });
});

describe("findActiveInterval", () => {
  const intervals: ActiveNodeInterval[] = [
    { start_date: "2020-01-02", end_date: "2020-03-10", active_node_ids: ["n0", "n0.then"], summary_label: "Risk-On" },
    { start_date: "2020-03-11", end_date: "2020-05-15", active_node_ids: ["n0", "n0.else"], summary_label: "Defensive" },
  ];

  it("matches interval endpoints and gaps accurately", () => {
    expect(findActiveInterval(intervals, "2020-01-02")?.summary_label).toBe("Risk-On");
    expect(findActiveInterval(intervals, "2020-03-10")?.summary_label).toBe("Risk-On");
    expect(findActiveInterval(intervals, "2020-03-11")?.summary_label).toBe("Defensive");
    expect(findActiveInterval(intervals, "2020-05-15")?.summary_label).toBe("Defensive");
    expect(findActiveInterval(intervals, "2019-12-31")).toBeNull();
    expect(findActiveInterval(intervals, "2020-05-16")).toBeNull();
    expect(findActiveInterval(intervals, null)).toBeNull();
  });
});

describe("formatters", () => {
  it("formats currency, percentages, and USD squared variance safely", () => {
    expect(fmtCurrency(125400)).toBe("$125,400");
    expect(fmtCurrency(null)).toBe("—");
    expect(fmtPct(0.06854, 2, true)).toBe("+6.85%");
    expect(fmtPct(null)).toBe("—");
    expect(fmtVarianceUsd(500)).toBe("500 USD²");
    expect(fmtVarianceUsd(1_420_000)).toBe("1.42M USD²");
    expect(fmtVarianceUsd(undefined)).toBe("—");
  });
});

describe("run history mappers", () => {
  it("formats run windows and strategies safely even with empty summary", () => {
    const emptyRun: RunSummaryRecord = {
      id: "r1",
      run_type: "comparison",
      strategy_id: null,
      title: "Empty Summary",
      summary: {},
      created_at: "2026-01-15T12:00:00Z",
    };
    expect(formatRunWindow(emptyRun)).toBe("2026-01-15");
    expect(formatRunStrategies(emptyRun)).toBe("comparison");

    const fullRun: RunSummaryRecord = {
      ...emptyRun,
      summary: {
        strategy_names: ["60/40", "SPY"],
        alignment_notice: {
          requested_start_date: "2010-01-01",
          requested_end_date: "2024-12-31",
          effective_start_date: "2010-01-04",
          effective_end_date: "2024-12-30",
          warmup_days_applied: 0,
          trimmed_start: true,
          trimmed_end: true,
          constraining_start_symbols: ["SPY"],
          constraining_end_symbols: ["SPY"],
          macro_fallback_used: false,
          message: "ok",
        },
      },
    };
    expect(formatRunWindow(fullRun)).toBe("2010-01-04 → 2024-12-30");
    expect(formatRunStrategies(fullRun)).toBe("60/40, SPY");
  });

  it("unwraps RunDetailRecord cleanly and rejects empty results", () => {
    const fakeResult = {
      run_id: null,
      dates: ["2024-01-02"],
      strategies: [{ name: "SPY" }],
      benchmarks: [],
    } as unknown as BacktestRunResponse;

    const validDetail: RunDetailRecord = {
      id: "run-123",
      run_type: "single",
      strategy_id: null,
      title: "SPY Test",
      request: {},
      summary: {},
      result: fakeResult,
      created_at: "2026-01-15T12:00:00Z",
    };
    const unwrapped = unwrapRunDetail(validDetail);
    expect(unwrapped?.run_id).toBe("run-123");
    expect(unwrapped?.strategies).toHaveLength(1);

    const invalidDetail: RunDetailRecord = {
      ...validDetail,
      result: { ...fakeResult, strategies: [] },
    };
    expect(unwrapRunDetail(invalidDetail)).toBeNull();
  });
});

describe("MacroOperand support", () => {
  it("sanitizes macro operands without leaking indicator/constant keys and extracts macro windows", () => {
    const dirtyMacroTree = {
      id: "if_macro",
      type: "if_else",
      combinator: "AND",
      conditions: [
        {
          left: {
            kind: "macro",
            series: "CPI_YOY",
            window: 21,
            symbol: "SHOULD_BE_STRIPPED",
          },
          operator: ">",
          right: { kind: "constant", value: 3.5 },
        },
      ],
      then_branch: { id: "t1", type: "asset", symbol: "SHY" },
      else_branch: { id: "e1", type: "asset", symbol: "SPY" },
    } as unknown as StrategyNode;

    const cleaned = cleanStrategyNode(dirtyMacroTree);
    expect(cleaned.type).toBe("if_else");
    if (cleaned.type === "if_else") {
      expect(cleaned.conditions[0].left).toEqual({
        kind: "macro",
        series: "CPI_YOY",
        window: 21,
      });
      expect("symbol" in cleaned.conditions[0].left).toBe(false);
    }

    const sweepPaths = extractSweepableAstPaths(cleaned).map((c) => c.path);
    expect(sweepPaths).toContain("node:if_macro:conditions[0].left.window");
    expect(sweepPaths).toContain("node:if_macro:conditions[0].right.value");
  });
});

describe("currency and variance formatters", () => {
  it("formats currency and P/L variance using active base currency", () => {
    expect(fmtVarianceUsd(2500)).toBe("2.5K USD²");
    expect(fmtVarianceUsd(2500, "hkd")).toBe("2.5K HKD²");
    expect(fmtVarianceUsd(500, "JPY")).toBe("500 JPY²");
    expect(fmtCurrency(1234, false, "JPY")).toMatch(/1,234/);
    expect(fmtCurrency(1234, false, "HKD")).toContain("HK");
    expect(fmtPct(0.0525, 2, true)).toBe("+5.25%");
  });

  it("escapes HTML for chart tooltip strings", () => {
    expect(escapeHtml(`<img src=x onerror="alert('x')">&`)).toBe(
      "&lt;img src=x onerror=&quot;alert(&#39;x&#39;)&quot;&gt;&amp;",
    );
    expect(escapeHtml(null)).toBe("");
  });
});
