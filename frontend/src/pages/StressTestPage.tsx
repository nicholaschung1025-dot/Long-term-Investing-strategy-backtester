import React, { useEffect, useMemo, useRef, useState } from "react";
import { Activity, Loader2, Play, Sparkles } from "lucide-react";
import { api } from "../api/client";
import type {
  BacktestConfig,
  MonteCarloResult,
  StrategyNode,
  SweepAxisPayload,
  SweepMetric,
  SweepResult,
  ThemeMode,
} from "../api/types";
import { MonteCarloChart } from "../components/charts/MonteCarloChart";
import { SweepHeatmap } from "../components/charts/SweepHeatmap";
import { MultiStepLoader } from "../components/MultiStepLoader";
import { CONFIG_SWEEP_CANDIDATES, extractSweepableAstPaths } from "../utils/astPaths";
import { fmtCurrency } from "../utils/format";

interface StressTestPageProps {
  strategyName: string;
  tree: StrategyNode;
  config: BacktestConfig;
  offlineOnly: boolean;
  theme: ThemeMode;
}

export const StressTestPage: React.FC<StressTestPageProps> = ({
  strategyName,
  tree,
  config,
  offlineOnly,
  theme,
}) => {
  const [section, setSection] = useState<"mc" | "sweep">("mc");

  // Monte Carlo state (block_size is trading days: default 21)
  const [numSims, setNumSims] = useState(1000);
  const [horizonYears, setHorizonYears] = useState(30);
  const [blockSize, setBlockSize] = useState(21);
  const [seed, setSeed] = useState(42);
  const [mcReal, setMcReal] = useState(true);
  const [mcRunning, setMcRunning] = useState(false);
  const [mcError, setMcError] = useState<string | null>(null);
  const [mcResult, setMcResult] = useState<MonteCarloResult | null>(null);
  const [mcProgress, setMcProgress] = useState<{ completed: number; total: number } | null>(null);
  const [mcCancelling, setMcCancelling] = useState(false);
  const mcJobIdRef = useRef<string | null>(null);
  const sweepJobIdRef = useRef<string | null>(null);
  const runGenerationRef = useRef(0);

  // Sweep state
  const [metric, setMetric] = useState<SweepMetric>("sharpe_ratio");
  const [axis1Target, setAxis1Target] = useState<"ast" | "config">("config");
  const [axis1Path, setAxis1Path] = useState("rebalance.calendar");
  const [axis1ValuesText, setAxis1ValuesText] = useState("none, monthly, quarterly, annual");
  const [axis2Enabled, setAxis2Enabled] = useState(true);
  const [axis2Target, setAxis2Target] = useState<"ast" | "config">("config");
  const [axis2Path, setAxis2Path] = useState("friction.slippage_bps");
  const [axis2ValuesText, setAxis2ValuesText] = useState("0, 5, 10, 20");
  const [sweepRunning, setSweepRunning] = useState(false);
  const [sweepError, setSweepError] = useState<string | null>(null);
  const [sweepResult, setSweepResult] = useState<SweepResult | null>(null);
  const [sweepMetricRendered, setSweepMetricRendered] = useState<SweepMetric>("sharpe_ratio");
  const [sweepProgress, setSweepProgress] = useState<{ completed: number; total: number } | null>(null);
  const [sweepCancelling, setSweepCancelling] = useState(false);
  const cancelledRef = useRef(false);

  useEffect(() => {
    cancelledRef.current = false;
    return () => {
      cancelledRef.current = true;
    };
  }, []);

  useEffect(() => {
    runGenerationRef.current += 1;
    setMcResult(null);
    setSweepResult(null);
    setMcError(null);
    setSweepError(null);
  }, [strategyName, tree, config, offlineOnly]);

  const astCandidates = useMemo(() => extractSweepableAstPaths(tree), [tree]);
  const allCandidates = useMemo(() => [...astCandidates, ...CONFIG_SWEEP_CANDIDATES], [astCandidates]);

  const runMc = async () => {
    const generation = runGenerationRef.current;
    setMcRunning(true);
    setMcError(null);
    setMcProgress(null);
    try {
      let job = await api.startMonteCarloJob({
        tree,
        config,
        monte_carlo: {
          num_simulations: numSims,
          horizon_years: horizonYears,
          block_size: blockSize,
          random_seed: seed,
        },
        offline_only: offlineOnly,
      });
      mcJobIdRef.current = job.job_id;
      while (
        job.status === "running" &&
        !cancelledRef.current &&
        generation === runGenerationRef.current
      ) {
        setMcProgress({ completed: job.completed, total: job.total });
        await new Promise((resolve) => setTimeout(resolve, 250));
        if (cancelledRef.current || generation !== runGenerationRef.current) break;
        job = await api.getMonteCarloJob(job.job_id);
      }
      if (generation !== runGenerationRef.current) return;
      if (job.status === "cancelled") {
        if (!cancelledRef.current) setMcProgress({ completed: job.completed, total: job.total });
      } else if (!cancelledRef.current) {
        if (job.status === "error") {
          throw new Error(job.error || "Monte Carlo failed");
        }
        if (job.status === "done" && job.result) {
          setMcProgress({ completed: job.completed, total: job.total });
          setMcResult(job.result);
        }
      }
    } catch (e) {
      if (!cancelledRef.current && generation === runGenerationRef.current) {
        setMcError(e instanceof Error ? e.message : "Monte Carlo failed");
      }
    } finally {
      mcJobIdRef.current = null;
      if (!cancelledRef.current) {
        setMcRunning(false);
        setMcProgress(null);
      }
    }
  };

  const parseValues = (raw: string): (number | string)[] =>
    raw
      .split(",")
      .map((s) => s.trim())
      .filter(Boolean)
      .map((token) => {
        const n = Number(token);
        return !Number.isNaN(n) && token !== "" ? n : token;
      });

  const runSweep = async () => {
    const generation = runGenerationRef.current;
    setSweepRunning(true);
    setSweepError(null);
    setSweepProgress(null);
    try {
      const axes: SweepAxisPayload[] = [
        {
          target: axis1Target,
          path: axis1Path.trim(),
          label: axis1Path.trim(),
          values: parseValues(axis1ValuesText),
        },
      ];
      if (axis2Enabled) {
        axes.push({
          target: axis2Target,
          path: axis2Path.trim(),
          label: axis2Path.trim(),
          values: parseValues(axis2ValuesText),
        });
      }
      let job = await api.startSweepJob({
        tree,
        config,
        sweep: { axes, metric },
        offline_only: offlineOnly,
      });
      sweepJobIdRef.current = job.job_id;
      while (
        job.status === "running" &&
        !cancelledRef.current &&
        generation === runGenerationRef.current
      ) {
        setSweepProgress({ completed: job.completed, total: job.total });
        await new Promise((resolve) => setTimeout(resolve, 250));
        if (cancelledRef.current || generation !== runGenerationRef.current) break;
        job = await api.getSweepJob(job.job_id);
      }
      if (generation !== runGenerationRef.current) return;
      if (!cancelledRef.current) {
        if (job.status === "error") {
          throw new Error(job.error || "Parameter sweep failed");
        }
        if (job.status === "done" && job.result) {
          setSweepProgress({ completed: job.completed, total: job.total });
          setSweepMetricRendered(metric);
          setSweepResult(job.result);
        }
      }
    } catch (e) {
      if (!cancelledRef.current && generation === runGenerationRef.current) {
        setSweepError(e instanceof Error ? e.message : "Parameter sweep failed");
      }
    } finally {
      sweepJobIdRef.current = null;
      if (!cancelledRef.current) {
        setSweepRunning(false);
        setSweepProgress(null);
      }
    }
  };

  const handleCancelMc = async () => {
    const jobId = mcJobIdRef.current;
    if (!jobId || mcCancelling) return;
    setMcCancelling(true);
    setMcError(null);
    try {
      await api.cancelMonteCarloJob(jobId);
    } catch (e) {
      setMcError(e instanceof Error ? e.message : "Cancel Monte Carlo failed");
    } finally {
      setMcCancelling(false);
    }
  };

  const handleCancelSweep = async () => {
    const jobId = sweepJobIdRef.current;
    if (!jobId || sweepCancelling) return;
    setSweepCancelling(true);
    setSweepError(null);
    try {
      await api.cancelSweepJob(jobId);
    } catch (e) {
      setSweepError(e instanceof Error ? e.message : "Cancel sweep failed");
    } finally {
      setSweepCancelling(false);
    }
  };

  const survPct = mcResult ? Math.round(mcResult.fire_survival_rate) : null;
  const r = 22;
  const circ = 2 * Math.PI * r;

  return (
    <div style={{ padding: 16, display: "flex", flexDirection: "column", gap: 14 }}>
      <div
        style={{
          display: "flex",
          justifyContent: "space-between",
          alignItems: "center",
          flexWrap: "wrap",
          gap: 10,
        }}
      >
        <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
          <Activity size={16} color="var(--accent)" />
          <h2 className="serif-title" style={{ margin: 0, fontSize: 19 }}>
            Stress Test — {strategyName}
          </h2>
        </div>

        <div className="segmented">
          <button type="button" className={section === "mc" ? "active" : ""} onClick={() => setSection("mc")}>
            Monte Carlo & FIRE Survival
          </button>
          <button type="button" className={section === "sweep" ? "active" : ""} onClick={() => setSection("sweep")}>
            Parameter Sensitivity (2D / 3D)
          </button>
        </div>
      </div>

      {section === "mc" && (
        <>
          <div
            className="hairline-panel"
            style={{
              padding: 14,
              display: "flex",
              alignItems: "flex-end",
              justifyContent: "space-between",
              flexWrap: "wrap",
              gap: 12,
            }}
          >
            <div style={{ display: "flex", gap: 12, flexWrap: "wrap" }}>
              <label style={{ display: "flex", flexDirection: "column", gap: 4, fontSize: 12 }}>
                <span className="section-kicker">Paths</span>
                <input
                  type="number"
                  min={100}
                  max={5000}
                  step={100}
                  className="input mono-num"
                  style={{ width: 90 }}
                  value={numSims}
                  onChange={(e) => setNumSims(Math.max(100, Math.min(5000, Number(e.target.value) || 500)))}
                />
              </label>
              <label style={{ display: "flex", flexDirection: "column", gap: 4, fontSize: 12 }}>
                <span className="section-kicker">Horizon (Yrs)</span>
                <input
                  type="number"
                  min={1}
                  max={50}
                  className="input mono-num"
                  style={{ width: 84 }}
                  value={horizonYears}
                  onChange={(e) => setHorizonYears(Math.max(1, Math.min(50, Number(e.target.value) || 30)))}
                />
              </label>
              <label style={{ display: "flex", flexDirection: "column", gap: 4, fontSize: 12 }}>
                <span className="section-kicker">Block Size (Days)</span>
                <input
                  type="number"
                  min={1}
                  max={252}
                  className="input mono-num"
                  style={{ width: 98 }}
                  value={blockSize}
                  onChange={(e) => setBlockSize(Math.max(1, Math.min(252, Number(e.target.value) || 21)))}
                />
              </label>
              <label style={{ display: "flex", flexDirection: "column", gap: 4, fontSize: 12 }}>
                <span className="section-kicker">Seed</span>
                <input
                  type="number"
                  className="input mono-num"
                  style={{ width: 78 }}
                  value={seed}
                  onChange={(e) => setSeed(Number(e.target.value) || 42)}
                />
              </label>
            </div>

            <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
              <div className="segmented">
                <button type="button" className={!mcReal ? "active" : ""} onClick={() => setMcReal(false)}>
                  Nominal
                </button>
                <button type="button" className={mcReal ? "active" : ""} onClick={() => setMcReal(true)}>
                  Real (CPI)
                </button>
              </div>
              <button type="button" className="btn btn-primary" onClick={runMc} disabled={mcRunning}>
                {mcRunning ? <Loader2 size={14} /> : <Play size={14} />}
                <span>{mcRunning ? "Simulating..." : "Run Monte Carlo"}</span>
              </button>
            </div>
          </div>

          {mcError && <div style={{ color: "var(--negative)", fontSize: 13 }}>{mcError}</div>}

          <MultiStepLoader
            active={mcRunning}
            title="Running Monte Carlo"
            steps={["Aligning historical return blocks", "Sampling bootstrap paths", "Computing percentile envelopes & success rate"]}
            progress={mcProgress}
            onCancel={handleCancelMc}
            cancelDisabled={mcCancelling}
          />

          {mcResult && (
            <>
              <div
                className="hairline-panel"
                style={{
                  display: "grid",
                  gridTemplateColumns: "repeat(auto-fit, minmax(180px, 1fr))",
                }}
              >
                <div
                  style={{
                    padding: 14,
                    borderRight: "1px solid var(--hairline)",
                    display: "flex",
                    alignItems: "center",
                    gap: 12,
                  }}
                >
                  <svg width={56} height={56} viewBox="0 0 56 56">
                    <circle cx={28} cy={28} r={r} fill="none" stroke="var(--hairline)" strokeWidth={4} />
                    <circle
                      cx={28}
                      cy={28}
                      r={r}
                      fill="none"
                      stroke={
                        (survPct ?? 0) >= 85
                          ? "var(--positive)"
                          : (survPct ?? 0) >= 65
                            ? "var(--warning)"
                            : "var(--negative)"
                      }
                      strokeWidth={4}
                      strokeDasharray={circ}
                      strokeDashoffset={circ * (1 - Math.max(0, Math.min(1, mcResult.fire_survival_rate / 100)))}
                      strokeLinecap="round"
                      transform="rotate(-90 28 28)"
                    />
                  </svg>
                  <div>
                    <div className="section-kicker">FIRE Survival Rate</div>
                    <div className="mono-num" style={{ fontSize: 22, fontWeight: 600 }}>
                      {mcResult.fire_survival_rate.toFixed(1)}%
                    </div>
                  </div>
                </div>

                <div style={{ padding: 14, borderRight: "1px solid var(--hairline)" }}>
                  <div className="section-kicker">Terminal P10 (Real)</div>
                  <div className="mono-num" style={{ fontSize: 20, fontWeight: 600, marginTop: 4 }}>
                    {fmtCurrency(mcResult.p10_terminal_real, false, config.fx_enabled ? config.base_currency ?? "USD" : "USD")}
                  </div>
                </div>
                <div style={{ padding: 14, borderRight: "1px solid var(--hairline)" }}>
                  <div className="section-kicker">Terminal P50 Median (Real)</div>
                  <div
                    className="mono-num"
                    style={{ fontSize: 20, fontWeight: 600, marginTop: 4, color: "var(--positive)" }}
                  >
                    {fmtCurrency(mcResult.median_terminal_real, false, config.fx_enabled ? config.base_currency ?? "USD" : "USD")}
                  </div>
                </div>
                <div style={{ padding: 14 }}>
                  <div className="section-kicker">Terminal P50 (Nominal)</div>
                  <div className="mono-num" style={{ fontSize: 20, fontWeight: 600, marginTop: 4 }}>
                    {fmtCurrency(mcResult.median_terminal_nominal, false, config.fx_enabled ? config.base_currency ?? "USD" : "USD")}
                  </div>
                </div>
              </div>

              <MonteCarloChart
                result={mcResult}
                theme={theme}
                inflationAdjusted={mcReal}
                currency={config.fx_enabled ? (config.base_currency ?? "USD") : "USD"}
              />
            </>
          )}
        </>
      )}

      {section === "sweep" && (
        <>
          <div className="hairline-panel" style={{ padding: 14, display: "flex", flexDirection: "column", gap: 10 }}>
            <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", flexWrap: "wrap", gap: 10 }}>
              <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                <span className="section-kicker">Target Metric</span>
                <select
                  className="select"
                  value={metric}
                  onChange={(e) => setMetric(e.target.value as SweepMetric)}
                >
                  <option value="sharpe_ratio">Sharpe Ratio</option>
                  <option value="twr_cagr_nominal">TWR CAGR (Nominal)</option>
                  <option value="calmar_ratio">Calmar Ratio</option>
                  <option value="max_drawdown">Max Drawdown</option>
                  <option value="xirr_nominal">XIRR (Nominal)</option>
                </select>
                <button
                  type="button"
                  className="btn btn-sm"
                  onClick={() => {
                    setAxis1Target("config");
                    setAxis1Path("rebalance.calendar");
                    setAxis1ValuesText("none, monthly, quarterly, annual");
                    setAxis2Enabled(true);
                    setAxis2Target("config");
                    setAxis2Path("friction.slippage_bps");
                    setAxis2ValuesText("0, 5, 10, 20");
                  }}
                >
                  <Sparkles size={11} /> Config Matrix Preset
                </button>
              </div>

              <button type="button" className="btn btn-primary" onClick={runSweep} disabled={sweepRunning}>
                {sweepRunning ? <Loader2 size={14} /> : <Play size={14} />}
                <span>{sweepRunning ? "Sweeping..." : "Run Sensitivity Sweep"}</span>
              </button>
            </div>

            <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(320px, 1fr))", gap: 10 }}>
              <div style={{ padding: 10, border: "1px solid var(--hairline)", borderRadius: "var(--radius-sm)" }}>
                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 6, marginBottom: 6 }}>
                  <span className="section-kicker">Axis 1 (X)</span>
                  <select
                    aria-label="Axis 1 detected parameter"
                    className="select"
                    style={{ maxWidth: 210, height: 24, fontSize: 11.5 }}
                    value=""
                    onChange={(e) => {
                      const picked = allCandidates[Number(e.target.value)];
                      if (!picked) return;
                      setAxis1Target(picked.target);
                      setAxis1Path(picked.path);
                      setAxis1ValuesText(picked.suggestedValues);
                    }}
                  >
                    <option value="">Quick pick AST / Config...</option>
                    {allCandidates.map((c, idx) => (
                      <option key={`${c.target}:${c.path}`} value={idx}>
                        {c.label}
                      </option>
                    ))}
                  </select>
                </div>
                <div style={{ display: "flex", gap: 6, marginBottom: 6 }}>
                  <select
                    className="select"
                    value={axis1Target}
                    onChange={(e) => setAxis1Target(e.target.value as "ast" | "config")}
                  >
                    <option value="config">config</option>
                    <option value="ast">ast</option>
                  </select>
                  <input
                    type="text"
                    className="input mono-num"
                    style={{ flex: 1 }}
                    value={axis1Path}
                    onChange={(e) => setAxis1Path(e.target.value)}
                    placeholder="rebalance.calendar"
                  />
                </div>
                <input
                  type="text"
                  className="input mono-num"
                  style={{ width: "100%" }}
                  value={axis1ValuesText}
                  onChange={(e) => setAxis1ValuesText(e.target.value)}
                  placeholder="none, monthly, quarterly, annual"
                />
              </div>

              <div style={{ padding: 10, border: "1px solid var(--hairline)", borderRadius: "var(--radius-sm)" }}>
                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 6, marginBottom: 6 }}>
                  <span className="section-kicker">Axis 2 (Y)</span>
                  <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                    <select
                      aria-label="Axis 2 detected parameter"
                      className="select"
                      disabled={!axis2Enabled}
                      style={{ maxWidth: 170, height: 24, fontSize: 11.5 }}
                      value=""
                      onChange={(e) => {
                        const picked = allCandidates[Number(e.target.value)];
                        if (!picked) return;
                        setAxis2Target(picked.target);
                        setAxis2Path(picked.path);
                        setAxis2ValuesText(picked.suggestedValues);
                      }}
                    >
                      <option value="">Quick pick...</option>
                      {allCandidates.map((c, idx) => (
                        <option key={`${c.target}:${c.path}`} value={idx}>
                          {c.label}
                        </option>
                      ))}
                    </select>
                    <label style={{ fontSize: 12, display: "inline-flex", alignItems: "center", gap: 4 }}>
                      <input type="checkbox" checked={axis2Enabled} onChange={(e) => setAxis2Enabled(e.target.checked)} />
                      2D / 3D
                    </label>
                  </div>
                </div>
                <div style={{ display: "flex", gap: 6, marginBottom: 6 }}>
                  <select
                    className="select"
                    disabled={!axis2Enabled}
                    value={axis2Target}
                    onChange={(e) => setAxis2Target(e.target.value as "ast" | "config")}
                  >
                    <option value="config">config</option>
                    <option value="ast">ast</option>
                  </select>
                  <input
                    type="text"
                    className="input mono-num"
                    disabled={!axis2Enabled}
                    style={{ flex: 1 }}
                    value={axis2Path}
                    onChange={(e) => setAxis2Path(e.target.value)}
                    placeholder="friction.slippage_bps"
                  />
                </div>
                <input
                  type="text"
                  className="input mono-num"
                  disabled={!axis2Enabled}
                  style={{ width: "100%" }}
                  value={axis2ValuesText}
                  onChange={(e) => setAxis2ValuesText(e.target.value)}
                  placeholder="0, 5, 10, 20"
                />
              </div>
            </div>

            {sweepError && <div style={{ color: "var(--negative)", fontSize: 12.5 }}>{sweepError}</div>}
          </div>

          <MultiStepLoader
            active={sweepRunning}
            title="Running Parameter Sweep"
            steps={["Validating parameter grid & warmup", "Simulating parameter combinations", "Aggregating metric heatmap & best combo"]}
            progress={sweepProgress}
            onCancel={handleCancelSweep}
            cancelDisabled={sweepCancelling}
          />

          {sweepResult && <SweepHeatmap result={sweepResult} metric={sweepMetricRendered} theme={theme} />}
        </>
      )}
    </div>
  );
};
