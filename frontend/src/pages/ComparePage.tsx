import React, { useState } from "react";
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
  ThemeMode,
} from "../api/types";
import { EquityDrawdownChart } from "../components/charts/EquityDrawdownChart";
import { fmtCurrency, fmtNum, fmtPct, fmtVarianceUsd } from "../utils/format";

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
}) => {
  const [selectedPresetIds, setSelectedPresetIds] = useState<string[]>(() =>
    presets.slice(0, 2).map((p) => p.id),
  );
  const [selectedSavedIds, setSelectedSavedIds] = useState<string[]>([]);
  const [includeCurrent, setIncludeCurrent] = useState(true);
  const [benchSpy, setBenchSpy] = useState(true);
  const [inflationAdjusted, setInflationAdjusted] = useState(false);
  const [logScale, setLogScale] = useState(false);
  const [running, setRunning] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<BacktestRunResponse | null>(null);
  const [setName, setSetName] = useState("Core Comparison");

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
    await api.createComparisonSet({
      name: setName.trim() || "Comparison Set",
      strategy_ids: selectedSavedIds,
      benchmarks: benchSpy ? [{ kind: "ticker", value: "SPY", label: "SPY" }] : [],
      shared_config: sharedConfig,
    });
    onRefreshSets();
  };

  const allRows = result ? [...result.strategies, ...result.benchmarks] : [];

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
            onClick={() => setIncludeCurrent((v) => !v)}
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
                    prev.includes(p.id) ? prev.filter((x) => x !== p.id) : [...prev, p.id],
                  )
                }
              >
                Preset: {p.name}
              </button>
            );
          })}

          {savedStrategies.map((s) => {
            const active = selectedSavedIds.includes(s.id);
            return (
              <button
                key={s.id}
                type="button"
                className={`btn btn-sm ${active ? "btn-primary" : ""}`}
                onClick={() =>
                  setSelectedSavedIds((prev) =>
                    prev.includes(s.id) ? prev.filter((x) => x !== s.id) : [...prev, s.id],
                  )
                }
              >
                Saved: {s.name}
              </button>
            );
          })}
        </div>

        {savedStrategies.length > 0 && (
          <div style={{ display: "flex", alignItems: "center", gap: 8, marginTop: 10, flexWrap: "wrap" }}>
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
            {comparisonSets.map((cs) => (
              <span key={cs.id} className="tag-pill" style={{ gap: 6 }}>
                <button
                  type="button"
                  style={{ border: "none", background: "transparent", cursor: "pointer", padding: 0 }}
                  onClick={() => setSelectedSavedIds(cs.strategy_ids)}
                >
                  {cs.name} ({cs.strategy_ids.length})
                </button>
                <button
                  type="button"
                  style={{ border: "none", background: "transparent", cursor: "pointer", padding: 0 }}
                  onClick={async () => {
                    await api.deleteComparisonSet(cs.id);
                    onRefreshSets();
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
          <div className="hairline-panel" style={{ padding: 12 }}>
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 4 }}>
              <span className="section-kicker">Synced Equity & Underwater Curves</span>
              <div style={{ display: "flex", gap: 8 }}>
                <div className="segmented">
                  <button type="button" className={!inflationAdjusted ? "active" : ""} onClick={() => setInflationAdjusted(false)}>
                    Nominal
                  </button>
                  <button type="button" className={inflationAdjusted ? "active" : ""} onClick={() => setInflationAdjusted(true)}>
                    Real
                  </button>
                </div>
                <div className="segmented">
                  <button type="button" className={!logScale ? "active" : ""} onClick={() => setLogScale(false)}>
                    Linear
                  </button>
                  <button type="button" className={logScale ? "active" : ""} onClick={() => setLogScale(true)}>
                    Log
                  </button>
                </div>
              </div>
            </div>
            <EquityDrawdownChart
              dates={result.dates}
              strategies={result.strategies}
              benchmarks={result.benchmarks}
              theme={theme}
              inflationAdjusted={inflationAdjusted}
              logScale={logScale}
              crises={result.strategies[0]?.crisis_breakdown ?? []}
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
                  <th style={{ padding: "6px 8px" }}>P/L Var (USD²)</th>
                  <th style={{ padding: "6px 8px" }}>Turnover</th>
                </tr>
              </thead>
              <tbody>
                {allRows.map((row) => {
                  const m = row.metrics;
                  return (
                    <tr key={row.name} style={{ borderBottom: "1px solid var(--hairline)" }}>
                      <td style={{ padding: "7px 8px", fontWeight: 600 }}>{row.name}</td>
                      <td className="mono-num" style={{ padding: "7px 8px", textAlign: "right" }}>
                        {fmtCurrency(inflationAdjusted ? m.ending_value_real : m.ending_value_nominal)}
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
                        title={`${(m.daily_pnl_variance ?? 0).toLocaleString("en-US", { maximumFractionDigits: 2 })} USD²`}
                      >
                        {fmtVarianceUsd(m.daily_pnl_variance ?? 0)}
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
