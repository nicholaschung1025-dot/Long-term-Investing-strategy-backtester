import React, { useEffect, useRef } from "react";
import * as echarts from "echarts";
import "echarts-gl";
import type { ThemeMode } from "../../api/types";

interface EChartBoxProps {
  option: echarts.EChartsCoreOption;
  theme: ThemeMode;
  height?: number | string;
  onAxisDateHover?: (date: string | null) => void;
  onBrushRange?: (startIdx: number, endIdx: number) => void;
  onInit?: (instance: echarts.ECharts) => void;
  enableLineXBrush?: boolean;
}

export const EChartBox: React.FC<EChartBoxProps> = ({
  option,
  theme,
  height = 420,
  onAxisDateHover,
  onBrushRange,
  onInit,
  enableLineXBrush = false,
}) => {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const chartRef = useRef<echarts.ECharts | null>(null);

  const hoverCbRef = useRef(onAxisDateHover);
  const brushCbRef = useRef(onBrushRange);
  hoverCbRef.current = onAxisDateHover;
  brushCbRef.current = onBrushRange;

  useEffect(() => {
    const el = containerRef.current;
    if (!el) return;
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
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    const chart = chartRef.current;
    if (!chart) return;
    chart.setOption(option, { notMerge: true, lazyUpdate: false });
    if (enableLineXBrush) {
      chart.dispatchAction({
        type: "takeGlobalCursor",
        key: "brush",
        brushOption: { brushType: "lineX", brushMode: "single" },
      });
    }
  }, [option, theme, enableLineXBrush]);

  return <div ref={containerRef} style={{ width: "100%", height }} />;
};
