import React, { useEffect, useMemo, useRef, useState } from "react";
import { motion } from "framer-motion";
import { Download, Printer, Save, Upload } from "lucide-react";
import { api } from "../api/client";
import type {
  BacktestConfig,
  BacktestRunResponse,
  BenchmarkSpec,
  StrategyNode,
  ThemeMode,
} from "../api/types";
import { ConfigPanel } from "../components/ConfigPanel";
import { KpiRibbon } from "../components/KpiRibbon";
import { LedgerTable } from "../components/LedgerTable";
import { RollingCrisisView } from "../components/RollingCrisisView";
import { RiskFxPanel } from "../components/RiskFxPanel";
import { StatefulButton } from "../components/StatefulButton";
import { StrategyTreeEditor, ensureNodeIds } from "../components/StrategyTreeEditor";
import { AllocationChart } from "../components/charts/AllocationChart";
import { EquityDrawdownChart } from "../components/charts/EquityDrawdownChart";
import { MonthlyReturnHeatmap } from "../components/charts/MonthlyReturnHeatmap";
import { fmtCurrency, fmtNum, fmtPct, fmtVarianceUsd } from "../utils/format";
import { findActiveInterval } from "../utils/intervals";
import { parseStrategyJson, serializeStrategyJson } from "../utils/workspace";

interface WorkbenchPageProps {
  strategyName: string;
  onStrategyNameChange: (name: string) => void;
  tree: StrategyNode;
  onTreeChange: (tree: StrategyNode) => void;
  config: BacktestConfig;
  onConfigChange: (cfg: BacktestConfig) => void;
  benchmarks: BenchmarkSpec[];
  onBenchmarksChange: (next: BenchmarkSpec[]) => void;
  runResult: BacktestRunResponse | null;
  theme: ThemeMode;
  onSaveStrategy: () => void;
  isSaving: boolean;
  availableSymbols?: string[];
  provenanceDrift?: string[];
  snapshotFingerprint?: string | null;
}

type ResultSubTab = "equity" | "allocation" | "rolling" | "risk" | "ledger";

const QUICK_BENCHMARKS: { id: string; spec: BenchmarkSpec; label: string }[] = [
  { id: "SPY", spec: { kind: "ticker", value: "SPY", label: "SPY" }, label: "SPY" },
  { id: "QQQ", spec: { kind: "ticker", value: "QQQ", label: "QQQ" }, label: "QQQ" },
  { id: "60_40", spec: { kind: "preset", value: "classic-60-40", label: "60/40" }, label: "60/40" },
];

