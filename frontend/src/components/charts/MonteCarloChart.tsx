import React, { useMemo } from "react";
import type * as echarts from "echarts";
import type { MonteCarloResult, ThemeMode } from "../../api/types";
import { fmtCurrency, getChartTokens } from "../../utils/format";
import { EChartBox } from "./EChartBox";

interface MonteCarloChartProps {
  result: MonteCarloResult;
  theme: ThemeMode;
  inflationAdjusted: boolean;
}

export const MonteCarloChart: React.FC<MonteCarloChartProps> = ({
  result,
  theme,
  inflationAdjusted,
}) => {
  const reducedMotion = typeof window !== "undefined" && window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
  const fanOption = useMemo<echarts.EChartsCoreOption>(() => {
    const tokens = getChartTokens(theme);
    const bands = inflationAdjusted ? result.percentiles_real : result.percentiles_nominal;
    const xLabels = result.years.map((y) => `Yr ${y}`);
    const p10 = bands.p10 ?? [];
    const p90 = bands.p90 ?? [];
    const p25 = bands.p25 ?? [];
    const p75 = bands.p75 ?? [];
    const p50 = bands.p50 ?? [];

    return {
      animation: !reducedMotion,
      animationDuration: 420,
      animationDurationUpdate: 320,
      animationEasingUpdate: "cubicOut",
      backgroundColor: "transparent",
      tooltip: {
        trigger: "axis",
        backgroundColor: tokens.bgFrosted,
        borderColor: tokens.hairline,
        textStyle: { color: tokens.textPrimary, fontFamily: tokens.fontMono, fontSize: 11.5 },
        formatter: (params: unknown) => {
          const items = Array.isArray(params) ? params : [];
          if (!items.length) return "";
          const idx = items[0].dataIndex as number;
          return [
            `<div style="font-weight:600;margin-bottom:4px">Year ${result.years[idx]}</div>`,
            `<div>P90: <b>${fmtCurrency(p90[idx])}</b></div>`,
            `<div>P75: <b>${fmtCurrency(p75[idx])}</b></div>`,
            `<div style="color:${tokens.seriesPrimary}">P50 (Median): <b>${fmtCurrency(p50[idx])}</b></div>`,
            `<div>P25: <b>${fmtCurrency(p25[idx])}</b></div>`,
            `<div style="color:${tokens.negative}">P10: <b>${fmtCurrency(p10[idx])}</b></div>`,
          ].join("");
        },
      },
      grid: { left: 68, right: 20, top: 24, bottom: 28 },
      xAxis: {
        type: "category",
        boundaryGap: false,
        data: xLabels,
        axisLine: { lineStyle: { color: tokens.hairline } },
        axisLabel: { color: tokens.textMuted, fontFamily: tokens.fontMono, fontSize: 10.5 },
      },
      yAxis: {
        type: "value",
        splitLine: { lineStyle: { color: tokens.chartGrid } },
        axisLabel: {
          color: tokens.textMuted,
          fontFamily: tokens.fontMono,
          fontSize: 10.5,
          formatter: (v: number) => fmtCurrency(v, true),
        },
      },
      series: [
        {
          name: "P10 Base",
          type: "line",
          stack: "outer",
          symbol: "none",
          lineStyle: { opacity: 0 },
          areaStyle: { opacity: 0 },
          data: p10,
        },
        {
          name: "P10-P90",
          type: "line",
          stack: "outer",
          symbol: "none",
          lineStyle: { width: 1, type: "dotted", color: tokens.textMuted },
          areaStyle: {
            color: theme === "dark" ? "rgba(45, 212, 160, 0.10)" : "rgba(21, 94, 61, 0.10)",
          },
          data: p90.map((v, i) => Math.max(0, v - (p10[i] ?? 0))),
        },
        {
          name: "P25 Base",
          type: "line",
          stack: "inner",
          symbol: "none",
          lineStyle: { opacity: 0 },
          areaStyle: { opacity: 0 },
          data: p25,
        },
        {
          name: "P25-P75",
          type: "line",
          stack: "inner",
          symbol: "none",
          lineStyle: { width: 1, color: tokens.seriesPrimary, opacity: 0.35 },
          areaStyle: {
            color: theme === "dark" ? "rgba(45, 212, 160, 0.22)" : "rgba(21, 94, 61, 0.20)",
          },
          data: p75.map((v, i) => Math.max(0, v - (p25[i] ?? 0))),
        },
        {
          name: "P50 Median",
          type: "line",
          symbol: "none",
          lineStyle: { width: 2.5, color: tokens.seriesPrimary },
          emphasis: { focus: "series" },
          data: p50,
        },
        {
          name: "P10 Floor",
          type: "line",
          symbol: "none",
          lineStyle: { width: 1.3, type: "dashed", color: tokens.negative },
          emphasis: { focus: "series" },
          data: p10,
        },
      ],
    };
  }, [result, theme, inflationAdjusted, reducedMotion]);

  const histOption = useMemo<echarts.EChartsCoreOption>(() => {
    const tokens = getChartTokens(theme);
    const bins = result.terminal_histogram ?? [];
    const labels = bins.map((b) => fmtCurrency((b.bin_start + b.bin_end) / 2, true));
    const counts = bins.map((b) => b.count);

    return {
      animation: !reducedMotion,
      animationDuration: 420,
      animationDurationUpdate: 320,
      animationEasingUpdate: "cubicOut",
      backgroundColor: "transparent",
      tooltip: {
        trigger: "axis",
        backgroundColor: tokens.bgFrosted,
        borderColor: tokens.hairline,
        textStyle: { color: tokens.textPrimary, fontFamily: tokens.fontMono, fontSize: 11.5 },
        formatter: (params: unknown) => {
          const item = Array.isArray(params) ? params[0] : null;
          if (!item) return "";
          const bin = bins[item.dataIndex as number];
          if (!bin) return "";
          return `<div>${fmtCurrency(bin.bin_start, true)} – ${fmtCurrency(bin.bin_end, true)}</div><div><b>${bin.count} paths</b></div>`;
        },
      },
      grid: { left: 42, right: 16, top: 20, bottom: 48 },
      xAxis: {
        type: "category",
        data: labels,
        axisLine: { lineStyle: { color: tokens.hairline } },
        axisLabel: { color: tokens.textMuted, fontFamily: tokens.fontMono, fontSize: 10, rotate: 28 },
      },
      yAxis: {
        type: "value",
        splitLine: { lineStyle: { color: tokens.chartGrid } },
        axisLabel: { color: tokens.textMuted, fontFamily: tokens.fontMono, fontSize: 10.5 },
      },
      series: [
        {
          name: "Paths",
          type: "bar",
          data: counts,
          itemStyle: {
            color: tokens.accent,
            borderRadius: [2, 2, 0, 0],
          },
        },
      ],
    };
  }, [result, theme, reducedMotion]);

  return (
    <div style={{ display: "grid", gridTemplateColumns: "minmax(0, 1.5fr) minmax(260px, 1fr)", gap: 14 }}>
      <div className="hairline-panel" style={{ padding: 12 }}>
        <div className="section-kicker" style={{ marginBottom: 6 }}>
          Monte Carlo Confidence Fan (P10 · P25 · P50 · P75 · P90 — {inflationAdjusted ? "Real" : "Nominal"})
        </div>
        <EChartBox option={fanOption} theme={theme} height={500} />
      </div>
      <div className="hairline-panel" style={{ padding: 12 }}>
        <div className="section-kicker" style={{ marginBottom: 6 }}>
          Terminal Wealth Distribution (Nominal)
        </div>
        <EChartBox option={histOption} theme={theme} height={500} />
      </div>
    </div>
  );
};
