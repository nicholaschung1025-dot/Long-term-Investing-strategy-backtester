import React, { useEffect, useRef, useState } from "react";
import { AnimatePresence, motion } from "framer-motion";
import type { MetricsSummary, SimulationResult } from "../api/types";
import { downsampleIndices, fmtCurrency, fmtNum, fmtPct, fmtVarianceUsd } from "../utils/format";

function useRollingNumber(target: number | null | undefined, durationMs = 360): number | null {
  const [val, setVal] = useState<number | null>(target ?? null);
  const prevRef = useRef<number>(target ?? 0);

  useEffect(() => {
    if (target === null || target === undefined || !Number.isFinite(target)) {
      setVal(null);
      return;
    }
    const reduced = window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
    if (reduced) {
      prevRef.current = target;
      setVal(target);
      return;
    }
    const startVal = prevRef.current;
    const startTime = performance.now();
    let raf = 0;

    const tick = (now: number) => {
      const p = Math.min(1, (now - startTime) / durationMs);
      const eased = 1 - Math.pow(1 - p, 3);
      const current = startVal + (target - startVal) * eased;
      setVal(current);
      if (p < 1) {
        raf = requestAnimationFrame(tick);
      } else {
        prevRef.current = target;
        setVal(target);
      }
    };
    raf = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(raf);
  }, [target, durationMs]);

  return val;
}

interface SparklineProps {
  values: number[];
  stroke: string;
  fill?: string;
}

const MicroSparkline: React.FC<SparklineProps> = ({ values, stroke, fill }) => {
  if (values.length < 2) return null;
  const idx = downsampleIndices(values.length, 44);
  const pts = idx.map((i) => values[i]);
  const min = Math.min(...pts);
  const max = Math.max(...pts);
  const span = max - min || 1;
  const w = 96;
  const h = 24;
  const coords = pts.map((v, i) => {
    const x = (i / (pts.length - 1)) * w;
    const y = h - 2 - ((v - min) / span) * (h - 4);
    return `${x.toFixed(1)},${y.toFixed(1)}`;
  });
  const linePath = `M ${coords.join(" L ")}`;
  const areaPath = `${linePath} L ${w},${h} L 0,${h} Z`;
  return (
    <svg width={w} height={h} viewBox={`0 0 ${w} ${h}`} aria-hidden="true" style={{ display: "block" }}>
      {fill && <path d={areaPath} fill={fill} />}
      <path d={linePath} fill="none" stroke={stroke} strokeWidth={1.5} strokeLinejoin="round" />
    </svg>
  );
};

const KpiHoverGlow: React.FC<{ active: boolean }> = ({ active }) => (
  <AnimatePresence>
    {active && (
      <motion.span
        layoutId="kpi-card-hover"
        initial={{ opacity: 0 }}
        animate={{ opacity: 1 }}
        exit={{ opacity: 0 }}
        transition={{ type: "spring", stiffness: 460, damping: 36 }}
        style={{
          position: "absolute",
          inset: 0,
          borderRadius: "var(--radius-md)",
          background: "var(--accent-tint)",
          border: "1px solid color-mix(in srgb, var(--accent) 28%, transparent)",
          pointerEvents: "none",
          zIndex: 0,
        }}
      />
    )}
  </AnimatePresence>
);

interface KpiRibbonProps {
  metrics: MetricsSummary;
  simulation?: SimulationResult;
  inflationAdjusted: boolean;
  survivalRate?: number | null;
  currency?: string;
}

