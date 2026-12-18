import type { ThemeMode } from "../api/types";

const HTML_ESCAPE_MAP: Record<string, string> = {
  "&": "&amp;",
  "<": "&lt;",
  ">": "&gt;",
  '"': "&quot;",
  "'": "&#39;",
};

export function escapeHtml(value: unknown): string {
  return String(value ?? "").replace(/[&<>"']/g, (ch) => HTML_ESCAPE_MAP[ch]);
}

function normalizeCurrencyCode(currency?: string): string {
  const code = (currency || "USD").trim().toUpperCase();
  return code || "USD";
}

export function fmtCurrency(val: number | null | undefined, compact = false, currency = "USD"): string {
  if (val === null || val === undefined || !Number.isFinite(val)) return "—";
  const ccy = normalizeCurrencyCode(currency);
  const opts: Intl.NumberFormatOptions =
    compact && Math.abs(val) >= 1_000_000
      ? {
          style: "currency",
          currency: ccy,
          notation: "compact",
          maximumFractionDigits: 2,
        }
      : {
          style: "currency",
          currency: ccy,
          maximumFractionDigits: Math.abs(val) >= 1000 ? 0 : 2,
        };
  try {
    return new Intl.NumberFormat("en-US", opts).format(val);
  } catch {
    return new Intl.NumberFormat("en-US", { ...opts, currency: "USD" }).format(val);
  }
}

export function fmtPct(val: number | null | undefined, digits = 2, signed = false): string {
  if (val === null || val === undefined || !Number.isFinite(val)) return "—";
  const pct = val * 100;
  const prefix = signed && pct > 0 ? "+" : "";
  return `${prefix}${pct.toFixed(digits)}%`;
}

export function fmtNum(val: number | null | undefined, digits = 2): string {
  if (val === null || val === undefined || !Number.isFinite(val)) return "—";
  return val.toFixed(digits);
}

export function fmtVarianceUsd(val: number | null | undefined, currency = "USD"): string {
  if (val === null || val === undefined || !Number.isFinite(val)) return "—";
  const ccy = normalizeCurrencyCode(currency);
  if (Math.abs(val) < 1000) {
    return `${val.toFixed(0)} ${ccy}²`;
  }
  const formatted = new Intl.NumberFormat("en-US", {
    notation: "compact",
    maximumFractionDigits: 2,
  }).format(val);
  return `${formatted} ${ccy}²`;
}

export interface ChartThemePalette {
  bgGround: string;
  bgSurface: string;
  bgFrosted: string;
  hairline: string;
  textPrimary: string;
  textMuted: string;
  accent: string;
  seriesPrimary: string;
  seriesReal: string;
  seriesBenchmark: string;
  seriesDrawdown: string;
  seriesDrawdownFill: string;
  seriesMarker: string;
  crisisBand: string;
  crisisBandBorder: string;
  chartGrid: string;
  positive: string;
  negative: string;
  palette: string[];
  fontSans: string;
  fontMono: string;
}

export function getChartTokens(_theme: ThemeMode): ChartThemePalette {
  const cs = getComputedStyle(document.documentElement);
  const v = (name: string, fallback: string) => cs.getPropertyValue(name).trim() || fallback;
  return {
    bgGround: v("--bg-ground", "#f7f5f0"),
    bgSurface: v("--bg-surface-elevated", "#fbfaf7"),
    bgFrosted: v("--bg-frosted", "rgba(247,245,240,0.9)"),
    hairline: v("--hairline", "#d6d1c4"),
    textPrimary: v("--text-primary", "#181816"),
    textMuted: v("--text-muted", "#64615a"),
    accent: v("--accent", "#155e3d"),
    seriesPrimary: v("--series-primary", "#155e3d"),
    seriesReal: v("--series-real", "#3f3f3a"),
    seriesBenchmark: v("--series-benchmark", "#78716c"),
    seriesDrawdown: v("--series-drawdown", "#9b2226"),
    seriesDrawdownFill: v("--series-drawdown-fill", "rgba(155,34,38,0.14)"),
    seriesMarker: v("--series-marker", "#b45309"),
    crisisBand: v("--crisis-band", "rgba(155,34,38,0.08)"),
    crisisBandBorder: v("--crisis-band-border", "rgba(155,34,38,0.24)"),
    chartGrid: v("--chart-grid", "rgba(214,209,196,0.65)"),
    positive: v("--positive", "#155e3d"),
    negative: v("--negative", "#9b2226"),
    palette: [
      v("--palette-0", "#155e3d"),
      v("--palette-1", "#1d4ed8"),
      v("--palette-2", "#b45309"),
      v("--palette-3", "#0f766e"),
      v("--palette-4", "#64615a"),
      v("--palette-5", "#9b2226"),
    ],
    fontSans: v("--font-sans", "IBM Plex Sans, sans-serif"),
    fontMono: v("--font-mono", "JetBrains Mono, monospace"),
  };
}

export function downsampleIndices(len: number, maxPoints = 48): number[] {
  if (len <= 0) return [];
  if (len <= maxPoints) return Array.from({ length: len }, (_, i) => i);
  const step = (len - 1) / (maxPoints - 1);
  return Array.from({ length: maxPoints }, (_, i) => Math.round(i * step));
}
