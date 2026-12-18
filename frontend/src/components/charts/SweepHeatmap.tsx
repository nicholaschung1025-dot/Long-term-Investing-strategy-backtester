import React, { useMemo, useState } from "react";
import { Box, Grid } from "lucide-react";
import type * as echarts from "echarts";
import type { SweepMetric, SweepResult, ThemeMode } from "../../api/types";
import { escapeHtml, fmtNum, fmtPct, getChartTokens } from "../../utils/format";
import { EChartBox } from "./EChartBox";

interface SweepHeatmapProps {
  result: SweepResult;
  metric: SweepMetric;
  theme: ThemeMode;
}

export const SweepHeatmap: React.FC<SweepHeatmapProps> = ({ result, metric, theme }) => {
  const is2D = result.axes.length >= 2;
  const [viewMode, setViewMode] = useState<"2d" | "3d">("2d");

  const effectiveMode = is2D ? viewMode : "2d";
  const zMatrix = result.metrics[metric] ?? [];
  const sharpeMatrix = result.metrics["sharpe_ratio"] ?? [];
  const cagrMatrix = result.metrics["twr_cagr_nominal"] ?? [];
  const mddMatrix = result.metrics["max_drawdown"] ?? [];

  const option = useMemo<echarts.EChartsCoreOption>(() => {
    const tokens = getChartTokens(theme);
    const xAxis = result.axes[0];
    const yAxis = result.axes[1];

    const isPctMetric = metric === "twr_cagr_nominal" || metric === "max_drawdown" || metric === "xirr_nominal";

    const fmtVal = (v: number | null | undefined) => {
      if (v === null || v === undefined || !Number.isFinite(v)) return "—";
      return isPctMetric ? fmtPct(v, 2, true) : fmtNum(v, 2);
    };

    const flatVals = zMatrix.flat().filter((v): v is number => v !== null && Number.isFinite(v));
    const minVal = flatVals.length ? Math.min(...flatVals) : 0;
    const maxVal = flatVals.length ? Math.max(...flatVals) : 1;

    const paletteRamp =
      theme === "dark"
        ? ["#2A1618", "#9B2226", "#D98A16", "#2DD4A0"]
        : ["#9B2226", "#E5B97C", "#4D9A73", "#155E3D"];

    if (!is2D || !yAxis) {
      return {
        animationDuration: 300,
        backgroundColor: "transparent",
        tooltip: {
          trigger: "axis",
          backgroundColor: tokens.bgFrosted,
          borderColor: tokens.hairline,
          textStyle: { color: tokens.textPrimary, fontFamily: tokens.fontMono, fontSize: 11.5 },
        },
        grid: { left: 58, right: 20, top: 24, bottom: 44 },
        xAxis: {
          type: "category",
          name: xAxis.label,
          nameLocation: "middle",
          nameGap: 28,
          data: xAxis.values.map(String),
          axisLabel: { color: tokens.textMuted, fontFamily: tokens.fontMono },
        },
        yAxis: {
          type: "value",
          splitLine: { lineStyle: { color: tokens.chartGrid } },
          axisLabel: {
            color: tokens.textMuted,
            fontFamily: tokens.fontMono,
            formatter: (v: number) => (isPctMetric ? `${(v * 100).toFixed(1)}%` : fmtNum(v, 2)),
          },
        },
        series: [
          {
            type: "bar",
            itemStyle: { color: tokens.accent, borderRadius: [2, 2, 0, 0] },
            data: xAxis.values.map((_, xi) => zMatrix[xi]?.[0] ?? 0),
          },
        ],
      };
    }

    // Build [xIdx, yIdx, zValue] — note backend zMatrix is indexed matrix[xi][yi]
    const data2d: [number, number, number | null][] = [];
    for (let yi = 0; yi < yAxis.values.length; yi++) {
      for (let xi = 0; xi < xAxis.values.length; xi++) {
        data2d.push([xi, yi, zMatrix[xi]?.[yi] ?? null]);
      }
    }

    if (effectiveMode === "3d") {
      return {
        animationDuration: 350,
        backgroundColor: "transparent",
        tooltip: {
          backgroundColor: tokens.bgFrosted,
          borderColor: tokens.hairline,
          textStyle: { color: tokens.textPrimary, fontFamily: tokens.fontMono, fontSize: 11.5 },
          formatter: (params: unknown) => {
            const p = params as { value?: [number, number, number] };
            if (!p?.value) return "";
            const [xi, yi, val] = p.value;
            return `${escapeHtml(xAxis.label)}: <b>${escapeHtml(xAxis.values[xi])}</b><br/>${escapeHtml(yAxis.label)}: <b>${escapeHtml(yAxis.values[yi])}</b><br/>${escapeHtml(metric)}: <b>${fmtVal(val)}</b>`;
          },
        },
        visualMap: {
          show: true,
          dimension: 2,
          min: minVal,
          max: maxVal,
          precision: isPctMetric ? 3 : 2,
          formatter: (v: number) => fmtVal(v),
          inRange: { color: paletteRamp },
          textStyle: { color: tokens.textMuted, fontFamily: tokens.fontMono, fontSize: 10 },
          right: 10,
          top: 20,
        },
        xAxis3D: {
          type: "category",
          name: xAxis.label,
          nameGap: 30,
          data: xAxis.values.map(String),
          nameTextStyle: { color: tokens.textPrimary, fontFamily: tokens.fontSans, fontSize: 11 },
          axisLabel: { color: tokens.textMuted, fontFamily: tokens.fontMono, fontSize: 10 },
        },
        yAxis3D: {
          type: "category",
          name: yAxis.label,
          nameGap: 30,
          data: yAxis.values.map(String),
          nameTextStyle: { color: tokens.textPrimary, fontFamily: tokens.fontSans, fontSize: 11 },
          axisLabel: { color: tokens.textMuted, fontFamily: tokens.fontMono, fontSize: 10 },
        },
        zAxis3D: {
          type: "value",
          name: metric,
          nameTextStyle: { color: tokens.textPrimary, fontFamily: tokens.fontSans, fontSize: 11 },
          axisLabel: {
            color: tokens.textMuted,
            fontFamily: tokens.fontMono,
            fontSize: 10,
            formatter: (v: number) => (isPctMetric ? `${(v * 100).toFixed(0)}%` : fmtNum(v, 2)),
          },
        },
        grid3D: {
          boxWidth: 115,
          boxDepth: 90,
          viewControl: {
            alpha: 26,
            beta: 38,
            distance: 215,
          },
          light: {
            main: { intensity: 1.15, shadow: true },
            ambient: { intensity: 0.45 },
          },
        },
        series: (() => {
          const validPoints = data2d.filter((d): d is [number, number, number] => d[2] !== null);
          const completeLattice =
            xAxis.values.length >= 2 &&
            yAxis.values.length >= 2 &&
            validPoints.length === xAxis.values.length * yAxis.values.length;
          if (completeLattice) {
            return [
              {
                type: "surface",
                dataShape: [yAxis.values.length, xAxis.values.length],
                wireframe: { show: true, lineStyle: { color: tokens.hairline, width: 0.7 } },
                shading: "lambert",
                data: validPoints,
              },
            ];
          }
          return [
            {
              type: "bar3D",
              shading: "lambert",
              data: validPoints,
            },
          ];
        })(),
      };
    }

    return {
      animationDuration: 300,
      backgroundColor: "transparent",
      tooltip: {
        position: "top",
        backgroundColor: tokens.bgFrosted,
        borderColor: tokens.hairline,
        textStyle: { color: tokens.textPrimary, fontFamily: tokens.fontMono, fontSize: 11.5 },
        formatter: (params: unknown) => {
          const p = params as { value?: [number, number, number | null] };
          if (!p?.value) return "";
          const [xi, yi, val] = p.value;
          const sh = sharpeMatrix[xi]?.[yi];
          const cg = cagrMatrix[xi]?.[yi];
          const dd = mddMatrix[xi]?.[yi];
          return [
            `<div><b>${escapeHtml(xAxis.label)}=${escapeHtml(xAxis.values[xi])}</b>, <b>${escapeHtml(yAxis.label)}=${escapeHtml(yAxis.values[yi])}</b></div>`,
            `<div>${escapeHtml(metric)}: <b>${fmtVal(val)}</b></div>`,
            `<div>Sharpe: ${fmtNum(sh, 2)} · CAGR: ${fmtPct(cg, 2, true)} · MDD: ${fmtPct(dd, 2)}</div>`,
          ].join("");
        },
      },
      grid: { left: 94, right: 94, top: 28, bottom: 54 },
      xAxis: {
        type: "category",
        name: xAxis.label,
        nameLocation: "middle",
        nameGap: 32,
        nameTextStyle: { color: tokens.textMuted, fontFamily: tokens.fontSans },
        data: xAxis.values.map(String),
        axisLabel: { color: tokens.textMuted, fontFamily: tokens.fontMono },
      },
      yAxis: {
        type: "category",
        name: yAxis.label,
        nameLocation: "middle",
        nameGap: 52,
        nameTextStyle: { color: tokens.textMuted, fontFamily: tokens.fontSans },
        data: yAxis.values.map(String),
        axisLabel: { color: tokens.textMuted, fontFamily: tokens.fontMono },
      },
      visualMap: {
        min: minVal,
        max: maxVal,
        precision: isPctMetric ? 3 : 2,
        formatter: (v: number) => fmtVal(v),
        calculable: true,
        orient: "vertical",
        right: 12,
        top: "middle",
        inRange: { color: paletteRamp },
        textStyle: { color: tokens.textMuted, fontFamily: tokens.fontMono, fontSize: 10.5 },
      },
      series: [
        {
          name: metric,
          type: "heatmap",
          data: data2d,
          label: {
            show: true,
            color: tokens.textPrimary,
            fontFamily: tokens.fontMono,
            fontSize: 11,
            formatter: (params: unknown) => {
              const p = params as { value?: [number, number, number | null] };
              return fmtVal(p?.value?.[2]);
            },
          },
          itemStyle: {
            borderColor: tokens.bgGround,
            borderWidth: 2,
          },
        },
      ],
    };
  }, [result, metric, theme, effectiveMode, is2D, zMatrix, sharpeMatrix, cagrMatrix, mddMatrix]);

  return (
    <div className="hairline-panel" style={{ padding: 14 }}>
      <div
        style={{
          display: "flex",
          alignItems: "center",
          justifyContent: "space-between",
          gap: 10,
          flexWrap: "wrap",
          marginBottom: 10,
        }}
      >
        <div>
          <div className="section-kicker">
            Parameter Sensitivity ({metric}) · {result.effective_start_date} → {result.effective_end_date}
          </div>
          {result.best_point && (
            <div className="mono-num" style={{ fontSize: 12, marginTop: 3 }}>
              Best Cell: <b>{String(result.best_point.x_value)}</b>
              {result.best_point.y_value !== null ? ` × ${String(result.best_point.y_value)}` : ""} · Value{" "}
              <b style={{ color: "var(--accent)" }}>{result.best_point.value.toFixed(3)}</b>
            </div>
          )}
        </div>

        {is2D && (
          <div className="segmented">
            <button
              type="button"
              className={effectiveMode === "2d" ? "active" : ""}
              onClick={() => setViewMode("2d")}
            >
              <Grid size={12} style={{ marginRight: 4, verticalAlign: "text-bottom" }} />
              2D Heatmap
            </button>
            <button
              type="button"
              className={effectiveMode === "3d" ? "active" : ""}
              onClick={() => setViewMode("3d")}
            >
              <Box size={12} style={{ marginRight: 4, verticalAlign: "text-bottom" }} />
              3D Surface
            </button>
          </div>
        )}
      </div>

      <EChartBox option={option} theme={theme} height={540} needsGL={effectiveMode === "3d"} />
    </div>
  );
};