export const WorkbenchPage: React.FC<WorkbenchPageProps> = ({
  strategyName,
  onStrategyNameChange,
  tree,
  onTreeChange,
  config,
  onConfigChange,
  benchmarks,
  onBenchmarksChange,
  runResult,
  theme,
  onSaveStrategy,
  isSaving,
  availableSymbols = [],
  provenanceDrift,
  snapshotFingerprint = null,
}) => {
  const [subTab, setSubTab] = useState<ResultSubTab>("equity");
  const [inflationAdjusted, setInflationAdjusted] = useState(false);
  const [logScale, setLogScale] = useState(false);
  const [hoveredDate, setHoveredDate] = useState<string | null>(null);
  const [focusRange, setFocusRange] = useState<[string, string] | null>(null);
  const [pastTrees, setPastTrees] = useState<StrategyNode[]>([]);
  const [futureTrees, setFutureTrees] = useState<StrategyNode[]>([]);
  const [jsonNotice, setJsonNotice] = useState<string | null>(null);
  const [jsonError, setJsonError] = useState<string | null>(null);
  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const internalEditRef = useRef(false);

  useEffect(() => {
    if (internalEditRef.current) {
      internalEditRef.current = false;
      return;
    }
    setPastTrees([]);
    setFutureTrees([]);
  }, [tree]);

  const handleTreeEdit = (next: StrategyNode) => {
    internalEditRef.current = true;
    setPastTrees((prev) => [...prev, tree].slice(-40));
    setFutureTrees([]);
    onTreeChange(next);
  };

  const handleUndo = () => {
    if (!pastTrees.length) return;
    const prevTree = pastTrees[pastTrees.length - 1];
    internalEditRef.current = true;
    setPastTrees((prev) => prev.slice(0, -1));
    setFutureTrees((fut) => [tree, ...fut].slice(0, 40));
    onTreeChange(prevTree);
  };

  const handleRedo = () => {
    if (!futureTrees.length) return;
    const nextTree = futureTrees[0];
    internalEditRef.current = true;
    setFutureTrees((fut) => fut.slice(1));
    setPastTrees((prev) => [...prev, tree].slice(-40));
    onTreeChange(nextTree);
  };

  const jsonSlug =
    strategyName.trim().toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "") || "strategy";

  const handleExportJson = () => {
    const blob = new Blob([serializeStrategyJson(strategyName, tree, config)], { type: "application/json" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `${jsonSlug}_strategy_v1.json`;
    a.click();
    URL.revokeObjectURL(url);
  };

  const clearJsonStatus = () => {
    setJsonNotice(null);
    setJsonError(null);
  };

  const handleImportJsonFile = async (file: File) => {
    clearJsonStatus();
    try {
      const text = await file.text();
      const parsed = parseStrategyJson(text);
      const validated = await api.validateStrategy(parsed.tree);
      const importedTree = ensureNodeIds(validated.tree ?? parsed.tree);
      onStrategyNameChange(parsed.name);
      onTreeChange(importedTree);
      if (parsed.config) onConfigChange(parsed.config);
      setJsonNotice(`Imported "${file.name}".`);
    } catch (err) {
      setJsonError(err instanceof Error ? err.message : "Import failed.");
    } finally {
      // reset so re-importing the same file fires onChange again
      if (fileInputRef.current) fileInputRef.current.value = "";
    }
  };

  const primary = runResult?.strategies?.[0] ?? null;
  const displayCurrency =
    primary?.fx_exposure?.base_currency ?? (config.fx_enabled ? (config.base_currency ?? "USD") : "USD");

  const activeInterval = useMemo(() => {
    if (!primary || !hoveredDate) return null;
    return findActiveInterval(primary.simulation.active_node_intervals, hoveredDate);
  }, [primary, hoveredDate]);

  const activeNodeIds = useMemo(() => {
    return new Set<string>(activeInterval?.active_node_ids ?? []);
  }, [activeInterval]);

  const toggleBenchmark = (spec: BenchmarkSpec) => {
    const exists = benchmarks.some((b) => b.kind === spec.kind && b.value === spec.value);
    if (exists) {
      onBenchmarksChange(benchmarks.filter((b) => !(b.kind === spec.kind && b.value === spec.value)));
    } else {
      onBenchmarksChange([...benchmarks, spec]);
    }
  };

  const diagnostics = primary?.simulation.diagnostics ?? null;
  const hasHeatmapData =
    (primary?.simulation.monthly_returns?.length ?? 0) > 0 ||
    (!!primary &&
      !!runResult &&
      runResult.dates.length > 0 &&
      primary.simulation.nav_nominal.length === runResult.dates.length);

  return (
    <div className="workbench-split">
      {/* Left Rail: Living Strategy Tree + Parameters */}
      <aside
        className="no-print"
        style={{
          borderRight: "1px solid var(--hairline)",
          background: "var(--bg-surface-elevated)",
          overflowY: "auto",
          maxHeight: "calc(100vh - 88px)",
        }}
      >
        {/* Strategy Title + Save */}
        <div
          style={{
            padding: "10px 14px",
            borderBottom: "1px solid var(--hairline)",
            display: "flex",
            flexWrap: "wrap",
            alignItems: "center",
            gap: 8,
          }}
        >
          <input
            type="text"
            className="input serif-title"
            style={{ flex: "1 1 140px", minWidth: 140, fontSize: 15, fontWeight: 600 }}
            value={strategyName}
            onChange={(e) => onStrategyNameChange(e.target.value)}
            aria-label="Strategy Name"
          />
          <StatefulButton
            className="btn btn-sm"
            onClick={onSaveStrategy}
            disabled={isSaving}
            isLoading={isSaving}
            doneLabel="Saved"
            loadingLabel="Saving"
            icon={<Save size={13} />}
          >
            Save
          </StatefulButton>
          <button
            type="button"
            className="btn btn-sm"
            onClick={handleExportJson}
            title="Export strategy tree and config as JSON"
          >
            <Download size={13} /> Export JSON
          </button>
          <button
            type="button"
            className="btn btn-sm"
            onClick={() => fileInputRef.current?.click()}
            title="Import strategy from a JSON file"
          >
            <Upload size={13} /> Import JSON
          </button>
          <input
            ref={fileInputRef}
            type="file"
            accept=".json,application/json"
            style={{ display: "none" }}
            onChange={(e) => {
              const file = e.target.files?.[0];
              if (file) void handleImportJsonFile(file);
            }}
          />
        </div>

        {(jsonNotice || jsonError) && (
          <div
            style={{
              padding: "6px 14px",
              borderBottom: "1px solid var(--hairline)",
              display: "flex",
              alignItems: "center",
              justifyContent: "space-between",
              gap: 8,
              fontSize: 12,
              color: jsonError ? "var(--negative)" : "var(--positive)",
            }}
          >
            <span>{jsonError ?? jsonNotice}</span>
            <button type="button" className="btn btn-sm" onClick={clearJsonStatus} aria-label="Dismiss status">
              Dismiss
            </button>
          </div>
        )}

        {/* Benchmarks toggles */}
        <div
          style={{
            padding: "8px 14px",
            borderBottom: "1px solid var(--hairline)",
            display: "flex",
            alignItems: "center",
            justifyContent: "space-between",
            gap: 8,
            flexWrap: "wrap",
          }}
        >
          <span className="section-kicker">Benchmarks</span>
          <div style={{ display: "flex", gap: 4 }}>
            {QUICK_BENCHMARKS.map((qb) => {
              const active = benchmarks.some((b) => b.kind === qb.spec.kind && b.value === qb.spec.value);
              return (
                <button
                  key={qb.id}
                  type="button"
                  className={`btn btn-sm ${active ? "btn-primary" : ""}`}
                  onClick={() => toggleBenchmark(qb.spec)}
                >
                  {qb.label}
                </button>
              );
            })}
          </div>
        </div>

        <StrategyTreeEditor
          tree={tree}
          onChange={handleTreeEdit}
          hoveredDate={hoveredDate}
          activeNodeIds={activeNodeIds}
          activeBranchLabel={activeInterval?.summary_label ?? null}
          canUndo={pastTrees.length > 0}
          canRedo={futureTrees.length > 0}
          onUndo={handleUndo}
          onRedo={handleRedo}
          availableSymbols={availableSymbols}
          baseCurrency={config.fx_enabled ? (config.base_currency ?? "USD") : "USD"}
        />

        <ConfigPanel config={config} onChange={onConfigChange} />
      </aside>

      {/* Right Main Canvas */}
      <section style={{ minWidth: 0, display: "flex", flexDirection: "column" }}>
        {!primary || !runResult ? (
          <div style={{ padding: 32, color: "var(--text-muted)" }}>
            Select a preset or customize your strategy tree on the left, then click <b>Run Backtest</b>.
          </div>
        ) : (
          <>
            <KpiRibbon
              metrics={primary.metrics}
              simulation={primary.simulation}
              inflationAdjusted={inflationAdjusted}
              currency={displayCurrency}
            />

            {provenanceDrift && provenanceDrift.length > 0 && (
              <div
                role="alert"
                style={{
                  margin: "10px 14px 0",
                  padding: "10px 14px",
                  borderRadius: 8,
                  border: "1px solid var(--warning)",
                  background: "color-mix(in srgb, var(--warning) 10%, var(--bg-surface-elevated))",
                  color: "var(--text-primary)",
                  fontSize: 12.5,
                }}
              >
                <b style={{ color: "var(--warning)" }}>Data provenance drift</b> — cached market data has changed
                since snapshot #{snapshotFingerprint?.slice(0, 8) ?? "unknown"}; re-run the backtest for results that
                match current data.
                <div style={{ marginTop: 2 }}>{provenanceDrift.join(" · ")}</div>
              </div>
            )}

            {diagnostics && diagnostics.blocked_entries > 0 && (
              <div
                role="alert"
                style={{
                  margin: "10px 14px 0",
                  padding: "10px 14px",
                  borderRadius: 8,
                  border: "1px solid var(--warning)",
                  background: "color-mix(in srgb, var(--warning) 10%, var(--bg-surface-elevated))",
                  color: "var(--text-primary)",
                  fontSize: 12.5,
                }}
              >
                <b style={{ color: "var(--warning)" }}>
                  {diagnostics.blocked_entries} entr{diagnostics.blocked_entries === 1 ? "y" : "ies"}{" "}
                  blocked
                </b>{" "}
                — planned buys were skipped because available capital was below the minimum required.
                {diagnostics.blocked_symbols.length > 0 && (
                  <div style={{ marginTop: 2 }}>
                    Affected symbols: {diagnostics.blocked_symbols.join(", ")}
                  </div>
                )}
                {diagnostics.min_required_capital !== null && (
                  <div style={{ marginTop: 2 }}>
                    Minimum capital needed per entry: {fmtCurrency(diagnostics.min_required_capital, false, displayCurrency)}
                  </div>
                )}
              </div>
            )}

            {/* Chart Sub-nav & Display Toggles */}
            <div
              className="no-print"
              style={{
                padding: "8px 14px",
                borderBottom: "1px solid var(--hairline)",
                background: "var(--bg-surface-elevated)",
                display: "flex",
                alignItems: "center",
                justifyContent: "space-between",
                flexWrap: "wrap",
                gap: 8,
              }}
            >
              <div className="segmented">
                {(
                  [
                    ["equity", "Equity & Drawdown"],
                    ["allocation", "Allocation"],
                    ["rolling", "Rolling, Monthly & Crises"],
                    ["risk", "Risk (VaR) & FX"],
                    ["ledger", "Trade Ledger"],
                  ] as [ResultSubTab, string][]
                ).map(([key, label]) => (
                  <button
                    key={key}
                    type="button"
                    className={subTab === key ? "active" : ""}
                    style={{ position: "relative" }}
                    onClick={() => setSubTab(key)}
                  >
                    <span style={{ position: "relative", zIndex: 1 }}>{label}</span>
                    {subTab === key && (
                      <motion.span
                        layoutId="workbench-subtab-indicator"
                        transition={{ type: "spring", stiffness: 520, damping: 38 }}
                        style={{
                          position: "absolute",
                          left: 0,
                          right: 0,
                          bottom: -1,
                          height: 2,
                          background: "var(--accent)",
                          pointerEvents: "none",
                        }}
                      />
                    )}
                  </button>
                ))}
              </div>

              <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                {hoveredDate && (
                  <span className="tag-pill accent mono-num">
                    Pointer: {hoveredDate} {activeInterval ? `· ${activeInterval.summary_label}` : ""}
                  </span>
                )}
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
                        layoutId="workbench-nominal-real"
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
                      Real (CPI)
                    </span>
                    {inflationAdjusted && (
                      <motion.span
                        layoutId="workbench-nominal-real"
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
                {subTab === "equity" && (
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
                          layoutId="workbench-linear-log"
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
                          layoutId="workbench-linear-log"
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
                )}
                <button
                  type="button"
                  className="btn btn-sm"
                  onClick={() => window.print()}
                  title="Print or Save One-Page Tear Sheet PDF"
                >
                  <Printer size={12} /> Tear Sheet
                </button>
              </div>
            </div>

            {subTab === "equity" && (
              <>
                <EquityDrawdownChart
                  dates={runResult.dates}
                  strategies={runResult.strategies}
                  benchmarks={runResult.benchmarks}
                  theme={theme}
                  inflationAdjusted={inflationAdjusted}
                  logScale={logScale}
                  onHoverDate={setHoveredDate}
                  crises={primary.crisis_breakdown}
                  focusRange={focusRange}
                  onFocusRange={setFocusRange}
                  currency={displayCurrency}
                />
                {hasHeatmapData && (
                  <div style={{ padding: "0 14px 14px" }}>
                    <div className="hairline-panel" style={{ padding: 12 }}>
                      <MonthlyReturnHeatmap
                        monthlyReturns={primary.simulation.monthly_returns}
                        dates={runResult.dates}
                        nav={primary.simulation.nav_nominal}
                        title="Monthly Returns Heatmap"
                      />
                    </div>
                  </div>
                )}
              </>
            )}

            {subTab === "allocation" && (
              <div style={{ padding: 14 }}>
                <div className="hairline-panel" style={{ padding: 12 }}>
                  <div className="section-kicker" style={{ marginBottom: 6 }}>
                    Historical Portfolio Weights (100% Stacked Area)
                  </div>
                  <AllocationChart
                    simulation={primary.simulation}
                    theme={theme}
                    onHoverDate={setHoveredDate}
                  />
                </div>
              </div>
            )}

            {subTab === "rolling" && (
              <RollingCrisisView
                result={primary}
                theme={theme}
                onZoomCrisis={(s, e) => {
                  setFocusRange([s, e]);
                  setSubTab("equity");
                }}
              />
            )}

            {subTab === "ledger" && (
              <LedgerTable
                ledger={primary.simulation.ledger}
                runId={runResult.run_id}
                fullRun={runResult}
                currency={displayCurrency}
              />
            )}

            {subTab === "risk" && (
              <RiskFxPanel riskVar={primary.risk_var} fxExposure={primary.fx_exposure} />
            )}

            {/* Printable One-Page Tear Sheet */}
            <div className="print-only" style={{ padding: "18px 20px" }}>
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "baseline", borderBottom: "2px solid #181816", paddingBottom: 8, marginBottom: 14 }}>
                <div>
                  <div className="section-kicker" style={{ color: "#64615A" }}>FOLIO BACKTEST TEAR SHEET</div>
                  <h1 className="serif-title" style={{ margin: "2px 0 0 0", fontSize: 22 }}>{strategyName}</h1>
                </div>
                <div className="mono-num" style={{ fontSize: 12, textAlign: "right" }}>
                  <div>{runResult.alignment_notice.effective_start_date} → {runResult.alignment_notice.effective_end_date}</div>
                  <div style={{ color: "#64615A" }}>Initial Capital {fmtCurrency(config.initial_capital, false, displayCurrency)}</div>
                </div>
              </div>

              <p style={{ fontSize: 11.5, color: "#64615A", margin: "0 0 12px 0" }}>
                {runResult.alignment_notice.message}
              </p>

              <div style={{ display: "grid", gridTemplateColumns: "repeat(4, 1fr)", gap: 8, marginBottom: 16 }}>
                {[
                  ["Ending (Nom / Real)", `${fmtCurrency(primary.metrics.ending_value_nominal, false, displayCurrency)} / ${fmtCurrency(primary.metrics.ending_value_real, false, displayCurrency)}`],
                  ["TWR CAGR (Nom / Real)", `${fmtPct(primary.metrics.twr_cagr_nominal, 2, true)} / ${fmtPct(primary.metrics.twr_cagr_real, 2, true)}`],
                  ["XIRR (Nom / Real)", `${fmtPct(primary.metrics.xirr_nominal, 2, true)} / ${fmtPct(primary.metrics.xirr_real, 2, true)}`],
                  ["Max Drawdown", `${fmtPct(primary.metrics.max_drawdown, 2)} (${primary.metrics.max_underwater_days}d)`],
                  ["Sharpe / Sortino / Calmar", `${fmtNum(primary.metrics.sharpe_ratio)} / ${fmtNum(primary.metrics.sortino_ratio)} / ${fmtNum(primary.metrics.calmar_ratio)}`],
                  ["Daily P/L Var (σ)", `${fmtVarianceUsd(primary.metrics.daily_pnl_variance, displayCurrency)} (±${fmtCurrency(primary.metrics.daily_pnl_std, false, displayCurrency)})`],
                  ["CVaR 95% / Skew", `${fmtPct(primary.metrics.cvar_95, 2)} / ${fmtNum(primary.metrics.return_skewness, 2)}`],
                  ["Turnover / Fees", `${fmtPct(primary.metrics.annualized_turnover, 1)} / ${fmtCurrency(primary.metrics.total_fees_slippage, false, displayCurrency)}`],
                ].map(([label, val]) => (
                  <div key={label} style={{ border: "1px solid #d6d1c4", padding: "6px 8px" }}>
                    <div style={{ fontSize: 10, color: "#64615A", textTransform: "uppercase" }}>{label}</div>
                    <div className="mono-num" style={{ fontSize: 12, fontWeight: 600, marginTop: 2 }}>{val}</div>
                  </div>
                ))}
              </div>

              {primary.crisis_breakdown.length > 0 && (
                <div style={{ marginBottom: 14 }}>
                  <div style={{ fontSize: 11, fontWeight: 600, textTransform: "uppercase", marginBottom: 4 }}>Historical Crisis Performance</div>
                  <table style={{ width: "100%", borderCollapse: "collapse", fontSize: 11 }}>
                    <thead>
                      <tr style={{ borderBottom: "1px solid #181816", textAlign: "left" }}>
                        <th style={{ padding: "4px 6px" }}>Regime</th>
                        <th style={{ padding: "4px 6px" }}>Window</th>
                        <th style={{ padding: "4px 6px", textAlign: "right" }}>Return</th>
                        <th style={{ padding: "4px 6px", textAlign: "right" }}>Max DD</th>
                        <th style={{ padding: "4px 6px", textAlign: "right" }}>Recovery</th>
                      </tr>
                    </thead>
                    <tbody>
                      {primary.crisis_breakdown.map((c) => (
                        <tr key={c.name} style={{ borderBottom: "1px solid #d6d1c4" }}>
                          <td style={{ padding: "4px 6px" }}>{c.name}</td>
                          <td className="mono-num" style={{ padding: "4px 6px" }}>{c.overlap_start} → {c.overlap_end}</td>
                          <td className="mono-num" style={{ padding: "4px 6px", textAlign: "right" }}>{fmtPct(c.total_return, 2, true)}</td>
                          <td className="mono-num" style={{ padding: "4px 6px", textAlign: "right" }}>{fmtPct(c.max_drawdown, 2)}</td>
                          <td className="mono-num" style={{ padding: "4px 6px", textAlign: "right" }}>{c.recovery_days !== null ? `${c.recovery_days}d` : "—"}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}

              <div>
                <div style={{ fontSize: 11, fontWeight: 600, textTransform: "uppercase", marginBottom: 4 }}>Annual Returns</div>
                <div className="mono-num" style={{ display: "flex", flexWrap: "wrap", gap: 8, fontSize: 11 }}>
                  {primary.calendar_matrix.map((row) => (
                    <span key={row.year} style={{ border: "1px solid #d6d1c4", padding: "3px 6px" }}>
                      {row.year}: <b>{fmtPct(row.annual_return, 1, true)}</b>
                    </span>
                  ))}
                </div>
              </div>
            </div>
          </>
        )}
      </section>
    </div>
  );
};
