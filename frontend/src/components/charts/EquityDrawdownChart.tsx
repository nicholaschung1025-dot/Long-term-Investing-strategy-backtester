import React, { useMemo, useState } from "react";
import { RotateCcw, ScanLine } from "lucide-react";
import type * as echarts from "echarts";
import type { CrisisStats, SingleStrategyResult, ThemeMode } from "../../api/types";
import { fmtCurrency, fmtNum, fmtPct, getChartTokens } from "../../utils/format";
import { EChartBox } from "./EChartBox";

interface EquityDrawdownChartProps {
  dates: string[];
  strategies: SingleStrategyResult[];
  benchmarks: SingleStrategyResult[];
  theme: ThemeMode;
  inflationAdjusted: boolean;
  logScale: boolean;
  onHoverDate?: (date: string | null) => void;
  crises?: CrisisStats[];
  focusRange?: [string, string] | null;
  onFocusRange?: (range: [string, string] | null) => void;
  valueFormat?: "currency" | "index";
  showEndpointPulse?: boolean;
}

const reducedMotion =
  typeof window !== "undefined" && window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;

function computeDrawdownPct(twrIndex: number[]): number[] {
  let peak = twrIndex[0] ?? 1;
  return twrIndex.map((v) => {
    if (v > peak) peak = v;
    if (peak <= 0) return 0;
    return Number((((v / peak) - 1) * 100).toFixed(2));
  });
}

