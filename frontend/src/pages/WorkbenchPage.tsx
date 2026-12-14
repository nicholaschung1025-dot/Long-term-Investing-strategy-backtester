import React, { useMemo, useState } from "react";
import { Save } from "lucide-react";
import type {
  ActiveNodeInterval,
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
import { StrategyTreeEditor } from "../components/StrategyTreeEditor";
import { AllocationChart } from "../components/charts/AllocationChart";
import { EquityDrawdownChart } from "../components/charts/EquityDrawdownChart";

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
}

type ResultSubTab = "equity" | "allocation" | "rolling" | "ledger";

const QUICK_BENCHMARKS: { id: string; spec: BenchmarkSpec; label: string }[] = [
  { id: "SPY", spec: { kind: "ticker", value: "SPY", label: "SPY" }, label: "SPY" },
  { id: "QQQ", spec: { kind: "ticker", value: "QQQ", label: "QQQ" }, label: "QQQ" },
  { id: "60_40", spec: { kind: "preset", value: "preset_60_40", label: "60/40" }, label: "60/40" },
];

function findActiveInterval(intervals: ActiveNodeInterval[], date: string | null): ActiveNodeInterval | null {
  if (!date || intervals.length === 0) return null;
  let lo = 0;
  let hi = intervals.length - 1;
  while (lo <= hi) {
    const mid = (lo + hi) >> 1;
    const iv = intervals[mid];
    if (date < iv.start_date) {
      hi = mid - 1;
    } else if (date > iv.end_date) {
      lo = mid + 1;
    } else {
      return iv;
    }
  }
  return null;
}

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
}) => {
  const [subTab, setSubTab] = useState<ResultSubTab>("equity");
  const [inflationAdjusted, setInflationAdjusted] = useState(false);
  const [logScale, setLogScale] = useState(false);
  const [hoveredDate, setHoveredDate] = useState<string | null>(null);
  const [focusRange, setFocusRange] = useState<[string, string] | null>(null);

  const primary = runResult?.strategies?.[0] ?? null;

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

  return (
    <div className="workbench-split">
      {/* Left Rail: Living Strategy Tree + Parameters */}
      <aside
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
            alignItems: "center",
            gap: 8,
          }}
        >
          <input
            type="text"
            className="input serif-title"
            style={{ flex: 1, fontSize: 15, fontWeight: 600 }}
            value={strategyName}
            onChange={(e) => onStrategyNameChange(e.target.value)}
            aria-label="Strategy Name"
          />
          <button type="button" className="btn btn-sm" onClick={onSaveStrategy} disabled={isSaving}>
            <Save size={12} /> {isSaving ? "Saving..." : "Save"}
          </button>
        </div>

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
          onChange={onTreeChange}
          hoveredDate={hoveredDate}
          activeNodeIds={activeNodeIds}
          activeBranchLabel={activeInterval?.summary_label ?? null}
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
            />

            {/* Chart Sub-nav & Display Toggles */}
            <div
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
                    ["ledger", "Trade Ledger"],
                  ] as [ResultSubTab, string][]
                ).map(([key, label]) => (
                  <button
                    key={key}
                    type="button"
                    className={subTab === key ? "active" : ""}
                    onClick={() => setSubTab(key)}
                  >
                    {label}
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
                    onClick={() => setInflationAdjusted(false)}
                  >
                    Nominal
                  </button>
                  <button
                    type="button"
                    className={inflationAdjusted ? "active" : ""}
                    onClick={() => setInflationAdjusted(true)}
                  >
                    Real (CPI)
                  </button>
                </div>
                {subTab === "equity" && (
                  <div className="segmented">
                    <button
                      type="button"
                      className={!logScale ? "active" : ""}
                      onClick={() => setLogScale(false)}
                    >
                      Linear
                    </button>
                    <button
                      type="button"
                      className={logScale ? "active" : ""}
                      onClick={() => setLogScale(true)}
                    >
                      Log
                    </button>
                  </div>
                )}
              </div>
            </div>

            {subTab === "equity" && (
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
              />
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
              <LedgerTable ledger={primary.simulation.ledger} runId={runResult.run_id} fullRun={runResult} />
            )}
          </>
        )}
      </section>
    </div>
  );
};
