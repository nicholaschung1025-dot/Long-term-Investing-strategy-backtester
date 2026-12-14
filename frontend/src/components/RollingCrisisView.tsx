import React, { useMemo, useState } from "react";
import type * as echarts from "echarts";
import type { RollingWindowStats, SingleStrategyResult, ThemeMode } from "../api/types";
import { fmtPct, getChartTokens } from "../utils/format";
import { EChartBox } from "./charts/EChartBox";

interface RollingCrisisViewProps {
  result: SingleStrategyResult;
  theme: ThemeMode;
  onZoomCrisis?: (start: string, end: string) => void;
}

const MONTH_NAMES = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
type RollingKey = "1Y" | "3Y" | "5Y" | "10Y";
const ROLLING_KEYS: RollingKey[] = ["1Y", "3Y", "5Y", "10Y"];

export const RollingCrisisView: React.FC<RollingCrisisViewProps> = ({ result, theme, onZoomCrisis }) => {
  const [win, setWin] = useState<RollingKey>("3Y");
  const rollingVal = result.rolling_returns[win];

  const rollingOption = useMemo<echarts.EChartsCoreOption | null>(() => {
    const covered = ROLLING_KEYS.map((k) => {
      const item = result.rolling_returns[k];
      return item && item !== "insufficient_history" ? { key: k, stats: item } : null;
    }).filter((x): x is { key: RollingKey; stats: RollingWindowStats } => x !== null);

    if (!covered.length) return null;
    const tokens = getChartTokens(theme);

    return {
      animationDuration: 300,
      backgroundColor: "transparent",
      tooltip: {
        trigger: "axis",
        backgroundColor: tokens.bgFrosted,
        borderColor: tokens.hairline,
        textStyle: { color: tokens.textPrimary, fontFamily: tokens.fontMono, fontSize: 11.5 },
        formatter: (params: unknown) => {
          const items = Array.isArray(params) ? params : [];
          if (!items.length) return "";
          const label = items[0].axisValueLabel;
          return [
            `<div style="font-weight:600;margin-bottom:4px">${label} Rolling Horizon</div>`,
            ...items.map(
              (it) =>
                `<div style="display:flex;justify-content:space-between;gap:14px"><span>${it.marker}${it.seriesName}</span><b>${Number(it.value).toFixed(2)}%</b></div>`,
            ),
          ].join("");
        },
      },
      legend: {
        top: 2,
        left: 8,
        textStyle: { color: tokens.textMuted, fontFamily: tokens.fontSans, fontSize: 11.5 },
      },
      grid: { left: 54, right: 20, top: 34, bottom: 26 },
      xAxis: {
        type: "category",
        data: covered.map((c) => c.key),
        axisLine: { lineStyle: { color: tokens.hairline } },
        axisLabel: { color: tokens.textMuted, fontFamily: tokens.fontMono, fontSize: 11 },
      },
      yAxis: {
        type: "value",
        splitLine: { lineStyle: { color: tokens.chartGrid } },
        axisLabel: { color: tokens.textMuted, fontFamily: tokens.fontMono, fontSize: 10.5, formatter: "{value}%" },
      },
      series: [
        {
          name: "Min",
          type: "bar",
          itemStyle: { color: tokens.negative },
          data: covered.map((c) => Number((c.stats.min * 100).toFixed(2))),
        },
        {
          name: "P10",
          type: "bar",
          itemStyle: { color: tokens.seriesMarker },
          data: covered.map((c) => Number((c.stats.p10 * 100).toFixed(2))),
        },
        {
          name: "Median",
          type: "bar",
          itemStyle: { color: tokens.seriesPrimary },
          data: covered.map((c) => Number((c.stats.median * 100).toFixed(2))),
        },
        {
          name: "P90",
          type: "bar",
          itemStyle: { color: tokens.palette[1] },
          data: covered.map((c) => Number((c.stats.p90 * 100).toFixed(2))),
        },
        {
          name: "Max",
          type: "bar",
          itemStyle: { color: tokens.positive },
          data: covered.map((c) => Number((c.stats.max * 100).toFixed(2))),
        },
      ],
    };
  }, [result.rolling_returns, theme]);

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 16, padding: 14 }}>
      {/* 1. Rolling Returns */}
      <div className="hairline-panel" style={{ padding: 14 }}>
        <div
          style={{
            display: "flex",
            alignItems: "center",
            justifyContent: "space-between",
            flexWrap: "wrap",
            gap: 8,
            marginBottom: 10,
          }}
        >
          <div>
            <div className="section-kicker">Rolling Annualized Return Quantiles (TWR)</div>
          </div>
          <div className="segmented">
            {ROLLING_KEYS.map((k) => (
              <button key={k} type="button" className={win === k ? "active" : ""} onClick={() => setWin(k)}>
                {k}
              </button>
            ))}
          </div>
        </div>

        {!rollingVal || rollingVal === "insufficient_history" ? (
          <div style={{ padding: "12px 0", color: "var(--text-muted)", fontSize: 13 }}>
            Insufficient history for a {win} rolling window inside the selected date range.
          </div>
        ) : (
          <div
            className="mono-num"
            style={{ display: "flex", gap: 18, flexWrap: "wrap", fontSize: 12, marginBottom: 10 }}
          >
            <span>
              Min: <b style={{ color: "var(--negative)" }}>{fmtPct(rollingVal.min, 2, true)}</b>
            </span>
            <span>
              P10: <b>{fmtPct(rollingVal.p10, 2, true)}</b>
            </span>
            <span>
              Median: <b style={{ color: "var(--positive)" }}>{fmtPct(rollingVal.median, 2, true)}</b>
            </span>
            <span>
              P90: <b>{fmtPct(rollingVal.p90, 2, true)}</b>
            </span>
            <span>
              Max: <b style={{ color: "var(--positive)" }}>{fmtPct(rollingVal.max, 2, true)}</b>
            </span>
            <span>
              Positive: <b>{rollingVal.positive_pct.toFixed(1)}%</b>
            </span>
            {rollingVal.beating_benchmark_pct !== null && (
              <span>
                Beat Benchmark: <b>{rollingVal.beating_benchmark_pct.toFixed(1)}%</b>
              </span>
            )}
          </div>
        )}

        {rollingOption && <EChartBox option={rollingOption} theme={theme} height={220} />}
      </div>

      {/* 2. Crisis Stress Matrix */}
      <div className="hairline-panel" style={{ padding: 14 }}>
        <div className="section-kicker" style={{ marginBottom: 10 }}>
          Historical Crisis Regimes (Click row to zoom Equity Chart)
        </div>
        {result.crisis_breakdown.length === 0 ? (
          <div style={{ color: "var(--text-muted)", fontSize: 12.5 }}>
            No major reference crises overlap with the active backtest date range.
          </div>
        ) : (
          <div style={{ overflowX: "auto" }}>
            <table style={{ width: "100%", borderCollapse: "collapse", fontSize: 12.5 }}>
              <thead>
                <tr style={{ borderBottom: "1px solid var(--hairline)", color: "var(--text-muted)", textAlign: "left" }}>
                  <th style={{ padding: "6px 8px" }}>Regime</th>
                  <th style={{ padding: "6px 8px" }}>Overlap Window</th>
                  <th style={{ padding: "6px 8px", textAlign: "right" }}>Total Return</th>
                  <th style={{ padding: "6px 8px", textAlign: "right" }}>Max Drawdown</th>
                  <th style={{ padding: "6px 8px", textAlign: "right" }}>Excess vs Bench</th>
                  <th style={{ padding: "6px 8px", textAlign: "right" }}>Recovery (Days)</th>
                </tr>
              </thead>
              <tbody>
                {result.crisis_breakdown.map((c) => (
                  <tr
                    key={c.name}
                    onClick={() => onZoomCrisis?.(c.overlap_start || c.start_date, c.overlap_end || c.end_date)}
                    style={{
                      borderBottom: "1px solid var(--hairline)",
                      cursor: "pointer",
                    }}
                  >
                    <td style={{ padding: "7px 8px", fontWeight: 500 }}>{c.name}</td>
                    <td className="mono-num" style={{ padding: "7px 8px", color: "var(--text-muted)" }}>
                      {c.overlap_start} → {c.overlap_end}
                    </td>
                    <td
                      className="mono-num"
                      style={{
                        padding: "7px 8px",
                        textAlign: "right",
                        color: c.total_return >= 0 ? "var(--positive)" : "var(--negative)",
                      }}
                    >
                      {fmtPct(c.total_return, 2, true)}
                    </td>
                    <td className="mono-num" style={{ padding: "7px 8px", textAlign: "right", color: "var(--negative)" }}>
                      {fmtPct(c.max_drawdown, 2)}
                    </td>
                    <td
                      className="mono-num"
                      style={{
                        padding: "7px 8px",
                        textAlign: "right",
                        color:
                          c.excess_return === null
                            ? "var(--text-muted)"
                            : c.excess_return >= 0
                              ? "var(--positive)"
                              : "var(--negative)",
                      }}
                    >
                      {c.excess_return !== null ? fmtPct(c.excess_return, 2, true) : "—"}
                    </td>
                    <td className="mono-num" style={{ padding: "7px 8px", textAlign: "right" }}>
                      {c.recovery_days !== null ? `${c.recovery_days}d` : "Unrecovered"}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>

      {/* 3. Calendar Year x Month Matrix */}
      <div className="hairline-panel" style={{ padding: 14 }}>
        <div className="section-kicker" style={{ marginBottom: 10 }}>
          Calendar Monthly & Annual Returns
        </div>
        <div style={{ overflowX: "auto" }}>
          <table style={{ width: "100%", borderCollapse: "collapse", fontSize: 11.5 }}>
            <thead>
              <tr style={{ borderBottom: "1px solid var(--hairline)", color: "var(--text-muted)" }}>
                <th style={{ padding: "5px 6px", textAlign: "left" }}>Year</th>
                {MONTH_NAMES.map((m) => (
                  <th key={m} style={{ padding: "5px 4px", textAlign: "right" }}>
                    {m}
                  </th>
                ))}
                <th style={{ padding: "5px 6px", textAlign: "right" }}>Annual</th>
              </tr>
            </thead>
            <tbody>
              {result.calendar_matrix.map((row) => (
                <tr key={row.year} style={{ borderBottom: "1px solid var(--hairline)" }}>
                  <td className="mono-num" style={{ padding: "5px 6px", fontWeight: 600 }}>
                    {row.year}
                  </td>
                  {Array.from({ length: 12 }, (_, idx) => {
                    const key = String(idx + 1);
                    const val = row.months[key] ?? null;
                    const bg =
                      val === null
                        ? "transparent"
                        : val >= 0
                          ? `rgba(21, 94, 61, ${Math.min(0.28, Math.abs(val) * 2.2)})`
                          : `rgba(155, 34, 38, ${Math.min(0.32, Math.abs(val) * 2.2)})`;
                    return (
                      <td
                        key={key}
                        className="mono-num"
                        style={{ padding: "5px 4px", textAlign: "right", background: bg }}
                      >
                        {val === null ? "—" : (val * 100).toFixed(1)}
                      </td>
                    );
                  })}
                  <td
                    className="mono-num"
                    style={{
                      padding: "5px 6px",
                      textAlign: "right",
                      fontWeight: 600,
                      color: row.annual_return >= 0 ? "var(--positive)" : "var(--negative)",
                    }}
                  >
                    {fmtPct(row.annual_return, 1, true)}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  );
};