export const KpiRibbon: React.FC<KpiRibbonProps> = ({
  metrics,
  simulation,
  inflationAdjusted,
  survivalRate,
  currency = "USD",
}) => {
  const endingTarget = inflationAdjusted ? metrics.ending_value_real : metrics.ending_value_nominal;
  const cagrTarget = inflationAdjusted ? metrics.twr_cagr_real : metrics.twr_cagr_nominal;
  const totalTarget = inflationAdjusted ? metrics.twr_total_real : metrics.twr_total_nominal;
  const xirrTarget = inflationAdjusted ? metrics.xirr_real : metrics.xirr_nominal;

  const animEnding = useRollingNumber(endingTarget);
  const animCagr = useRollingNumber(cagrTarget);
  const animXirr = useRollingNumber(xirrTarget);
  const animMdd = useRollingNumber(metrics.max_drawdown);
  const animSharpe = useRollingNumber(metrics.sharpe_ratio);
  const animPnlVar = useRollingNumber(metrics.daily_pnl_variance ?? 0);

  // Flash KPI cells when a new backtest result arrives (skip initial mount).
  const [isFlashing, setIsFlashing] = useState(false);
  const mountedRef = useRef(false);
  useEffect(() => {
    if (!mountedRef.current) {
      mountedRef.current = true;
      return;
    }
    if (window.matchMedia?.("(prefers-reduced-motion: reduce)").matches) return;
    setIsFlashing(true);
    const timer = window.setTimeout(() => setIsFlashing(false), 300);
    return () => window.clearTimeout(timer);
  }, [metrics]);

  // Aceternity-style shared hover highlight across KPI cards.
  const [hoveredIdx, setHoveredIdx] = useState<number | null>(null);

  const navSeries = simulation
    ? inflationAdjusted
      ? simulation.nav_real
      : simulation.nav_nominal
    : [];

  const ddSeries = React.useMemo(() => {
    if (!simulation || simulation.twr_index.length === 0) return [];
    let peak = simulation.twr_index[0];
    return simulation.twr_index.map((v) => {
      if (v > peak) peak = v;
      return peak > 0 ? v / peak - 1 : 0;
    });
  }, [simulation]);

  const survPct = survivalRate !== null && survivalRate !== undefined ? Math.round(survivalRate * 100) : null;
  const ringR = 17;
  const ringCirc = 2 * Math.PI * ringR;
  const ringOffset = survPct !== null ? ringCirc * (1 - Math.max(0, Math.min(1, survivalRate ?? 0))) : 0;

  return (
    <div
      style={{
        display: "grid",
        gridTemplateColumns: "repeat(auto-fit, minmax(210px, 1fr))",
        background: "var(--bg-surface-elevated)",
      }}
    >
      {/* 1. Ending Value */}
      <div
        className={`kpi-cell${isFlashing ? " kpi-refresh-flash" : ""}`}
        onMouseEnter={() => setHoveredIdx(0)}
        onMouseLeave={() => setHoveredIdx(null)}
        style={{
          position: "relative",
          padding: "12px 16px",
          borderRight: "1px solid var(--hairline)",
          borderBottom: "1px solid var(--hairline)",
        }}
      >
        <div style={{ position: "relative", zIndex: 1 }}>
        <div className="section-kicker" style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
          <span>Ending Value ({inflationAdjusted ? "Real" : "Nominal"})</span>
        </div>
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-end", marginTop: 4, gap: 8 }}>
          <div>
            <div className="mono-num" style={{ fontSize: 20, fontWeight: 600 }}>
              {fmtCurrency(animEnding, false, currency)}
            </div>
            <div className="mono-num" style={{ fontSize: 11, color: "var(--text-muted)", marginTop: 2 }}>
              In {fmtCurrency(metrics.total_contributed, true, currency)} · Out {fmtCurrency(metrics.total_withdrawn, true, currency)}
            </div>
          </div>
          <MicroSparkline values={navSeries} stroke="var(--series-primary)" fill="var(--accent-tint)" />
        </div>
        </div>
        <KpiHoverGlow active={hoveredIdx === 0} />
      </div>

      {/* 2. TWR CAGR */}
      <div
        className={`kpi-cell${isFlashing ? " kpi-refresh-flash" : ""}`}
        onMouseEnter={() => setHoveredIdx(1)}
        onMouseLeave={() => setHoveredIdx(null)}
        style={{
          position: "relative",
          padding: "12px 16px",
          borderRight: "1px solid var(--hairline)",
          borderBottom: "1px solid var(--hairline)",
        }}
      >
        <div style={{ position: "relative", zIndex: 1 }}>
        <div className="section-kicker">TWR CAGR ({inflationAdjusted ? "Real" : "Nominal"})</div>
        <div
          className="mono-num"
          style={{
            fontSize: 20,
            fontWeight: 600,
            marginTop: 4,
            color: (cagrTarget ?? 0) >= 0 ? "var(--positive)" : "var(--negative)",
          }}
        >
          {fmtPct(animCagr, 2, true)}
        </div>
        <div className="mono-num" style={{ fontSize: 11, color: "var(--text-muted)", marginTop: 2 }}>
          Total {fmtPct(totalTarget, 1, true)} · Vol {fmtPct(metrics.annualized_volatility, 2)}
        </div>
        </div>
        <KpiHoverGlow active={hoveredIdx === 1} />
      </div>

      {/* 3. XIRR */}
      <div
        className={`kpi-cell${isFlashing ? " kpi-refresh-flash" : ""}`}
        onMouseEnter={() => setHoveredIdx(2)}
        onMouseLeave={() => setHoveredIdx(null)}
        style={{
          position: "relative",
          padding: "12px 16px",
          borderRight: "1px solid var(--hairline)",
          borderBottom: "1px solid var(--hairline)",
        }}
      >
        <div style={{ position: "relative", zIndex: 1 }}>
        <div className="section-kicker">Money-Weighted XIRR</div>
        <div className="mono-num" style={{ fontSize: 20, fontWeight: 600, marginTop: 4 }}>
          {fmtPct(animXirr, 2, true)}
        </div>
        <div className="mono-num" style={{ fontSize: 11, color: "var(--text-muted)", marginTop: 2 }}>
          Net Div {fmtCurrency(metrics.net_dividends, true, currency)} · Tax {fmtCurrency(metrics.dividend_tax_paid, true, currency)}
        </div>
        </div>
        <KpiHoverGlow active={hoveredIdx === 2} />
      </div>

      {/* 4. Max Drawdown */}
      <div
        className={`kpi-cell${isFlashing ? " kpi-refresh-flash" : ""}`}
        onMouseEnter={() => setHoveredIdx(3)}
        onMouseLeave={() => setHoveredIdx(null)}
        style={{
          position: "relative",
          padding: "12px 16px",
          borderRight: "1px solid var(--hairline)",
          borderBottom: "1px solid var(--hairline)",
        }}
      >
        <div style={{ position: "relative", zIndex: 1 }}>
        <div className="section-kicker">Max Drawdown</div>
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-end", marginTop: 4, gap: 8 }}>
          <div>
            <div className="mono-num" style={{ fontSize: 20, fontWeight: 600, color: "var(--negative)" }}>
              {fmtPct(animMdd, 2)}
            </div>
            <div className="mono-num" style={{ fontSize: 11, color: "var(--text-muted)", marginTop: 2 }}>
              {metrics.mdd_trough_date ?? "—"} · {metrics.max_underwater_days} trading days underwater
            </div>
          </div>
          <MicroSparkline values={ddSeries} stroke="var(--series-drawdown)" fill="var(--series-drawdown-fill)" />
        </div>
        </div>
        <KpiHoverGlow active={hoveredIdx === 3} />
      </div>

      {/* 5. Risk-Adjusted & Friction */}
      <div
        className={`kpi-cell${isFlashing ? " kpi-refresh-flash" : ""}`}
        onMouseEnter={() => setHoveredIdx(4)}
        onMouseLeave={() => setHoveredIdx(null)}
        style={{
          position: "relative",
          padding: "12px 16px",
          borderRight: "1px solid var(--hairline)",
          borderBottom: "1px solid var(--hairline)",
        }}
      >
        <div style={{ position: "relative", zIndex: 1 }}>
        <div className="section-kicker">Sharpe · Sortino · Turnover</div>
        <div className="mono-num" style={{ fontSize: 20, fontWeight: 600, marginTop: 4 }}>
          {fmtNum(animSharpe)} <span style={{ fontSize: 13, color: "var(--text-muted)", fontWeight: 400 }}>/ {fmtNum(metrics.sortino_ratio)}</span>
        </div>
        <div className="mono-num" style={{ fontSize: 11, color: "var(--text-muted)", marginTop: 2 }}>
          Calmar {fmtNum(metrics.calmar_ratio)} · Turn {fmtPct(metrics.annualized_turnover, 1)} · Fees {fmtCurrency(metrics.total_fees_slippage, true, currency)}
        </div>
        </div>
        <KpiHoverGlow active={hoveredIdx === 4} />
      </div>

      {/* 6. Variance of Daily P/L & Tail Risk */}
      <div
        className={`kpi-cell${isFlashing ? " kpi-refresh-flash" : ""}`}
        onMouseEnter={() => setHoveredIdx(5)}
        onMouseLeave={() => setHoveredIdx(null)}
        style={{
          position: "relative",
          padding: "12px 16px",
          borderRight: "1px solid var(--hairline)",
          borderBottom: "1px solid var(--hairline)",
        }}
        title={`Exact Daily P/L Variance: ${(metrics.daily_pnl_variance ?? 0).toLocaleString("en-US", { maximumFractionDigits: 2 })} ${currency}² | Daily Ret Var: ${((metrics.daily_return_variance ?? 0) * 1e8).toFixed(4)} bps² | CVaR 95%: ${fmtPct(metrics.cvar_95 ?? 0, 2)} | Skewness: ${metrics.return_skewness !== null && metrics.return_skewness !== undefined ? metrics.return_skewness.toFixed(2) : "—"}`}
      >
        <div style={{ position: "relative", zIndex: 1 }}>
        <div className="section-kicker">P/L Variance · CVaR 95%</div>
        <div className="mono-num" style={{ fontSize: 20, fontWeight: 600, marginTop: 4 }}>
          {fmtVarianceUsd(animPnlVar, currency)}
        </div>
        <div className="mono-num" style={{ fontSize: 11, color: "var(--text-muted)", marginTop: 2 }}>
          Daily σ ±{fmtCurrency(metrics.daily_pnl_std ?? 0, false, currency)} · CVaR95 {fmtPct(metrics.cvar_95 ?? 0, 2)}
        </div>
        </div>
        <KpiHoverGlow active={hoveredIdx === 5} />
      </div>

      {/* 7. Optional FIRE Survival Rate Ring */}
      {survPct !== null && (
        <div
          className={`kpi-cell${isFlashing ? " kpi-refresh-flash" : ""}`}
          onMouseEnter={() => setHoveredIdx(6)}
          onMouseLeave={() => setHoveredIdx(null)}
          style={{
            position: "relative",
            padding: "12px 16px",
            borderBottom: "1px solid var(--hairline)",
            display: "flex",
            alignItems: "center",
            gap: 12,
          }}
        >
        <div style={{ position: "relative", zIndex: 1, display: "flex", alignItems: "center", gap: 12, width: "100%" }}>
          <svg width={44} height={44} viewBox="0 0 44 44" aria-label={`Survival Rate ${survPct}%`}>
            <circle cx={22} cy={22} r={ringR} fill="none" stroke="var(--hairline)" strokeWidth={3.5} />
            <circle
              cx={22}
              cy={22}
              r={ringR}
              fill="none"
              stroke={survPct >= 85 ? "var(--positive)" : survPct >= 65 ? "var(--warning)" : "var(--negative)"}
              strokeWidth={3.5}
              strokeDasharray={ringCirc}
              strokeDashoffset={ringOffset}
              strokeLinecap="round"
              transform="rotate(-90 22 22)"
              style={{ transition: "stroke-dashoffset 450ms ease" }}
            />
          </svg>
          <div>
            <div className="section-kicker">FIRE Survival Rate</div>
            <div className="mono-num" style={{ fontSize: 20, fontWeight: 600 }}>
              {survPct}%
            </div>
          </div>
        </div>
        <KpiHoverGlow active={hoveredIdx === 6} />
      </div>
      )}
    </div>
  );
};
