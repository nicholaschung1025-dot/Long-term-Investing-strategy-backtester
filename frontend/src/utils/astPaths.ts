import type { Operand, StrategyNode } from "../api/types";

export interface SweepPathCandidate {
  target: "ast" | "config";
  path: string;
  label: string;
  suggestedValues: string;
}

export const CONFIG_SWEEP_CANDIDATES: SweepPathCandidate[] = [
  {
    target: "config",
    path: "rebalance.calendar",
    label: "Rebalance Calendar",
    suggestedValues: "none, monthly, quarterly, annual",
  },
  {
    target: "config",
    path: "friction.slippage_bps",
    label: "Slippage (bps)",
    suggestedValues: "0, 5, 10, 20",
  },
  {
    target: "config",
    path: "rebalance.drift_threshold",
    label: "Drift Threshold Band",
    suggestedValues: "0.02, 0.05, 0.10, 0.15",
  },
  {
    target: "config",
    path: "dca.base_amount",
    label: "DCA Base Amount ($)",
    suggestedValues: "0, 500, 1000, 2000",
  },
];

function uniqueSortedNumbers(nums: number[]): string {
  return Array.from(new Set(nums))
    .sort((a, b) => a - b)
    .join(", ");
}

function suggestWindowValues(base: number): string {
  return uniqueSortedNumbers([
    Math.max(5, Math.round(base * 0.5)),
    Math.max(5, Math.round(base * 0.75)),
    Math.max(5, Math.round(base)),
    Math.round(base * 1.25),
    Math.round(base * 1.5),
  ]);
}

function suggestWeightValues(base: number): string {
  const candidates = [base - 0.2, base - 0.1, base, base + 0.1, base + 0.2]
    .map((v) => Number(Math.max(0.05, Math.min(0.95, v)).toFixed(2)));
  return uniqueSortedNumbers(candidates);
}

function astFieldPath(node: StrategyNode, dotPath: string, localField: string): string {
  if (node.id) {
    return `node:${node.id}:${localField}`;
  }
  return dotPath ? `${dotPath}.${localField}` : localField;
}

function collectOperandCandidate(
  parent: StrategyNode,
  operand: Operand,
  localField: string,
  dotPrefix: string,
  out: SweepPathCandidate[],
) {
  if (operand.kind === "indicator") {
    if (operand.window !== null && operand.window !== undefined && operand.indicator !== "price") {
      out.push({
        target: "ast",
        path: astFieldPath(parent, dotPrefix, `${localField}.window`),
        label: `AST: ${operand.symbol} ${operand.indicator.toUpperCase()} window`,
        suggestedValues: suggestWindowValues(operand.window),
      });
    }
    return;
  }
  if (operand.kind === "macro") {
    if (operand.window !== null && operand.window !== undefined) {
      out.push({
        target: "ast",
        path: astFieldPath(parent, dotPrefix, `${localField}.window`),
        label: `AST: Macro ${operand.series} window`,
        suggestedValues: suggestWindowValues(operand.window),
      });
    }
    return;
  }
  const v = operand.value;
  const vals =
    v >= 15 && v <= 85
      ? uniqueSortedNumbers([Math.max(5, v - 15), Math.max(5, v - 5), v, Math.min(95, v + 5), Math.min(95, v + 15)])
      : uniqueSortedNumbers([Number((v - 0.1).toFixed(2)), v, Number((v + 0.1).toFixed(2))]);
  out.push({
    target: "ast",
    path: astFieldPath(parent, dotPrefix, `${localField}.value`),
    label: `AST: constant (${v})`,
    suggestedValues: vals,
  });
}

export function extractSweepableAstPaths(tree: StrategyNode): SweepPathCandidate[] {
  const out: SweepPathCandidate[] = [];

  const visit = (node: StrategyNode, dotPrefix: string) => {
    if (node.type === "weight") {
      if (node.method === "inverse_vol") {
        const base = node.lookback_days ?? 60;
        out.push({
          target: "ast",
          path: astFieldPath(node, dotPrefix, "lookback_days"),
          label: `AST: inverse_vol lookback (${base}d)`,
          suggestedValues: suggestWindowValues(base),
        });
      } else if (node.method === "specified" && node.weights) {
        node.weights.forEach((w, idx) => {
          out.push({
            target: "ast",
            path: astFieldPath(node, dotPrefix, `weights[${idx}]`),
            label: `AST: child[${idx}] target weight (${Math.round(w * 100)}%)`,
            suggestedValues: suggestWeightValues(w),
          });
        });
      }
      node.children.forEach((child, idx) => {
        visit(child, dotPrefix ? `${dotPrefix}.children[${idx}]` : `children[${idx}]`);
      });
    } else if (node.type === "if_else") {
      node.conditions.forEach((cond, idx) => {
        collectOperandCandidate(node, cond.left, `conditions[${idx}].left`, dotPrefix, out);
        collectOperandCandidate(node, cond.right, `conditions[${idx}].right`, dotPrefix, out);
      });
      visit(node.then_branch, dotPrefix ? `${dotPrefix}.then_branch` : "then_branch");
      visit(node.else_branch, dotPrefix ? `${dotPrefix}.else_branch` : "else_branch");
    } else if (node.type === "filter_rank") {
      out.push({
        target: "ast",
        path: astFieldPath(node, dotPrefix, "window"),
        label: `AST: rank ${node.metric} window (${node.window}d)`,
        suggestedValues: suggestWindowValues(node.window),
      });
      if (node.candidates.length >= 2) {
        const maxC = Math.min(node.candidates.length, 4);
        const counts = Array.from({ length: maxC }, (_, i) => i + 1).join(", ");
        out.push({
          target: "ast",
          path: astFieldPath(node, dotPrefix, "count"),
          label: `AST: rank top/bottom count (${node.count})`,
          suggestedValues: counts,
        });
      }
      if (node.weight_method === "inverse_vol") {
        const base = node.vol_lookback_days ?? 60;
        out.push({
          target: "ast",
          path: astFieldPath(node, dotPrefix, "vol_lookback_days"),
          label: `AST: rank vol lookback (${base}d)`,
          suggestedValues: suggestWindowValues(base),
        });
      }
    }
  };

  visit(tree, "");
  return out;
}
