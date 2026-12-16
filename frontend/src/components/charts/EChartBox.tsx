import React, { useEffect, useRef, useState } from "react";
import * as echarts from "echarts";
import type { ThemeMode } from "../../api/types";

let glLoaded = false;
let glLoadPromise: Promise<unknown> | null = null;

function ensureEchartsGL(): Promise<unknown> {
  if (!glLoadPromise) {
    glLoadPromise = import("echarts-gl").then((mod) => {
      glLoaded = true;
      return mod;
    });
  }
  return glLoadPromise;
}

interface EChartBoxProps {
  option: echarts.EChartsCoreOption;
  theme: ThemeMode;
  height?: number | string;
  needsGL?: boolean;
  onAxisDateHover?: (date: string | null) => void;
  onBrushRange?: (startIdx: number, endIdx: number) => void;
  onInit?: (instance: echarts.ECharts) => void;
  enableLineXBrush?: boolean;
}

export const EChartBox: React.FC<EChartBoxProps> = ({
  option,
  theme,
  height = 420,
  needsGL = false,
  onAxisDateHover,
  onBrushRange,
  onInit,
  enableLineXBrush = false,
}) => {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const chartRef = useRef<echarts.ECharts | null>(null);
  const [glReady, setGlReady] = useState<boolean>(() => glLoaded);

  const hoverCbRef = useRef(onAxisDateHover);
  const brushCbRef = useRef(onBrushRange);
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
    const chart = echarts.init(el, undefined, { renderer: "canvas" });
    chartRef.current = chart;
    onInit?.(chart);

    const handleAxisPointer = (params: unknown) => {
      const p = params as { axesInfo?: { value?: number | string; axisDim?: string }[] };
      const xInfo = p?.axesInfo?.find((a) => a.axisDim === "x");
      if (xInfo && xInfo.value !== undefined) {
        const opt = chart.getOption() as { xAxis?: { data?: string[] }[] };
        const idx = typeof xInfo.value === "number" ? xInfo.value : Number(xInfo.value);
        const dates = opt?.xAxis?.[0]?.data;
        if (dates && Number.isInteger(idx) && idx >= 0 && idx < dates.length) {
          hoverCbRef.current?.(dates[idx]);
          return;
        }
      }
    };

    const handleGlobalOut = () => {
      hoverCbRef.current?.(null);
    };

    const handleBrushSelected = (params: unknown) => {
      const p = params as { batch?: { areas?: { coordRange?: [number, number] }[] }[] };
      const area = p?.batch?.[0]?.areas?.[0];
      if (area?.coordRange) {
        const s = Math.max(0, Math.round(area.coordRange[0]));
        const e = Math.max(s, Math.round(area.coordRange[1]));
        if (e > s) brushCbRef.current?.(s, e);
      }
    };

    chart.on("updateAxisPointer", handleAxisPointer);
    chart.on("globalout", handleGlobalOut);
    chart.on("brushEnd", handleBrushSelected);

    const ro = new ResizeObserver(() => {
      chart.resize();
    });
    ro.observe(el);

    return () => {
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
    chart.setOption(option, { notMerge: true, lazyUpdate: false });
    if (enableLineXBrush) {
      chart.dispatchAction({
        type: "takeGlobalCursor",
        key: "brush",
        brushOption: { brushType: "lineX", brushMode: "single" },
      });
    }
  }, [option, theme, enableLineXBrush, needsGL, glReady]);

  return (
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
  );
};
