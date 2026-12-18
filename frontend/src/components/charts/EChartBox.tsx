import React, { useEffect, useMemo, useRef, useState } from "react";
import * as echarts from "echarts/core";
import { BarChart, HeatmapChart, LineChart, ScatterChart } from "echarts/charts";
import {
  AxisPointerComponent,
  BrushComponent,
  DataZoomComponent,
  DataZoomInsideComponent,
  DataZoomSliderComponent,
  GridComponent,
  LegendComponent,
  MarkAreaComponent,
  MarkPointComponent,
  ToolboxComponent,
  TooltipComponent,
  VisualMapComponent,
} from "echarts/components";
import { CanvasRenderer } from "echarts/renderers";
import { AnimatePresence, motion } from "framer-motion";
import { ChevronDown } from "lucide-react";
import type { ThemeMode } from "../../api/types";

echarts.use([
  LineChart,
  BarChart,
  HeatmapChart,
  ScatterChart,
  GridComponent,
  TooltipComponent,
  AxisPointerComponent,
  LegendComponent,
  DataZoomComponent,
  DataZoomInsideComponent,
  DataZoomSliderComponent,
  MarkAreaComponent,
  MarkPointComponent,
  VisualMapComponent,
  BrushComponent,
  ToolboxComponent,
  CanvasRenderer,
]);

let glLoaded = false;
let glEcharts: typeof import("echarts") | null = null;
let glLoadPromise: Promise<unknown> | null = null;

function ensureEchartsGL(): Promise<unknown> {
  if (!glLoadPromise) {
    glLoadPromise = Promise.all([import("echarts"), import("echarts-gl")]).then(
      ([full]) => {
        glEcharts = full;
        glLoaded = true;
        return full;
      },
    );
  }
  return glLoadPromise;
}

export interface EChartTableData {
  caption?: string;
  columns: string[];
  rows: Array<Array<string | number>>;
}

interface EChartBoxProps {
  option: echarts.EChartsCoreOption;
  theme: ThemeMode;
  height?: number | string;
  needsGL?: boolean;
  tableData?: EChartTableData;
  onAxisDateHover?: (date: string | null) => void;
  onBrushRange?: (startIdx: number, endIdx: number) => void;
  onInit?: (instance: echarts.ECharts) => void;
  enableLineXBrush?: boolean;
}

// Extract a readable fallback table from a cartesian option (xAxis data + line/bar
// series), downsampled to at most 60 evenly spaced rows.
function extractTable(option: echarts.EChartsCoreOption): EChartTableData | null {
  const opt = option as {
    xAxis?: { data?: unknown } | Array<{ data?: unknown }>;
    series?:
      | { type?: string; name?: string; data?: unknown }
      | Array<{ type?: string; name?: string; data?: unknown }>;
  };
  const xDefs = Array.isArray(opt.xAxis) ? opt.xAxis : opt.xAxis ? [opt.xAxis] : [];
  const xData = xDefs[0]?.data;
  if (!Array.isArray(xData) || xData.length === 0) return null;

  const seriesDefs = Array.isArray(opt.series) ? opt.series : opt.series ? [opt.series] : [];
  const keep = seriesDefs.filter(
    (s) => s && (s.type === undefined || s.type === "line" || s.type === "bar"),
  );
  if (keep.length === 0) return null;

  const n = xData.length;
  const total = Math.min(n, 60);
  const rows: Array<Array<string | number>> = [];
  for (let i = 0; i < total; i++) {
    const srcIdx = total === 1 ? 0 : Math.round((i * (n - 1)) / (total - 1));
    const row: Array<string | number> = [
      typeof xData[srcIdx] === "object" ? String(xData[srcIdx]) : (xData[srcIdx] as string | number),
    ];
    for (let s = 0; s < keep.length; s++) {
      const data = keep[s].data;
      const raw = Array.isArray(data) ? data[srcIdx] : undefined;
      let cell: string | number;
      if (raw === null || raw === undefined) cell = "";
      else if (typeof raw === "object") {
        const value = (raw as { value?: unknown }).value;
        cell = value === null || value === undefined ? "" : (value as string | number);
      } else cell = raw as string | number;
      row.push(cell);
    }
    rows.push(row);
  }

  const columns = ["Date", ...keep.map((s, i) => s.name ?? `Series ${i + 1}`)];
  return { caption: "Chart data", columns, rows };
}

