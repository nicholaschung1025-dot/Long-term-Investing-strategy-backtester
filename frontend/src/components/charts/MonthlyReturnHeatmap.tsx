import React, { useMemo, useState } from "react";
import type { MonthlyReturnEntry } from "../../api/types";
import { fmtPct } from "../../utils/format";

interface MonthlyReturnHeatmapProps {
  monthlyReturns?: MonthlyReturnEntry[];
  dates?: string[];
  nav?: number[];
  title?: string;
}

const MONTH_LABELS = [
  "Jan",
  "Feb",
  "Mar",
  "Apr",
  "May",
  "Jun",
  "Jul",
  "Aug",
  "Sep",
  "Oct",
  "Nov",
  "Dec",
];

function buildEntries(
  monthlyReturns: MonthlyReturnEntry[] | undefined,
  dates: string[] | undefined,
  nav: number[] | undefined,
): MonthlyReturnEntry[] {
  if (monthlyReturns && monthlyReturns.length > 0) return monthlyReturns;
  if (!dates || !nav || dates.length === 0 || nav.length !== dates.length) return [];
  // Mirrors backend compute_monthly_returns: each month's return is measured from
  // the previous month-end NAV (first month uses its own first NAV), in percent.
  const entries: MonthlyReturnEntry[] = [];
  let segKey = "";
  let segStart = 0;
  let prevMonthEnd: number | null = null;

  const closeSegment = (endIdx: number) => {
    const [year, month] = segKey.split("-").map(Number);
    const base = prevMonthEnd ?? nav[segStart];
    const monthEnd = nav[endIdx];
    prevMonthEnd = monthEnd;
    if (Number.isFinite(base) && base > 0 && Number.isFinite(monthEnd)) {
      const pct = (monthEnd / base - 1) * 100;
      if (Number.isFinite(pct)) {
        entries.push({ year, month, return_pct: pct });
      }
    }
  };

  for (let i = 0; i < dates.length; i++) {
    const key = dates[i].slice(0, 7);
    if (key !== segKey) {
      if (segKey) closeSegment(i - 1);
      segKey = key;
      segStart = i;
    }
  }
  if (segKey) closeSegment(dates.length - 1);
  return entries;
}

export const MonthlyReturnHeatmap: React.FC<MonthlyReturnHeatmapProps> = ({
  monthlyReturns,
  dates,
  nav,
  title,
}) => {
  const [hovered, setHovered] = useState<{ year: number; month: number } | null>(null);

  const years = useMemo(() => {
    const entries = buildEntries(monthlyReturns, dates, nav);
    const byYear = new Map<number, (MonthlyReturnEntry | null)[]>();
    for (const e of entries) {
      let row = byYear.get(e.year);
      if (!row) {
        row = Array.from({ length: 12 }, () => null);
        byYear.set(e.year, row);
      }
      row[e.month - 1] = e;
    }
    return [...byYear.entries()]
      .sort((a, b) => a[0] - b[0])
      .map(([year, months]) => {
        // Monthly returns are chained (base = prior month-end), so compounding is valid;
        // months with no data contribute 0% (their move is folded into the next base).
        const compounded = months.reduce(
          (acc, e) => acc * (1 + (e ? e.return_pct : 0) / 100),
          1,
        );
        return { year, months, ytd: (compounded - 1) * 100 };
      });
  }, [monthlyReturns, dates, nav]);

  if (years.length === 0) return null;

  const maxAbs = Math.max(
    ...years.flatMap(({ months }) => months.map((e) => (e ? Math.abs(e.return_pct) : 0))),
    1e-9,
  );

  const cellStyle = (pct: number): React.CSSProperties => {
    const mix = Math.round(12 + 58 * Math.min(1, Math.abs(pct) / maxAbs));
    return {
      background: `color-mix(in srgb, ${pct >= 0 ? "var(--positive)" : "var(--negative)"} ${mix}%, var(--bg-surface))`,
    };
  };

  const thBase: React.CSSProperties = {
    padding: "5px 6px",
    fontWeight: 500,
    textAlign: "right",
    color: "var(--text-muted)",
  };

  return (
    <div style={{ overflowX: "auto" }}>
      <table style={{ width: "100%", borderCollapse: "collapse", fontSize: 11.5 }}>
        <caption
          style={{
            captionSide: "top",
            textAlign: "left",
            padding: "0 0 8px 0",
            fontSize: 11,
            fontWeight: 600,
            textTransform: "uppercase",
            letterSpacing: 0.4,
            color: "var(--text-muted)",
          }}
        >
          {title ?? "Monthly Returns"}
        </caption>
        <thead>
          <tr style={{ borderBottom: "1px solid var(--hairline)" }}>
            <th scope="col" style={{ ...thBase, textAlign: "left" }}>
              Year
            </th>
            {MONTH_LABELS.map((m, mIdx) => (
              <th
                key={m}
                scope="col"
                className={hovered?.month === mIdx + 1 ? "heatmap-axis-active" : undefined}
                style={{ ...thBase, padding: "5px 4px" }}
              >
                {m}
              </th>
            ))}
            <th scope="col" style={{ ...thBase, borderLeft: "1px solid var(--hairline)" }}>
              YTD
            </th>
          </tr>
        </thead>
        <tbody onMouseLeave={() => setHovered(null)}>
          {years.map(({ year, months, ytd }) => (
            <tr key={year} style={{ borderBottom: "1px solid var(--hairline)" }}>
              <th
                scope="row"
                className={`mono-num${hovered?.year === year ? " heatmap-axis-active" : ""}`}
                style={{ padding: "5px 6px", textAlign: "left", fontWeight: 600 }}
              >
                {year}
              </th>
              {months.map((e, idx) => {
                const isExact = hovered?.year === year && hovered.month === idx + 1;
                const isCross = hovered !== null && !isExact && (hovered.year === year || hovered.month === idx + 1);
                const cellCls = `mono-num heatmap-cell${isCross ? " heatmap-cross-tint" : ""}${isExact ? " heatmap-cell-active" : ""}`;
                return e ? (
                  <td
                    key={idx}
                    className={cellCls}
                    style={{ padding: "5px 4px", textAlign: "right", ...cellStyle(e.return_pct) }}
                    title={`${MONTH_LABELS[idx]} ${year}: ${fmtPct(e.return_pct / 100, 2, true)}`}
                    onMouseEnter={() => setHovered({ year, month: idx + 1 })}
                  >
                    {fmtPct(e.return_pct / 100, 1, true)}
                  </td>
                ) : (
                  <td
                    key={idx}
                    className={cellCls}
                    style={{ padding: "5px 4px", textAlign: "right", color: "var(--text-muted)" }}
                    onMouseEnter={() => setHovered({ year, month: idx + 1 })}
                  >
                    —
                  </td>
                );
              })}
              <td
                className="mono-num"
                style={{
                  padding: "5px 6px",
                  textAlign: "right",
                  fontWeight: 600,
                  borderLeft: "1px solid var(--hairline)",
                  color: ytd >= 0 ? "var(--positive)" : "var(--negative)",
                }}
                title={`${year} YTD: ${fmtPct(ytd / 100, 2, true)}`}
              >
                {fmtPct(ytd / 100, 1, true)}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
};
