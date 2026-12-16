import { describe, expect, it } from "vitest";
import monthlyHeatmapRaw from "../../components/charts/MonthlyReturnHeatmap.tsx?raw";
import echartBoxRaw from "../../components/charts/EChartBox.tsx?raw";
import strategyTreeRaw from "../../components/StrategyTreeEditor.tsx?raw";
import comparePageRaw from "../../pages/ComparePage.tsx?raw";
import workbenchPageRaw from "../../pages/WorkbenchPage.tsx?raw";

// @ts-ignore — @types/node is not installed in this project (vitest runtime resolves it)
import { readFileSync } from "node:fs";

const tokensCss = readFileSync(
  new URL("../../styles/tokens.css", import.meta.url),
  "utf8",
);

// --- WCAG 2.1 relative luminance & contrast ratio (exact formula) ---

function linearChannel(value: number): number {
  const s = value / 255;
  return s <= 0.03928 ? s / 12.92 : Math.pow((s + 0.055) / 1.055, 2.4);
}

function relativeLuminance(hex: string): number {
  const digits = hex.replace("#", "");
  return (
    0.2126 * linearChannel(parseInt(digits.slice(0, 2), 16)) +
    0.7152 * linearChannel(parseInt(digits.slice(2, 4), 16)) +
    0.0722 * linearChannel(parseInt(digits.slice(4, 6), 16))
  );
}

function contrastRatio(foreground: string, background: string): number {
  const l1 = relativeLuminance(foreground);
  const l2 = relativeLuminance(background);
  return (Math.max(l1, l2) + 0.05) / (Math.min(l1, l2) + 0.05);
}

// --- Token parsing from tokens.css ---

type Theme = "light" | "dark";

function parseThemeTokens(theme: Theme): Record<string, string> {
  const blockMatch = tokensCss.match(
    new RegExp(`\\[data-theme="${theme}"\\]\\s*\\{([^}]*)\\}`),
  );
  if (!blockMatch) {
    throw new Error(`[data-theme="${theme}"] block not found in tokens.css`);
  }

  const tokens: Record<string, string> = {};
  const tokenPattern = /--([a-z0-9-]+):\s*(#[0-9a-fA-F]{6})\b/g;
  let match: RegExpExecArray | null;
  while ((match = tokenPattern.exec(blockMatch[1])) !== null) {
    tokens[`--${match[1]}`] = match[2];
  }
  return tokens;
}

const REQUIRED_PAIRS: Array<[string, string]> = [
  ["--text-primary", "--bg-ground"],
  ["--text-primary", "--bg-surface"],
  ["--text-primary", "--bg-surface-elevated"],
  ["--text-muted", "--bg-ground"],
  ["--on-accent", "--accent"],
];

describe("WCAG AA token contrast (tokens.css)", () => {
  for (const theme of ["light", "dark"] as const) {
    it(`theme "${theme}": required foreground/background pairs meet 4.5:1`, () => {
      const tokens = parseThemeTokens(theme);

      for (const [fg, bg] of REQUIRED_PAIRS) {
        expect(tokens[fg], `${fg} must be a hex token in ${theme}`).toMatch(/^#[0-9a-fA-F]{6}$/);
        expect(tokens[bg], `${bg} must be a hex token in ${theme}`).toMatch(/^#[0-9a-fA-F]{6}$/);
        const ratio = contrastRatio(tokens[fg], tokens[bg]);
        expect(
          ratio,
          `${fg} (${tokens[fg]}) on ${bg} (${tokens[bg]}) in ${theme} = ${ratio.toFixed(2)}:1`,
        ).toBeGreaterThanOrEqual(4.5);
      }
    });
  }
});

// --- Hard-coded hex scan in chart / page sources ---

function stripComments(source: string): string {
  return source
    .replace(/\/\*[\s\S]*?\*\//g, "")
    .replace(/\/\/[^\n]*/g, "");
}

const HEX_LITERAL = /#[0-9a-fA-F]{3,8}\b/g;

describe("no hard-coded hex colors in components/pages", () => {
  const sources: Array<[string, string]> = [
    ["MonthlyReturnHeatmap.tsx", monthlyHeatmapRaw],
    ["EChartBox.tsx", echartBoxRaw],
    ["StrategyTreeEditor.tsx", strategyTreeRaw],
    ["ComparePage.tsx", comparePageRaw],
    // The .print-only tear sheet intentionally fixes ink-on-paper colors for @media print.
    ["WorkbenchPage.tsx", workbenchPageRaw.split('className="print-only"')[0]],
  ];

  for (const [name, source] of sources) {
    it(`${name} contains zero hard-coded #hex literals`, () => {
      const stripped = stripComments(source);
      const matches = stripped.match(HEX_LITERAL) ?? [];
      expect(
        matches,
        `${name} should use design tokens (var(--...)) instead of hard-coded hex`,
      ).toEqual([]);
    });
  }
});
