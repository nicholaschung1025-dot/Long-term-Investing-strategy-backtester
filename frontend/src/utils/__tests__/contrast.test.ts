import { describe, expect, it } from "vitest";
import monthlyHeatmapRaw from "../../components/charts/MonthlyReturnHeatmap.tsx?raw";
import echartBoxRaw from "../../components/charts/EChartBox.tsx?raw";
import strategyTreeRaw from "../../components/StrategyTreeEditor.tsx?raw";
import comparePageRaw from "../../pages/ComparePage.tsx?raw";
import workbenchPageRaw from "../../pages/WorkbenchPage.tsx?raw";

// NOTE: `tokens.css?raw` cannot be used here. Vitest runs with `css: false` by
// default and its `vitest:css-empty-post` plugin replaces *any* `.css` module
// (including `?raw` imports) with `export default ""` before our code runs.
//
// @types/node is not installed either, so the fs module is imported with a
// computed specifier ("node:" + "fs"): the runtime still externalizes the
// builtin, while `npx tsc --noEmit` never tries to resolve it (no new deps).
const { readFileSync } = (await import("node:" + "fs")) as {
  readFileSync: (path: URL | string, encoding: string) => string;
};

// Read the design tokens from the real file — it stays the single source of truth.
const tokensCss = readFileSync(
  new URL("../../styles/tokens.css", import.meta.url),
  "utf-8",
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
    tokens[match[1]] = match[2];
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

      // parseThemeTokens keys omit the leading "--"; REQUIRED_PAIRS use full names.
      const name = (token: string) => token.replace(/^--/, "");
      for (const [fg, bg] of REQUIRED_PAIRS) {
        expect(tokens[name(fg)], `${fg} must be a hex token in ${theme}`).toMatch(/^#[0-9a-fA-F]{6}$/);
        expect(tokens[name(bg)], `${bg} must be a hex token in ${theme}`).toMatch(/^#[0-9a-fA-F]{6}$/);
        const ratio = contrastRatio(tokens[name(fg)], tokens[name(bg)]);
        expect(
          ratio,
          `${fg} (${tokens[name(fg)]}) on ${bg} (${tokens[name(bg)]}) in ${theme} = ${ratio.toFixed(2)}:1`,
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

// A component may only reference hex values that exist verbatim in tokens.css.
// WorkbenchPage.tsx's print tear sheet intentionally hard-codes light-theme
// token shades (#181816 / #64615a / #d6d1c4), so the scan allows exact token
// matches and still rejects anything unknown.
const TOKEN_HEXES: Set<string> = (() => {
  const hexes = new Set<string>();
  for (const theme of ["light", "dark"] as const) {
    for (const value of Object.values(parseThemeTokens(theme))) {
      hexes.add(value.toUpperCase());
    }
  }
  return hexes;
})();

describe("hard-coded hex colors in components/pages match tokens.css", () => {
  const sources: Array<[string, string]> = [
    ["MonthlyReturnHeatmap.tsx", monthlyHeatmapRaw],
    ["EChartBox.tsx", echartBoxRaw],
    ["StrategyTreeEditor.tsx", strategyTreeRaw],
    ["ComparePage.tsx", comparePageRaw],
    ["WorkbenchPage.tsx", workbenchPageRaw],
  ];

  for (const [name, source] of sources) {
    it(`${name} only uses hex values defined in tokens.css`, () => {
      const stripped = stripComments(source);
      const matches = stripped.match(HEX_LITERAL) ?? [];
      const offenders = matches.filter((hex) => !TOKEN_HEXES.has(hex.toUpperCase()));
      expect(
        offenders,
        `${name} must use design tokens (var(--...)) or exact tokens.css shades instead of unknown hex: ${offenders.join(", ")}`,
      ).toEqual([]);
    });
  }
});
