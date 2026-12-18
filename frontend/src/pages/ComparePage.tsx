import React, { useMemo, useState } from "react";
import { motion } from "framer-motion";
import { GitCompareArrows, Loader2, Play, Trash2 } from "lucide-react";
import { api } from "../api/client";
import type {
  BacktestConfig,
  BacktestRunResponse,
  BenchmarkSpec,
  ComparisonSetRecord,
  StrategyInputSpec,
  StrategyNode,
  StrategyPreset,
  StrategyRecord,
  SingleStrategyResult,
  ThemeMode,
} from "../api/types";
import { EquityDrawdownChart } from "../components/charts/EquityDrawdownChart";
import { fmtCurrency, fmtNum, fmtPct, fmtVarianceUsd } from "../utils/format";
import { MAX_BACKTEST_STRATEGIES, toggleLimited } from "../utils/limits";

interface ComparePageProps {
  presets: StrategyPreset[];
  savedStrategies: StrategyRecord[];
  comparisonSets: ComparisonSetRecord[];
  currentName: string;
  currentTree: StrategyNode;
  sharedConfig: BacktestConfig;
  offlineOnly: boolean;
  theme: ThemeMode;
  onRefreshSets: () => void;
  onConfigChange?: (config: BacktestConfig) => void;
}

export const ComparePage: React.FC<ComparePageProps> = ({
  presets,
  savedStrategies,
  comparisonSets,
  currentName,
  currentTree,
  sharedConfig,
  offlineOnly,
  theme,
  onRefreshSets,
  onConfigChange,
}) => {
  const [selectedPresetIds, setSelectedPresetIds] = useState<string[]>(() =>
    presets.slice(0, 2).map((p) => p.id),
  );
  const [selectedSavedIds, setSelectedSavedIds] = useState<string[]>([]);
  const [includeCurrent, setIncludeCurrent] = useState(true);
  const [benchSpy, setBenchSpy] = useState(true);
  const [inflationAdjusted, setInflationAdjusted] = useState(false);
  const [logScale, setLogScale] = useState(false);
  const [base100, setBase100] = useState(true);
  const [running, setRunning] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<BacktestRunResponse | null>(null);
  const [setName, setSetName] = useState("Core Comparison");
  const customSavedStrategies = savedStrategies.filter((s) => !s.is_preset);

  const runComparison = async () => {
    setRunning(true);
    setError(null);
    try {
      const strategies: StrategyInputSpec[] = [];
      if (includeCurrent) {
        strategies.push({ name: `${currentName} (Workbench)`, tree: currentTree });
      }
      for (const pid of selectedPresetIds) {
        const p = presets.find((x) => x.id === pid);
        if (p) strategies.push({ name: p.name, strategy_id: p.id, tree: p.tree });
      }
      for (const sid of selectedSavedIds) {
        const s = savedStrategies.find((x) => x.id === sid);
        if (s) strategies.push({ name: s.name, strategy_id: s.id, tree: s.tree });
      }
      if (!strategies.length) {
        setError("Select at least one strategy to compare.");
        setRunning(false);
        return;
      }
      const benchmarks: BenchmarkSpec[] = benchSpy ? [{ kind: "ticker", value: "SPY", label: "SPY" }] : [];
      const res = await api.runBacktest({
        strategies,
        benchmarks,
        config: sharedConfig,
        offline_only: offlineOnly,
        save_snapshot: false,
      });
      setResult(res);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Comparison failed");
    } finally {
      setRunning(false);
    }
  };

  const saveSet = async () => {
    if (!selectedSavedIds.length) return;
    setError(null);
    try {
      await api.createComparisonSet({
        name: setName.trim() || "Comparison Set",
        strategy_ids: selectedSavedIds,
        benchmarks: benchSpy ? [{ kind: "ticker", value: "SPY", label: "SPY" }] : [],
        shared_config: sharedConfig,
      });
      onRefreshSets();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Save comparison set failed");
    }
  };

  const applyComparisonSet = (cs: ComparisonSetRecord) => {
    const validIds = new Set(customSavedStrategies.map((s) => s.id));
    setIncludeCurrent(false);
    setSelectedPresetIds([]);
    setSelectedSavedIds(
      cs.strategy_ids.filter((id) => validIds.has(id)).slice(0, MAX_BACKTEST_STRATEGIES),
    );
    const savedBenchmarks = cs.benchmarks ?? [];
    setBenchSpy(
      savedBenchmarks.some((b) => b.kind === "ticker" && b.value.trim().toUpperCase() === "SPY"),
    );
    if (cs.shared_config) onConfigChange?.(cs.shared_config);
  };

  const allRows = result ? [...result.strategies, ...result.benchmarks] : [];

  // Base 100 normalization: (nav / first_positive_nav) * 100 per compared item.
  const toBase100 = (nav: number[]): number[] => {
    const base = nav.find((v) => Number.isFinite(v) && v > 0);
    if (base === undefined) return nav;
    return nav.map((v) => (Number.isFinite(v) ? (v / base) * 100 : v));
  };

  const scaleItem = (item: SingleStrategyResult): SingleStrategyResult =>
    base100
      ? {
          ...item,
          simulation: {
            ...item.simulation,
            nav_nominal: toBase100(item.simulation.nav_nominal),
            nav_real: toBase100(item.simulation.nav_real),
          },
        }
      : item;

  const scaledStrategies = useMemo(
    () => (result ? result.strategies.map(scaleItem) : []),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [result, base100],
  );
  const scaledBenchmarks = useMemo(
    () => (result ? result.benchmarks.map(scaleItem) : []),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [result, base100],
  );
  const primaryCrises = useMemo(
    () => result?.strategies[0]?.crisis_breakdown ?? [],
    [result],
  );

  // Effective span per compared item (strategies + benchmarks), from the non-empty
  // nav_nominal span on the shared date axis, falling back to active_until for the end.
  const DAY_MS = 1000 * 60 * 60 * 24;
  const spanWarning = useMemo(() => {
    if (!result) return null;
    const items = [...result.strategies, ...result.benchmarks];
    if (items.length < 2) return null;
    const spans: { name: string; start: string; end: string }[] = [];
    for (const item of items) {
      const sim = item.simulation;
      const datesSrc = sim.dates.length ? sim.dates : result.dates;
      let firstIdx = -1;
      let lastIdx = -1;
      for (let i = 0; i < sim.nav_nominal.length; i++) {
        if (Number.isFinite(sim.nav_nominal[i])) {
          if (firstIdx === -1) firstIdx = i;
          lastIdx = i;
        }
      }
      const start = firstIdx >= 0 ? datesSrc[firstIdx] : datesSrc[0];
      const end = sim.active_until ?? (lastIdx >= 0 ? datesSrc[lastIdx] : undefined);
      if (start && end) spans.push({ name: item.name, start, end });
    }
    if (spans.length < 2) return null;
    const startTimes = spans.map((s) => new Date(s.start).getTime());
    const endTimes = spans.map((s) => new Date(s.end).getTime());
    const minStart = Math.min(...startTimes);
    const maxStart = Math.max(...startTimes);
    const minEnd = Math.min(...endTimes);
    const maxEnd = Math.max(...endTimes);
    const startGap = Math.round((maxStart - minStart) / DAY_MS);
    const endGap = Math.round((maxEnd - minEnd) / DAY_MS);
    if (startGap <= 3 && endGap <= 3) return null;
    return {
      startGap,
      endGap,
      earliestStart: spans[startTimes.indexOf(minStart)].start,
      latestStart: spans[startTimes.indexOf(maxStart)].start,
      earliestEnd: spans[endTimes.indexOf(minEnd)].end,
      latestEnd: spans[endTimes.indexOf(maxEnd)].end,
    };
  }, [result]);

  return (
    <div style={{ padding: 16, display: "flex", flexDirection: "column", gap: 14 }}>
      {/* Selector Header */}
      <div className="hairline-panel" style={{ padding: 14 }}>
        <div
          style={{
            display: "flex",
            justifyContent: "space-between",
            alignItems: "center",
            flexWrap: "wrap",
            gap: 10,
            marginBottom: 12,
          }}
        >
          <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
            <GitCompareArrows size={16} color="var(--accent)" />
            <h2 className="serif-title" style={{ margin: 0, fontSize: 18 }}>
              Multi-Strategy Head-to-Head Comparison
            </h2>
          </div>
          <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
            <label style={{ display: "inline-flex", alignItems: "center", gap: 5, fontSize: 12.5 }}>
              <input type="checkbox" checked={benchSpy} onChange={(e) => setBenchSpy(e.target.checked)} />
              Include SPY Benchmark
            </label>
            <button type="button" className="btn btn-primary" onClick={runComparison} disabled={running}>
              {running ? <Loader2 size={14} /> : <Play size={14} />}
              <span>{running ? "Comparing..." : "Run Comparison"}</span>
            </button>
          </div>
        </div>

        <div style={{ display: "flex", flexWrap: "wrap", gap: 6 }}>
          <button
            type="button"
            className={`btn btn-sm ${includeCurrent ? "btn-primary" : ""}`}
            onClick={() =>
              setIncludeCurrent((v) =>
                v
                  ? false
                  : selectedPresetIds.length + selectedSavedIds.length < MAX_BACKTEST_STRATEGIES,
              )
            }
          >
            Workbench: {currentName}
          </button>

          {presets.map((p) => {
            const active = selectedPresetIds.includes(p.id);
            return (
              <button
                key={p.id}
                type="button"
                className={`btn btn-sm ${active ? "btn-primary" : ""}`}
                onClick={() =>
                  setSelectedPresetIds((prev) =>
                    toggleLimited(
                      prev,
                      p.id,
                      MAX_BACKTEST_STRATEGIES -
                        selectedSavedIds.length -
                        (includeCurrent ? 1 : 0),
                      (id) => id,
                    ),
                  )
                }
              >
                Preset: {p.name}
              </button>
            );
          })}

          {customSavedStrategies.map((s) => {
            const active = selectedSavedIds.includes(s.id);
            return (
              <button
                key={s.id}
                type="button"
                className={`btn btn-sm ${active ? "btn-primary" : ""}`}
                onClick={() =>
                  setSelectedSavedIds((prev) =>
                    toggleLimited(
                      prev,
                      s.id,
                      MAX_BACKTEST_STRATEGIES -
                        selectedPresetIds.length -
                        (includeCurrent ? 1 : 0),
                      (id) => id,
                    ),
                  )
                }
              >
                Saved: {s.name}
              </button>
            );
          })}
        </div>

        {(customSavedStrategies.length > 0 || comparisonSets.length > 0) && (
          <div style={{ display: "flex", alignItems: "center", gap: 8, marginTop: 10, flexWrap: "wrap" }}>
            {customSavedStrategies.length > 0 && (
              <>
                <input
                  type="text"
                  className="input"
                  value={setName}
                  onChange={(e) => setSetName(e.target.value)}
                  style={{ width: 180 }}
                />
                <button
                  type="button"
                  className="btn btn-sm"
                  disabled={!selectedSavedIds.length}
                  onClick={saveSet}
                >
                  Save Comparison Set
                </button>
              </>
            )}
            {comparisonSets.map((cs) => (
              <span key={cs.id} className="tag-pill" style={{ gap: 6 }}>
                <button
                  type="button"
                  style={{ border: "none", background: "transparent", cursor: "pointer", padding: 0 }}
                  onClick={() => applyComparisonSet(cs)}
                >
                  {cs.name} ({cs.strategy_ids.length})
                </button>
                <button
                  type="button"
                  style={{ border: "none", background: "transparent", cursor: "pointer", padding: 0 }}
                  onClick={async () => {
                    setError(null);
                    try {
                      await api.deleteComparisonSet(cs.id);
                      onRefreshSets();
                    } catch (e) {
                      setError(e instanceof Error ? e.message : "Delete comparison set failed");
                    }
                  }}
                >
                  <Trash2 size={11} />
                </button>
              </span>
            ))}
          </div>
        )}

        {error && <div style={{ color: "var(--negative)", fontSize: 12.5, marginTop: 8 }}>{error}</div>}
      </div>

      {result && (
        <>
          {spanWarning && (
            <div
              style={{
                padding: "10px 14px",
                background: "var(--bg-surface)",
                border: "1px solid var(--hairline)",
                borderLeft: "3px solid var(--warning)",
                borderRadius: 6,
                color: "var(--warning)",
                fontSize: 12.5,
                lineHeight: 1.5,
              }}
            >
              <strong>Date span mismatch:</strong> compared items do not share the same effective window.
              Starts range {spanWarning.earliestStart} → {spanWarning.latestStart} ({spanWarning.startGap} calendar
              days apart); ends range {spanWarning.earliestEnd} → {spanWarning.latestEnd} ({spanWarning.endGap}{" "}
              calendar days apart). Normalized curves and side-by-side metrics may not be directly comparable.
            </div>
          )}
          <div className="hairline-panel" style={{ padding: 12 }}>
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 4 }}>
              <span className="section-kicker">Synced Equity & Underwater Curves</span>
              <div style={{ display: "flex", gap: 8 }}>
                <div className="segmented">
                  <button
                    type="button"
                    className={base100 ? "active" : ""}
                    style={{ position: "relative" }}
                    onClick={() => setBase100(true)}
                  >
                    <span
                      style={{
                        position: "relative",
                        zIndex: 1,
                        color: base100 ? "var(--on-accent)" : undefined,
                      }}
                    >
                      Base 100
                    </span>
                    {base100 && (
                      <motion.span
                        layoutId="compare-base100"
                        transition={{ type: "spring", stiffness: 520, damping: 38 }}
                        style={{
                          position: "absolute",
                          inset: 0,
                          borderRadius: "var(--radius-sm)",
                          background: "var(--accent)",
                          pointerEvents: "none",
                        }}
                      />
                    )}
                  </button>
                  <button
                    type="button"
                    className={!base100 ? "active" : ""}
                    style={{ position: "relative" }}
                    onClick={() => setBase100(false)}
                  >
                    <span
                      style={{
                        position: "relative",
                        zIndex: 1,
                        color: !base100 ? "var(--on-accent)" : undefined,
                      }}
                    >
                      Raw $
                    </span>
                    {!base100 && (
                      <motion.span
                        layoutId="compare-base100"
                        transition={{ type: "spring", stiffness: 520, damping: 38 }}
                        style={{
                          position: "absolute",
                          inset: 0,
                          borderRadius: "var(--radius-sm)",
                          background: "var(--accent)",
                          pointerEvents: "none",
                        }}
                      />
                    )}
                  </button>
                </div>
                <div className="segmented">
                  <button
                    type="button"
                    className={!inflationAdjusted ? "active" : ""}
                    style={{ position: "relative" }}
                    onClick={() => setInflationAdjusted(false)}
                  >
                    <span
                      style={{
                        position: "relative",
                        zIndex: 1,
                        color: !inflationAdjusted ? "var(--on-accent)" : undefined,
                      }}
                    >
                      Nominal
                    </span>
                    {!inflationAdjusted && (
                      <motion.span
                        layoutId="compare-nominal-real"
                        transition={{ type: "spring", stiffness: 520, damping: 38 }}
                        style={{
                          position: "absolute",
                          inset: 0,
                          borderRadius: "var(--radius-sm)",
                          background: "var(--accent)",
                          pointerEvents: "none",
                        }}
                      />
                    )}
                  </button>
                  <button
                    type="button"
                    className={inflationAdjusted ? "active" : ""}
                    style={{ position: "relative" }}
                    onClick={() => setInflationAdjusted(true)}
                  >
                    <span
                      style={{
                        position: "relative",
                        zIndex: 1,
                        color: inflationAdjusted ? "var(--on-accent)" : undefined,
                      }}
                    >
                      Real
                    </span>
                    {inflationAdjusted && (
                      <motion.span
                        layoutId="compare-nominal-real"
                        transition={{ type: "spring", stiffness: 520, damping: 38 }}
                        style={{
                          position: "absolute",
                          inset: 0,
                          borderRadius: "var(--radius-sm)",
                          background: "var(--accent)",
                          pointerEvents: "none",
                        }}
                      />
                    )}
                  </button>
                </div>
                <div className="segmented">
                  <button
                    type="button"
                    className={!logScale ? "active" : ""}
                    style={{ position: "relative" }}
                    onClick={() => setLogScale(false)}
                  >
                    <span
                      style={{
                        position: "relative",
                        zIndex: 1,
                        color: !logScale ? "var(--on-accent)" : undefined,
                      }}
                    >
                      Linear
                    </span>
                    {!logScale && (
                      <motion.span
                        layoutId="compare-linear-log"
                        transition={{ type: "spring", stiffness: 520, damping: 38 }}
                        style={{
                          position: "absolute",
                          inset: 0,
                          borderRadius: "var(--radius-sm)",
                          background: "var(--accent)",
                          pointerEvents: "none",
                        }}
                      />
                    )}
                  </button>
                  <button
                    type="button"
                    className={logScale ? "active" : ""}
                    style={{ position: "relative" }}
                    onClick={() => setLogScale(true)}
                  >
                    <span
                      style={{
                        position: "relative",
                        zIndex: 1,
                        color: logScale ? "var(--on-accent)" : undefined,
                      }}
                    >
                      Log
                    </span>
                    {logScale && (
                      <motion.span
                        layoutId="compare-linear-log"
                        transition={{ type: "spring", stiffness: 520, damping: 38 }}
                        style={{
                          position: "absolute",
                          inset: 0,
                          borderRadius: "var(--radius-sm)",
                          background: "var(--accent)",
                          pointerEvents: "none",
                        }}
                      />
                    )}
                  </button>
                </div>
              </div>
            </div>
            <EquityDrawdownChart
              dates={result.dates}
              strategies={scaledStrategies}
              benchmarks={scaledBenchmarks}
              theme={theme}
              inflationAdjusted={inflationAdjusted}
              logScale={logScale}
              crises={primaryCrises}
              valueFormat={base100 ? "index" : "currency"}
              currency={
                result.strategies[0]?.fx_exposure?.base_currency ??
                (sharedConfig.fx_enabled ? (sharedConfig.base_currency ?? "USD") : "USD")
              }
            />
          </div>

          <div className="hairline-panel" style={{ padding: 14, overflowX: "auto" }}>
            <div className="section-kicker" style={{ marginBottom: 8 }}>
              Side-by-Side Metrics Matrix ({result.alignment_notice.effective_start_date} → {result.alignment_notice.effective_end_date})
            </div>
            <table style={{ width: "100%", borderCollapse: "collapse", fontSize: 12.5 }}>
              <thead>
                <tr style={{ borderBottom: "1px solid var(--hairline)", color: "var(--text-muted)", textAlign: "right" }}>
                  <th style={{ padding: "6px 8px", textAlign: "left" }}>Strategy</th>
                  <th style={{ padding: "6px 8px" }}>Ending ({inflationAdjusted ? "Real" : "Nom"})</th>
                  <th style={{ padding: "6px 8px" }}>CAGR</th>
                  <th style={{ padding: "6px 8px" }}>XIRR</th>
                  <th style={{ padding: "6px 8px" }}>Vol</th>
                  <th style={{ padding: "6px 8px" }}>Max DD</th>
                  <th style={{ padding: "6px 8px" }}>Sharpe</th>
                  <th style={{ padding: "6px 8px" }}>Sortino</th>
                  <th style={{ padding: "6px 8px" }}>Calmar</th>
                  <th style={{ padding: "6px 8px" }}>
                    P/L Var ({sharedConfig.fx_enabled ? (sharedConfig.base_currency ?? "USD") : "USD"}²)
                  </th>
                  <th style={{ padding: "6px 8px" }}>Turnover</th>
                </tr>
              </thead>
              <tbody>
                {allRows.map((row) => {
                  const m = row.metrics;
                  const rowCurrency = row.fx_exposure?.base_currency ?? (sharedConfig.fx_enabled ? sharedConfig.base_currency ?? "USD" : "USD");
                  return (
                    <tr key={row.name} style={{ borderBottom: "1px solid var(--hairline)" }}>
                      <td style={{ padding: "7px 8px", fontWeight: 600 }}>{row.name}</td>
                      <td className="mono-num" style={{ padding: "7px 8px", textAlign: "right" }}>
                        {fmtCurrency(inflationAdjusted ? m.ending_value_real : m.ending_value_nominal, false, rowCurrency)}
                      </td>
                      <td
                        className="mono-num"
                        style={{
                          padding: "7px 8px",
                          textAlign: "right",
                          color: (inflationAdjusted ? m.twr_cagr_real : m.twr_cagr_nominal) >= 0 ? "var(--positive)" : "var(--negative)",
                        }}
                      >
                        {fmtPct(inflationAdjusted ? m.twr_cagr_real : m.twr_cagr_nominal, 2, true)}
                      </td>
                      <td className="mono-num" style={{ padding: "7px 8px", textAlign: "right" }}>
                        {fmtPct(inflationAdjusted ? m.xirr_real : m.xirr_nominal, 2, true)}
                      </td>
                      <td className="mono-num" style={{ padding: "7px 8px", textAlign: "right" }}>
                        {fmtPct(m.annualized_volatility, 2)}
                      </td>
                      <td className="mono-num" style={{ padding: "7px 8px", textAlign: "right", color: "var(--negative)" }}>
                        {fmtPct(m.max_drawdown, 2)}
                      </td>
                      <td className="mono-num" style={{ padding: "7px 8px", textAlign: "right" }}>
                        {fmtNum(m.sharpe_ratio)}
                      </td>
                      <td className="mono-num" style={{ padding: "7px 8px", textAlign: "right" }}>
                        {fmtNum(m.sortino_ratio)}
                      </td>
                      <td className="mono-num" style={{ padding: "7px 8px", textAlign: "right" }}>
                        {fmtNum(m.calmar_ratio)}
                      </td>
                      <td
                        className="mono-num"
                        style={{ padding: "7px 8px", textAlign: "right" }}
                        title={`${(m.daily_pnl_variance ?? 0).toLocaleString("en-US", { maximumFractionDigits: 2 })} ${rowCurrency}²`}
                      >
                        {fmtVarianceUsd(m.daily_pnl_variance ?? 0, rowCurrency)}
                      </td>
                      <td className="mono-num" style={{ padding: "7px 8px", textAlign: "right" }}>
                        {fmtPct(m.annualized_turnover, 1)}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </>
      )}
    </div>
  );
};