export const EChartBox: React.FC<EChartBoxProps> = ({
  option,
  theme,
  height = 420,
  needsGL = false,
  tableData,
  onAxisDateHover,
  onBrushRange,
  onInit,
  enableLineXBrush = false,
}) => {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const chartRef = useRef<echarts.ECharts | null>(null);
  const [glReady, setGlReady] = useState<boolean>(() => glLoaded);
  const [showTable, setShowTable] = useState(false);

  const hoverCbRef = useRef(onAxisDateHover);
  const brushCbRef = useRef(onBrushRange);
  const xDatesRef = useRef<string[]>([]);
  const isPointerDownRef = useRef(false);
  const hoverRafRef = useRef(0);
  const lastHoverDateRef = useRef<string | null>(null);
  hoverCbRef.current = onAxisDateHover;
  brushCbRef.current = onBrushRange;

  useEffect(() => {
    if (!needsGL || glReady) return;
    let cancelled = false;
    void ensureEchartsGL().then(() => {
      if (!cancelled) setGlReady(true);
    });
    return () => {
      cancelled = true;
    };
  }, [needsGL, glReady]);

  useEffect(() => {
    const el = containerRef.current;
    if (!el) return;
    if (needsGL && !glReady) return;
    const mod = needsGL ? glEcharts : echarts;
    if (!mod) return;
    // Full-echarts and core instance types are structurally the same runtime class;
    // their .d.ts declarations differ only by a private field, so cast to core type.
    const chart = mod.init(el, undefined, { renderer: "canvas" }) as unknown as echarts.ECharts;
    chartRef.current = chart;
    onInit?.(chart);

    const scheduleHover = (date: string | null) => {
      if (date === lastHoverDateRef.current) return;
      lastHoverDateRef.current = date;
      if (hoverRafRef.current) cancelAnimationFrame(hoverRafRef.current);
      hoverRafRef.current = requestAnimationFrame(() => {
        hoverRafRef.current = 0;
        hoverCbRef.current?.(date);
      });
    };

    const handleAxisPointer = (params: unknown) => {
      if (isPointerDownRef.current || !hoverCbRef.current) return;
      const p = params as { axesInfo?: { value?: number | string; axisDim?: string }[] };
      const xInfo = p?.axesInfo?.find((a) => a.axisDim === "x");
      if (xInfo && xInfo.value !== undefined) {
        const idx = typeof xInfo.value === "number" ? xInfo.value : Number(xInfo.value);
        const dates = xDatesRef.current;
        if (dates && Number.isInteger(idx) && idx >= 0 && idx < dates.length) {
          scheduleHover(dates[idx]);
          return;
        }
      }
    };

    const handleGlobalOut = () => {
      if (isPointerDownRef.current) return;
      scheduleHover(null);
    };

    const handlePointerDown = () => {
      isPointerDownRef.current = true;
    };

    const handlePointerUp = () => {
      isPointerDownRef.current = false;
    };

    const handleBrushSelected = (params: unknown) => {
      const p = params as {
        areas?: { coordRange?: [number, number] }[];
        batch?: { areas?: { coordRange?: [number, number] }[] }[];
      };
      const area = p?.areas?.[0] ?? p?.batch?.[0]?.areas?.[0];
      if (area?.coordRange) {
        const s = Math.max(0, Math.round(area.coordRange[0]));
        const e = Math.max(s, Math.round(area.coordRange[1]));
        if (e > s) brushCbRef.current?.(s, e);
      }
    };

    el.addEventListener("pointerdown", handlePointerDown, { passive: true });
    window.addEventListener("pointerup", handlePointerUp, { passive: true });
    window.addEventListener("pointercancel", handlePointerUp, { passive: true });
    chart.on("updateAxisPointer", handleAxisPointer);
    chart.on("globalout", handleGlobalOut);
    chart.on("brushEnd", handleBrushSelected);

    const ro = new ResizeObserver(() => {
      chart.resize();
    });
    ro.observe(el);

    return () => {
      if (hoverRafRef.current) cancelAnimationFrame(hoverRafRef.current);
      el.removeEventListener("pointerdown", handlePointerDown);
      window.removeEventListener("pointerup", handlePointerUp);
      window.removeEventListener("pointercancel", handlePointerUp);
      ro.disconnect();
      chart.off("updateAxisPointer", handleAxisPointer);
      chart.off("globalout", handleGlobalOut);
      chart.off("brushEnd", handleBrushSelected);
      chart.dispose();
      chartRef.current = null;
    };
    // Re-initialize after lazy echarts-gl loads so 3D layout processors attach cleanly.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [glReady, needsGL]);

  useEffect(() => {
    const chart = chartRef.current;
    if (!chart) return;
    if (needsGL && !glReady) return;
    const xAxisOpt = (option as { xAxis?: { data?: unknown } | Array<{ data?: unknown }> }).xAxis;
    const xList = Array.isArray(xAxisOpt) ? xAxisOpt[0]?.data : xAxisOpt?.data;
    xDatesRef.current = Array.isArray(xList) ? (xList as string[]) : [];
    chart.setOption(option, { notMerge: true, lazyUpdate: false });
    if (enableLineXBrush) {
      chart.dispatchAction({
        type: "takeGlobalCursor",
        key: "brush",
        brushOption: { brushType: "lineX", brushMode: "single" },
      });
    }
  }, [option, theme, enableLineXBrush, needsGL, glReady]);

  const table = useMemo<EChartTableData | null>(
    () => tableData ?? (needsGL ? null : extractTable(option)),
    [option, tableData, needsGL],
  );

  return (
    <>
      <div style={{ position: "relative", width: "100%", height }}>
        <div ref={containerRef} style={{ width: "100%", height: "100%" }} />
        {needsGL && !glReady && (
          <div
            className="mono-num"
            style={{
              position: "absolute",
              inset: 0,
              display: "flex",
              alignItems: "center",
              justifyContent: "center",
              color: "var(--text-muted)",
              fontSize: 12.5,
              background: "var(--bg-surface-elevated)",
            }}
          >
            Loading 3D renderer...
          </div>
        )}
      </div>
      {table && table.rows.length > 0 && (
        <>
          <div style={{ display: "flex", justifyContent: "flex-end", padding: "4px 2px" }}>
            <button
              type="button"
              className="btn btn-sm"
              aria-expanded={showTable}
              onClick={() => setShowTable((s) => !s)}
            >
              Data Table
              <ChevronDown
                size={13}
                style={{
                  transform: showTable ? "rotate(180deg)" : "rotate(0deg)",
                  transition: "transform 160ms ease-out",
                }}
              />
            </button>
          </div>
          <AnimatePresence initial={false}>
            {showTable && (
              <motion.div
                key="chart-data-table"
                initial={{ height: 0, opacity: 0 }}
                animate={{ height: "auto", opacity: 1 }}
                exit={{ height: 0, opacity: 0 }}
                transition={{ duration: 0.18, ease: "easeOut" }}
                style={{ overflow: "hidden" }}
              >
                <div
                  style={{
                    maxHeight: 260,
                    overflowY: "auto",
                    border: "1px solid var(--hairline)",
                    borderRadius: 8,
                    background: "var(--bg-surface)",
                    marginBottom: 8,
                  }}
                >
              <table style={{ width: "100%", borderCollapse: "collapse", fontSize: 11.5 }}>
                <caption
                  style={{
                    captionSide: "top",
                    textAlign: "left",
                    padding: "8px 10px 4px",
                    fontSize: 11,
                    fontWeight: 600,
                    textTransform: "uppercase",
                    letterSpacing: 0.4,
                    color: "var(--text-muted)",
                  }}
                >
                  {table.caption ?? "Data Table"}
                </caption>
                <thead>
                  <tr style={{ borderBottom: "1px solid var(--hairline)" }}>
                    {table.columns.map((col, i) => (
                      <th
                        key={i}
                        scope="col"
                        style={{
                          position: "sticky",
                          top: 0,
                          padding: "5px 8px",
                          textAlign: i === 0 ? "left" : "right",
                          fontWeight: 500,
                          background: "var(--bg-surface-elevated)",
                          color: "var(--text-muted)",
                        }}
                      >
                        {col}
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {table.rows.map((row, r) => (
                    <tr key={r} style={{ borderBottom: "1px solid var(--hairline)" }}>
                      {row.map((cell, c) => (
                        <td
                          key={c}
                          className="mono-num"
                          style={{
                            padding: "4px 8px",
                            textAlign: c === 0 ? "left" : "right",
                            color: "var(--text-primary)",
                            whiteSpace: "nowrap",
                          }}
                        >
                          {cell}
                        </td>
                      ))}
                    </tr>
                  ))}
                </tbody>
              </table>
                </div>
              </motion.div>
            )}
          </AnimatePresence>
        </>
      )}
    </>
  );
};
