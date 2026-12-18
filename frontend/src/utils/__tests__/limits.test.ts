import { describe, expect, it } from "vitest";

import {
  MAX_BACKTEST_BENCHMARKS,
  MAX_BACKTEST_STRATEGIES,
  toggleLimited,
} from "../limits";

describe("selection limits", () => {
  it("matches backend request cardinality limits", () => {
    expect(MAX_BACKTEST_STRATEGIES).toBe(4);
    expect(MAX_BACKTEST_BENCHMARKS).toBe(2);
  });

  it("toggles existing items and refuses additions beyond the limit", () => {
    const key = (item: string) => item;
    let selected: string[] = toggleLimited([], "SPY", 2, key);
    selected = toggleLimited(selected, "QQQ", 2, key);
    expect(selected).toEqual(["SPY", "QQQ"]);
    expect(toggleLimited(selected, "GLD", 2, key)).toEqual(["SPY", "QQQ"]);
    expect(toggleLimited(selected, "SPY", 2, key)).toEqual(["QQQ"]);
  });
});