export const EquityDrawdownChart: React.FC<EquityDrawdownChartProps> = ({
  dates,
  strategies,
  benchmarks,
  theme,
  inflationAdjusted,
  logScale,
  onHoverDate,
  crises = [],
  focusRange,
  onFocusRange,
  valueFormat = "currency",
  showEndpointPulse = true,
}) => {
  const [brushMode, setBrushMode] = useState(false);
  const [scrubStats, setScrubStats] = useState<{
    start: string;
    end: string;
    cagr: number;
    total: number;
    maxDd: number;
  } | null>(null);

  const primary = strategies[0];

  const handleBrushRange = (startIdx: number, endIdx: number) => {
    if (!primary || endIdx <= startIdx || endIdx >= dates.length) return;
    const twr = primary.simulation.twr_index;
    const d0 = dates[startIdx];
    const d1 = dates[endIdx];
    const days = (new Date(d1).getTime() - new Date(d0).getTime()) / (1000 * 60 * 60 * 24);
    const years = Math.max(days / 365.25, 1 / 252);
    const ratio = twr[startIdx] > 0 ? twr[endIdx] / twr[startIdx] : 1;
    const cagr = Math.pow(Math.max(ratio, 0.0001), 1 / years) - 1;
    let peak = twr[startIdx];
    let mdd = 0;
    for (let i = startIdx; i <= endIdx; i++) {
      if (twr[i] > peak) peak = twr[i];
      if (peak > 0) mdd = Math.min(mdd, twr[i] / peak - 1);
    }
    setScrubStats({ start: d0, end: d1, cagr, total: ratio - 1, maxDd: mdd });
  };

  const option = useMemo<echarts.EChartsCoreOption>(() => {
    const tokens = getChartTokens(theme);
    const allSeries: echarts.SeriesOption[] = [];

    // Build crisis bands for grid 0 & grid 1
    const dateSetIdx = new Map<string, number>();
    dates.forEach((d, idx) => dateSetIdx.set(d, idx));

    const findNearestDate = (target: string): string | null => {
      if (dates.length === 0) return null;
      if (dateSetIdx.has(target)) return target;
      let lo = 0;
      let hi = dates.length - 1;
      while (lo < hi) {
        const mid = (lo + hi) >> 1;
        if (dates[mid] < target) lo = mid + 1;
        else hi = mid;
      }
      return dates[lo] ?? null;
    };

    const crisisAreas = crises
      .map((c) => {
        const x0 = findNearestDate(c.overlap_start || c.start_date);
        const x1 = findNearestDate(c.overlap_end || c.end_date);
        if (!x0 || !x1) return null;
        return [
          {
            name: c.name.split(" ")[0],
            xAxis: x0,
            itemStyle: { color: tokens.crisisBand },
            label: {
              show: true,
              position: "insideTopLeft",
              color: tokens.seriesDrawdown,
              fontSize: 10,
              fontFamily: tokens.fontMono,
            },
          },
          { xAxis: x1 },
        ];
      })
      .filter(Boolean);

    // Build primary + extra strategy equity curves + drawdowns
    strategies.forEach((st, idx) => {
      const color = idx === 0 ? tokens.seriesPrimary : tokens.palette[(idx + 1) % tokens.palette.length];
      const values = inflationAdjusted ? st.simulation.nav_real : st.simulation.nav_nominal;

      const markers =
        idx === 0
          ? st.simulation.event_markers.slice(0, 24).map((m) => {
              const i = dateSetIdx.get(m.date);
              return {
                name: m.event_type,
                value: m.label,
                coord: [m.date, i !== undefined ? values[i] : values[0]],
                symbol: "diamond",
                symbolSize: 8,
                itemStyle: {
                  color: m.event_type === "DCA_BOOST" ? tokens.positive : tokens.seriesMarker,
                  borderColor: tokens.bgGround,
                  borderWidth: 1,
                },
              };
            })
          : [];

      allSeries.push({
        name: st.name,
        type: "line",
        xAxisIndex: 0,
        yAxisIndex: 0,
        showSymbol: false,
        smooth: false,
        lineStyle: { width: idx === 0 ? 2.2 : 1.7, color },
        itemStyle: { color },
        areaStyle:
          idx === 0 && strategies.length === 1
            ? {
                color: {
                  type: "linear",
                  x: 0,
                  y: 0,
                  x2: 0,
                  y2: 1,
                  colorStops: [
                    { offset: 0, color: theme === "dark" ? "rgba(45,212,160,0.18)" : "rgba(21,94,61,0.14)" },
                    { offset: 1, color: "rgba(0,0,0,0)" },
                  ],
                },
              }
            : undefined,
        data: values,
        markArea: idx === 0 && crisisAreas.length ? { silent: true, data: crisisAreas as never } : undefined,
        markPoint: markers.length ? { label: { show: false }, data: markers as never } : undefined,
        emphasis: { focus: "series" },
        blur: { lineStyle: { opacity: 0.22 } },
      });

      allSeries.push({
        name: `${st.name} DD`,
        type: "line",
        xAxisIndex: 1,
        yAxisIndex: 1,
        showSymbol: false,
        lineStyle: { width: idx === 0 ? 1.5 : 1.2, color: idx === 0 ? tokens.seriesDrawdown : color },
        itemStyle: { color: idx === 0 ? tokens.seriesDrawdown : color },
        areaStyle: idx === 0 ? { color: tokens.seriesDrawdownFill } : undefined,
        data: computeDrawdownPct(st.simulation.twr_index),
      });
    });

    // When only 1 strategy is displayed and user views Nominal, optionally overlay Real NAV in muted dashed ink
    if (strategies.length === 1 && !inflationAdjusted) {
      allSeries.push({
        name: `${strategies[0].name} (Real)`,
        type: "line",
        xAxisIndex: 0,
        yAxisIndex: 0,
        showSymbol: false,
        lineStyle: { width: 1.3, type: "dotted", color: tokens.seriesReal },
        itemStyle: { color: tokens.seriesReal },
        data: strategies[0].simulation.nav_real,
      });
    }

    benchmarks.forEach((bm, idx) => {
      const bmColor = idx === 0 ? tokens.seriesBenchmark : tokens.palette[(idx + 3) % tokens.palette.length];
      const values = inflationAdjusted ? bm.simulation.nav_real : bm.simulation.nav_nominal;
      allSeries.push({
        name: `${bm.name} (Benchmark)`,
        type: "line",
        xAxisIndex: 0,
        yAxisIndex: 0,
        showSymbol: false,
        lineStyle: { width: 1.4, type: "dashed", color: bmColor },
        itemStyle: { color: bmColor },
        data: values,
        emphasis: { focus: "series" },
        blur: { lineStyle: { opacity: 0.22 } },
      });
    });

    // Subtle ripple on the last finite point of the single-strategy equity curve
    if (strategies.length === 1 && showEndpointPulse && !reducedMotion) {
      const primaryValues = inflationAdjusted ? primary?.simulation.nav_real : primary?.simulation.nav_nominal;
      let lastIdx = -1;
      if (primaryValues) {
        for (let i = primaryValues.length - 1; i >= 0; i--) {
          if (Number.isFinite(primaryValues[i])) {
            lastIdx = i;
            break;
          }
        }
      }
      if (lastIdx >= 0 && dates[lastIdx]) {
        allSeries.push({
          name: primary!.name,
          type: "effectScatter",
          xAxisIndex: 0,
          yAxisIndex: 0,
          symbolSize: 6,
          rippleEffect: { scale: 3.2, brushType: "stroke", period: 4.5 },
          itemStyle: { color: tokens.seriesPrimary },
          tooltip: { show: false },
          silent: true,
          data: [[dates[lastIdx], primaryValues![lastIdx]]],
        });
      }
    }

    const startValue = focusRange?.[0] ?? dates[0];
    const endValue = focusRange?.[1] ?? dates[dates.length - 1];

    const formatEquityValue = (v: number) =>
      valueFormat === "index" ? fmtNum(v, 1) : fmtCurrency(v);

    return {
      animation: !reducedMotion,
      animationDuration: 420,
      animationDurationUpdate: 320,
      animationEasingUpdate: "cubicOut",
      backgroundColor: "transparent",
      tooltip: {
        trigger: "axis",
        axisPointer: {
          type: "cross",
          link: [{ xAxisIndex: "all" }],
          lineStyle: { color: tokens.hairline, type: "dashed" },
        },
        backgroundColor: tokens.bgFrosted,
        borderColor: tokens.hairline,
        borderWidth: 1,
        textStyle: { color: tokens.textPrimary, fontFamily: tokens.fontMono, fontSize: 11.5 },
        formatter: (params: unknown) => {
          const items = Array.isArray(params) ? params : [];
          if (!items.length) return "";
          const dateLabel = items[0]?.axisValueLabel ?? "";
          const lines = [`<div style="font-weight:600;margin-bottom:4px">${dateLabel}</div>`];
          for (const item of items) {
            const isDd = String(item.seriesName).endsWith(" DD");
            const formatted = isDd ? `${Number(item.value).toFixed(2)}%` : formatEquityValue(Number(item.value));
            lines.push(
              `<div style="display:flex;justify-content:space-between;gap:14px"><span>${item.marker}${item.seriesName}</span><span style="font-weight:600">${formatted}</span></div>`,
            );
          }
          return lines.join("");
        },
      },
      legend: {
        top: 2,
        left: 8,
        textStyle: { color: tokens.textMuted, fontFamily: tokens.fontSans, fontSize: 11.5 },
        itemWidth: 14,
        itemHeight: 8,
      },
      axisPointer: {
        link: [{ xAxisIndex: "all" }],
      },
      brush: brushMode
        ? {
            xAxisIndex: 0,
            brushLink: "all",
            outOfBrush: { colorAlpha: 0.3 },
          }
        : undefined,
      grid: [
        { left: 68, right: 22, top: 38, height: "60%" },
        { left: 68, right: 22, top: "72%", height: "19%" },
      ],
      xAxis: [
        {
          type: "category",
          gridIndex: 0,
          data: dates,
          boundaryGap: false,
          axisLine: { lineStyle: { color: tokens.hairline } },
          axisLabel: { show: false },
        },
        {
          type: "category",
          gridIndex: 1,
          data: dates,
          boundaryGap: false,
          axisLine: { lineStyle: { color: tokens.hairline } },
          axisLabel: { color: tokens.textMuted, fontFamily: tokens.fontMono, fontSize: 10.5 },
        },
      ],
      yAxis: [
        {
          type: logScale ? "log" : "value",
          gridIndex: 0,
          scale: true,
          logBase: 10,
          splitLine: { lineStyle: { color: tokens.chartGrid } },
          axisLabel: {
            color: tokens.textMuted,
            fontFamily: tokens.fontMono,
            fontSize: 10.5,
            formatter: (v: number) => (valueFormat === "index" ? fmtNum(v, 1) : fmtCurrency(v, true)),
          },
        },
        {
          type: "value",
          gridIndex: 1,
          max: 0,
          splitNumber: 2,
          splitLine: { lineStyle: { color: tokens.chartGrid } },
          axisLabel: {
            color: tokens.textMuted,
            fontFamily: tokens.fontMono,
            fontSize: 10.5,
            formatter: (v: number) => `${v}%`,
          },
        },
      ],
      dataZoom: [
        {
          type: "inside",
          xAxisIndex: [0, 1],
          startValue,
          endValue,
        },
        {
          type: "slider",
          xAxisIndex: [0, 1],
          height: 18,
          bottom: 4,
          borderColor: tokens.hairline,
          fillerColor: theme === "dark" ? "rgba(217,138,22,0.14)" : "rgba(21,94,61,0.12)",
          handleStyle: { color: tokens.accent },
          textStyle: { color: tokens.textMuted, fontFamily: tokens.fontMono, fontSize: 10 },
          startValue,
          endValue,
        },
      ],
      series: allSeries,
    };
  }, [dates, strategies, benchmarks, theme, inflationAdjusted, logScale, crises, focusRange, brushMode, valueFormat, showEndpointPulse]);

  return (
    <div style={{ position: "relative" }}>
      {/* Range scrub & crisis zoom pill bar */}
      <div
        style={{
          display: "flex",
          alignItems: "center",
          justifyContent: "space-between",
          gap: 8,
          flexWrap: "wrap",
          padding: "6px 12px 0 12px",
        }}
      >
        <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
          <button
            type="button"
            className={`btn btn-sm ${brushMode ? "btn-primary" : ""}`}
            onClick={() => {
              setBrushMode((b) => !b);
              setScrubStats(null);
            }}
            title="Drag horizontally on equity chart to inspect sub-period CAGR & MaxDD"
          >
            <ScanLine size={12} />
            <span>{brushMode ? "Scrub Active (Drag)" : "Scrub Range"}</span>
          </button>

          {crises.map((c) => {
            const r0 = c.overlap_start || c.start_date;
            const r1 = c.overlap_end || c.end_date;
            const active = focusRange?.[0] === r0 && focusRange?.[1] === r1;
            return (
              <button
                key={c.name}
                type="button"
                className={`btn btn-sm ${active ? "btn-primary" : ""}`}
                onClick={() => onFocusRange?.(active ? null : [r0, r1])}
              >
                {c.name}
              </button>
            );
          })}

          {focusRange && (
            <button type="button" className="btn btn-sm" onClick={() => onFocusRange?.(null)}>
              <RotateCcw size={11} /> Reset Zoom
            </button>
          )}
        </div>

        {scrubStats && (
          <div className="tag-pill accent mono-num" style={{ fontWeight: 600 }}>
            Selected {scrubStats.start} → {scrubStats.end}: {fmtPct(scrubStats.cagr, 2, true)} CAGR · Total{" "}
            {fmtPct(scrubStats.total, 1, true)} · MDD {fmtPct(scrubStats.maxDd, 2)}
          </div>
        )}
      </div>

      <EChartBox
        option={option}
        theme={theme}
        height={660}
        onAxisDateHover={onHoverDate}
        onBrushRange={handleBrushRange}
        enableLineXBrush={brushMode}
      />
    </div>
  );
};
