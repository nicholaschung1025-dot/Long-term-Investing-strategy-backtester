import React, { useMemo } from "react";
import type * as echarts from "echarts";
import type { SimulationResult, ThemeMode } from "../../api/types";
import { downsampleIndices, fmtPct, getChartTokens } from "../../utils/format";
import { EChartBox } from "./EChartBox";

interface AllocationChartProps {
  simulation: SimulationResult;
  theme: ThemeMode;
  onHoverDate?: (date: string | null) => void;
}

export const AllocationChart: React.FC<AllocationChartProps> = ({ simulation, theme, onHoverDate }) => {
  const option = useMemo<echarts.EChartsCoreOption>(() => {
    const tokens = getChartTokens(theme);
    const { dates, weights_history } = simulation;
    const idxList = downsampleIndices(dates.length, 320);
    const sampledDates = idxList.map((i) => dates[i]);

    const symbolSet = new Set<string>();
    for (const row of weights_history) {
      for (const k of Object.keys(row)) {
        if ((row[k] ?? 0) > 0.0001) symbolSet.add(k);
      }
    }
    const symbols = Array.from(symbolSet).sort((a, b) => {
      if (a === "CASH") return 1;
      if (b === "CASH") return -1;
      return a.localeCompare(b);
    });

    const series: echarts.SeriesOption[] = symbols.map((sym, idx) => {
      const color = sym === "CASH" ? tokens.textMuted : tokens.palette[idx % tokens.palette.length];
      return {
        name: sym,
        type: "line",
        stack: "alloc",
        areaStyle: { opacity: 0.72 },
        lineStyle: { width: 1 },
        showSymbol: false,
        itemStyle: { color },
        data: idxList.map((i) => Number((((weights_history[i]?.[sym] ?? 0) * 100)).toFixed(2))),
      };
    });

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
          const nonZero = items.filter((it) => Number(it.value) > 0.05);
          return [
            `<div style="font-weight:600;margin-bottom:4px">${items[0].axisValueLabel}</div>`,
            ...nonZero.map(
              (it) =>
                `<div style="display:flex;justify-content:space-between;gap:14px"><span>${it.marker}${it.seriesName}</span><span>${fmtPct(Number(it.value) / 100, 1)}</span></div>`,
            ),
          ].join("");
        },
      },
      legend: {
        top: 4,
        left: 8,
        textStyle: { color: tokens.textMuted, fontFamily: tokens.fontSans, fontSize: 11.5 },
      },
      grid: { left: 52, right: 20, top: 38, bottom: 28 },
      xAxis: {
        type: "category",
        boundaryGap: false,
        data: sampledDates,
        axisLine: { lineStyle: { color: tokens.hairline } },
        axisLabel: { color: tokens.textMuted, fontFamily: tokens.fontMono, fontSize: 10.5 },
      },
      yAxis: {
        type: "value",
        min: 0,
        max: 100,
        splitLine: { lineStyle: { color: tokens.chartGrid } },
        axisLabel: { color: tokens.textMuted, fontFamily: tokens.fontMono, fontSize: 10.5, formatter: "{value}%" },
      },
      series,
    };
  }, [simulation, theme]);

  return <EChartBox option={option} theme={theme} height={320} onAxisDateHover={onHoverDate} />;
};
