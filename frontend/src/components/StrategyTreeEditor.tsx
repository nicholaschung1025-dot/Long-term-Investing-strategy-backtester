import React, { useEffect, useState } from "react";
import {
  ArrowDown,
  ArrowUp,
  Braces,
  Check,
  Code2,
  GitBranch,
  GripVertical,
  Plus,
  Sparkles,
  Trash2,
} from "lucide-react";
import type {
  AssetNode,
  Combinator,
  CompareOperator,
  Condition,
  FilterRankNode,
  IfElseNode,
  IndicatorKind,
  Operand,
  StrategyNode,
  WeightNode,
} from "../api/types";

interface StrategyTreeEditorProps {
  tree: StrategyNode;
  onChange: (next: StrategyNode) => void;
  hoveredDate: string | null;
  activeNodeIds: Set<string>;
  activeBranchLabel: string | null;
}

let uidSeq = 1;
export function genNodeId(prefix = "n"): string {
  uidSeq += 1;
  return `${prefix}_${Date.now().toString(36)}_${uidSeq}`;
}

export function ensureNodeIds(node: StrategyNode): StrategyNode {
  const id = node.id || genNodeId(node.type.slice(0, 2));
  if (node.type === "asset") return { ...node, id };
  if (node.type === "weight") {
    return { ...node, id, children: node.children.map(ensureNodeIds) };
  }
  if (node.type === "if_else") {
    return {
      ...node,
      id,
      then_branch: ensureNodeIds(node.then_branch),
      else_branch: ensureNodeIds(node.else_branch),
    };
  }
  return {
    ...node,
    id,
    candidates: node.candidates.map((c) => ({ ...c, id: c.id || genNodeId("as") })),
  };
}

function defaultAsset(symbol = "SPY"): AssetNode {
  return { id: genNodeId("as"), type: "asset", symbol };
}

function defaultWeight(): WeightNode {
  return {
    id: genNodeId("wt"),
    type: "weight",
    method: "equal",
    lookback_days: 60,
    weights: null,
    children: [defaultAsset("SPY"), defaultAsset("AGG")],
  };
}

function defaultIfElse(): IfElseNode {
  return {
    id: genNodeId("if"),
    type: "if_else",
    combinator: "AND",
    conditions: [
      {
        left: { kind: "indicator", symbol: "SPY", indicator: "price", window: null },
        operator: ">",
        right: { kind: "indicator", symbol: "SPY", indicator: "sma", window: 200 },
      },
    ],
    then_branch: defaultAsset("QQQ"),
    else_branch: defaultAsset("IEF"),
  };
}

function defaultFilterRank(): FilterRankNode {
  return {
    id: genNodeId("fr"),
    type: "filter_rank",
    metric: "cum_return",
    window: 126,
    select: "top",
    count: 2,
    weight_method: "equal",
    vol_lookback_days: 60,
    candidates: [defaultAsset("SPY"), defaultAsset("QQQ"), defaultAsset("IEF"), defaultAsset("GLD")],
  };
}

function makeNodeByKind(kind: StrategyNode["type"]): StrategyNode {
  if (kind === "asset") return defaultAsset("SPY");
  if (kind === "weight") return defaultWeight();
  if (kind === "if_else") return defaultIfElse();
  return defaultFilterRank();
}

const INDICATOR_OPTIONS: { value: IndicatorKind; label: string; needsWindow: boolean }[] = [
  { value: "price", label: "Price", needsWindow: false },
  { value: "sma", label: "SMA", needsWindow: true },
  { value: "ema", label: "EMA", needsWindow: true },
  { value: "cum_return", label: "Cum Return", needsWindow: true },
  { value: "rsi", label: "RSI", needsWindow: true },
  { value: "drawdown", label: "Drawdown", needsWindow: true },
  { value: "volatility", label: "Volatility", needsWindow: true },
];

const OperandEditor: React.FC<{
  operand: Operand;
  onChange: (next: Operand) => void;
}> = ({ operand, onChange }) => {
  const indMeta =
    operand.kind === "indicator"
      ? INDICATOR_OPTIONS.find((o) => o.value === operand.indicator)
      : null;

  return (
    <div style={{ display: "inline-flex", alignItems: "center", gap: 4, flexWrap: "wrap" }}>
      <select
        className="select"
        style={{ height: 26, fontSize: 11.5 }}
        value={operand.kind}
        onChange={(e) => {
          if (e.target.value === "constant") {
            onChange({ kind: "constant", value: 0 });
          } else {
            onChange({ kind: "indicator", symbol: "SPY", indicator: "sma", window: 200 });
          }
        }}
      >
        <option value="indicator">Indicator</option>
        <option value="constant">Constant</option>
      </select>

      {operand.kind === "constant" ? (
        <input
          type="number"
          step="any"
          className="input mono-num"
          style={{ width: 68, height: 26, fontSize: 11.5 }}
          value={operand.value}
          onChange={(e) => onChange({ kind: "constant", value: Number(e.target.value) || 0 })}
        />
      ) : (
        <>
          <input
            type="text"
            className="input mono-num"
            style={{ width: 58, height: 26, fontSize: 11.5, textTransform: "uppercase" }}
            value={operand.symbol}
            onChange={(e) => onChange({ ...operand, symbol: e.target.value.toUpperCase() })}
            placeholder="SPY"
          />
          <select
            className="select"
            style={{ height: 26, fontSize: 11.5 }}
            value={operand.indicator}
            onChange={(e) => {
              const ind = e.target.value as IndicatorKind;
              const meta = INDICATOR_OPTIONS.find((o) => o.value === ind);
              onChange({
                ...operand,
                indicator: ind,
                window: meta?.needsWindow ? operand.window || 200 : null,
              });
            }}
          >
            {INDICATOR_OPTIONS.map((o) => (
              <option key={o.value} value={o.value}>
                {o.label}
              </option>
            ))}
          </select>
          {indMeta?.needsWindow && (
            <input
              type="number"
              min={1}
              className="input mono-num"
              style={{ width: 56, height: 26, fontSize: 11.5 }}
              value={operand.window ?? 200}
              onChange={(e) =>
                onChange({ ...operand, window: Math.max(1, Number(e.target.value) || 1) })
              }
              title="Lookback days"
            />
          )}
        </>
      )}
    </div>
  );
};

interface NodeBlockProps {
  node: StrategyNode;
  depth: number;
  onChange: (next: StrategyNode) => void;
  onDelete?: () => void;
  onMove?: (dir: -1 | 1) => void;
  draggableProps?: {
    onDragStart: () => void;
    onDragOver: (e: React.DragEvent) => void;
    onDrop: () => void;
  };
  activeNodeIds: Set<string>;
  hoveredDate: string | null;
  labelBadge?: string;
}

const NodeBlock: React.FC<NodeBlockProps> = ({
  node,
  depth,
  onChange,
  onDelete,
  onMove,
  draggableProps,
  activeNodeIds,
  hoveredDate,
  labelBadge,
}) => {
  const isLit = Boolean(hoveredDate && node.id && activeNodeIds.has(node.id));
  const [dragIdx, setDragIdx] = useState<number | null>(null);

  const railColor = isLit
    ? "var(--accent)"
    : node.type === "if_else"
      ? "var(--warning)"
      : node.type === "filter_rank"
        ? "var(--palette-1)"
        : "var(--hairline-strong)";

  return (
    <div
      draggable={Boolean(draggableProps)}
      onDragStart={(e) => {
        if (draggableProps) {
          e.stopPropagation();
          draggableProps.onDragStart();
        }
      }}
      onDragOver={(e) => {
        if (draggableProps) {
          e.preventDefault();
          e.stopPropagation();
          draggableProps.onDragOver(e);
        }
      }}
      onDrop={(e) => {
        if (draggableProps) {
          e.preventDefault();
          e.stopPropagation();
          draggableProps.onDrop();
        }
      }}
      style={{
        position: "relative",
        borderLeft: `2px solid ${railColor}`,
        paddingLeft: 10,
        marginLeft: depth === 0 ? 0 : 4,
        marginTop: depth === 0 ? 0 : 8,
        paddingTop: 4,
        paddingBottom: 4,
        background: isLit ? "var(--accent-tint)" : "transparent",
        borderRadius: "0 4px 4px 0",
        transition: "background-color 160ms ease, border-color 160ms ease",
      }}
    >
      {/* Header Row */}
      <div
        style={{
          display: "flex",
          alignItems: "center",
          justifyContent: "space-between",
          gap: 6,
          flexWrap: "wrap",
          marginBottom: node.type === "asset" ? 0 : 6,
        }}
      >
        <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
          {draggableProps && (
            <span
              title="Drag to reorder"
              style={{ cursor: "grab", color: "var(--text-muted)", display: "inline-flex" }}
            >
              <GripVertical size={13} />
            </span>
          )}

          {labelBadge && (
            <span
              className="mono-num"
              style={{
                fontSize: 10,
                fontWeight: 600,
                padding: "1px 5px",
                borderRadius: 2,
                border: "1px solid var(--hairline)",
                background: "var(--bg-surface)",
                color: "var(--text-muted)",
              }}
            >
              {labelBadge}
            </span>
          )}

          <select
            className="select"
            style={{ height: 26, fontSize: 12, fontWeight: 600 }}
            value={node.type}
            onChange={(e) => {
              const nextKind = e.target.value as StrategyNode["type"];
              if (nextKind !== node.type) onChange(makeNodeByKind(nextKind));
            }}
          >
            <option value="weight">WEIGHT</option>
            <option value="if_else">IF / ELSE</option>
            <option value="filter_rank">FILTER & RANK</option>
            <option value="asset">ASSET</option>
          </select>

          {node.type === "asset" && (
            <input
              type="text"
              className="input mono-num"
              style={{ width: 84, height: 26, fontWeight: 600, textTransform: "uppercase" }}
              value={node.symbol}
              onChange={(e) => onChange({ ...node, symbol: e.target.value.toUpperCase() })}
              placeholder="TICKER"
            />
          )}

          {node.type === "weight" && (
            <>
              <select
                className="select"
                style={{ height: 26, fontSize: 12 }}
                value={node.method}
                onChange={(e) => {
                  const method = e.target.value as WeightNode["method"];
                  const weights =
                    method === "specified"
                      ? node.children.map(() => Number((1 / Math.max(1, node.children.length)).toFixed(4)))
                      : null;
                  onChange({ ...node, method, weights });
                }}
              >
                <option value="equal">Equal Weight</option>
                <option value="specified">Specified %</option>
                <option value="inverse_vol">Inverse Volatility</option>
              </select>
              {node.method === "inverse_vol" && (
                <div style={{ display: "inline-flex", alignItems: "center", gap: 4 }}>
                  <span style={{ fontSize: 11, color: "var(--text-muted)" }}>Lookback</span>
                  <input
                    type="number"
                    min={5}
                    className="input mono-num"
                    style={{ width: 56, height: 26, fontSize: 12 }}
                    value={node.lookback_days ?? 60}
                    onChange={(e) =>
                      onChange({ ...node, lookback_days: Math.max(5, Number(e.target.value) || 60) })
                    }
                  />
                </div>
              )}
            </>
          )}

          {node.type === "if_else" && (
            <select
              className="select"
              style={{ height: 26, fontSize: 12 }}
              value={node.combinator}
              onChange={(e) => onChange({ ...node, combinator: e.target.value as Combinator })}
            >
              <option value="AND">ALL (AND)</option>
              <option value="OR">ANY (OR)</option>
            </select>
          )}

          {isLit && hoveredDate && (
            <span className="tag-pill accent mono-num" style={{ fontWeight: 600 }}>
              <Sparkles size={10} />
              ACTIVE ON {hoveredDate}
            </span>
          )}
        </div>

        <div style={{ display: "flex", alignItems: "center", gap: 2 }}>
          {onMove && (
            <>
              <button type="button" className="btn btn-ghost btn-sm" onClick={() => onMove(-1)} title="Move up">
                <ArrowUp size={12} />
              </button>
              <button type="button" className="btn btn-ghost btn-sm" onClick={() => onMove(1)} title="Move down">
                <ArrowDown size={12} />
              </button>
            </>
          )}
          {onDelete && (
            <button type="button" className="btn btn-ghost btn-sm" onClick={onDelete} title="Remove node">
              <Trash2 size={12} />
            </button>
          )}
        </div>
      </div>

      {/* Body for WeightNode */}
      {node.type === "weight" && (
        <div>
          {node.children.map((child, idx) => {
            const specifiedPct =
              node.method === "specified"
                ? Math.round(((node.weights?.[idx] ?? 1 / node.children.length) * 100 + Number.EPSILON) * 10) /
                  10
                : null;
            return (
              <div key={child.id || idx} style={{ marginTop: 4 }}>
                {node.method === "specified" && (
                  <div style={{ display: "flex", alignItems: "center", gap: 6, marginLeft: 6, marginBottom: 2 }}>
                    <span style={{ fontSize: 11, color: "var(--text-muted)" }}>Target</span>
                    <input
                      type="number"
                      step="0.5"
                      min={0}
                      max={100}
                      className="input mono-num"
                      style={{ width: 64, height: 24, fontSize: 11.5 }}
                      value={specifiedPct ?? 0}
                      onChange={(e) => {
                        const pct = Math.max(0, Number(e.target.value) || 0) / 100;
                        const nextW = [...(node.weights ?? node.children.map(() => 1 / node.children.length))];
                        nextW[idx] = Number(pct.toFixed(6));
                        onChange({ ...node, weights: nextW });
                      }}
                    />
                    <span className="mono-num" style={{ fontSize: 11, color: "var(--text-muted)" }}>
                      %
                    </span>
                  </div>
                )}
                <NodeBlock
                  node={child}
                  depth={depth + 1}
                  hoveredDate={hoveredDate}
                  activeNodeIds={activeNodeIds}
                  onChange={(updated) => {
                    const nextChildren = [...node.children];
                    nextChildren[idx] = updated;
                    onChange({ ...node, children: nextChildren });
                  }}
                  onMove={
                    node.children.length > 1
                      ? (dir) => {
                          const target = idx + dir;
                          if (target < 0 || target >= node.children.length) return;
                          const nextChildren = [...node.children];
                          const [moved] = nextChildren.splice(idx, 1);
                          nextChildren.splice(target, 0, moved);
                          let nextW = node.weights ? [...node.weights] : null;
                          if (nextW) {
                            const [mw] = nextW.splice(idx, 1);
                            nextW.splice(target, 0, mw);
                          }
                          onChange({ ...node, children: nextChildren, weights: nextW });
                        }
                      : undefined
                  }
                  draggableProps={{
                    onDragStart: () => setDragIdx(idx),
                    onDragOver: () => {},
                    onDrop: () => {
                      if (dragIdx === null || dragIdx === idx) return;
                      const nextChildren = [...node.children];
                      const [moved] = nextChildren.splice(dragIdx, 1);
                      nextChildren.splice(idx, 0, moved);
                      let nextW = node.weights ? [...node.weights] : null;
                      if (nextW) {
                        const [mw] = nextW.splice(dragIdx, 1);
                        nextW.splice(idx, 0, mw);
                      }
                      setDragIdx(null);
                      onChange({ ...node, children: nextChildren, weights: nextW });
                    },
                  }}
                  onDelete={
                    node.children.length > 1
                      ? () => {
                          const nextChildren = node.children.filter((_, i) => i !== idx);
                          const nextW = node.weights ? node.weights.filter((_, i) => i !== idx) : null;
                          onChange({ ...node, children: nextChildren, weights: nextW });
                        }
                      : undefined
                  }
                />
              </div>
            );
          })}

          <div style={{ display: "flex", gap: 6, marginTop: 8, marginLeft: 4, flexWrap: "wrap" }}>
            <button
              type="button"
              className="btn btn-sm"
              onClick={() => {
                const nextChildren = [...node.children, defaultAsset("SPY")];
                const nextW = node.weights ? [...node.weights, 0.1] : null;
                onChange({ ...node, children: nextChildren, weights: nextW });
              }}
            >
              <Plus size={12} /> Asset
            </button>
            <button
              type="button"
              className="btn btn-sm"
              onClick={() => {
                const nextChildren = [...node.children, defaultIfElse()];
                const nextW = node.weights ? [...node.weights, 0.1] : null;
                onChange({ ...node, children: nextChildren, weights: nextW });
              }}
            >
              <GitBranch size={12} /> If / Else
            </button>
            <button
              type="button"
              className="btn btn-sm"
              onClick={() => {
                const nextChildren = [...node.children, defaultFilterRank()];
                const nextW = node.weights ? [...node.weights, 0.1] : null;
                onChange({ ...node, children: nextChildren, weights: nextW });
              }}
            >
              <Plus size={12} /> Rank
            </button>
          </div>
        </div>
      )}

      {/* Body for IfElseNode */}
      {node.type === "if_else" && (
        <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
          {node.conditions.map((cond, idx) => (
            <div
              key={idx}
              style={{
                display: "flex",
                alignItems: "center",
                gap: 6,
                flexWrap: "wrap",
                padding: "5px 8px",
                border: "1px solid var(--hairline)",
                borderRadius: "var(--radius-sm)",
                background: "var(--bg-surface)",
              }}
            >
              <OperandEditor
                operand={cond.left}
                onChange={(left) => {
                  const nextConds = [...node.conditions];
                  nextConds[idx] = { ...cond, left };
                  onChange({ ...node, conditions: nextConds });
                }}
              />
              <select
                className="select mono-num"
                style={{ height: 26, fontSize: 12, fontWeight: 600 }}
                value={cond.operator}
                onChange={(e) => {
                  const nextConds = [...node.conditions];
                  nextConds[idx] = { ...cond, operator: e.target.value as CompareOperator };
                  onChange({ ...node, conditions: nextConds });
                }}
              >
                <option value=">">&gt;</option>
                <option value=">=">&gt;=</option>
                <option value="<">&lt;</option>
                <option value="<=">&lt;=</option>
              </select>
              <OperandEditor
                operand={cond.right}
                onChange={(right) => {
                  const nextConds = [...node.conditions];
                  nextConds[idx] = { ...cond, right };
                  onChange({ ...node, conditions: nextConds });
                }}
              />
              {node.conditions.length > 1 && (
                <button
                  type="button"
                  className="btn btn-ghost btn-sm"
                  onClick={() =>
                    onChange({
                      ...node,
                      conditions: node.conditions.filter((_, i) => i !== idx),
                    })
                  }
                >
                  <Trash2 size={12} />
                </button>
              )}
            </div>
          ))}

          <div>
            <button
              type="button"
              className="btn btn-sm"
              onClick={() => {
                const extra: Condition = {
                  left: { kind: "indicator", symbol: "SPY", indicator: "rsi", window: 14 },
                  operator: "<",
                  right: { kind: "constant", value: 70 },
                };
                onChange({ ...node, conditions: [...node.conditions, extra] });
              }}
            >
              <Plus size={12} /> Condition
            </button>
          </div>

          <NodeBlock
            node={node.then_branch}
            depth={depth + 1}
            labelBadge="THEN"
            hoveredDate={hoveredDate}
            activeNodeIds={activeNodeIds}
            onChange={(then_branch) => onChange({ ...node, then_branch })}
          />
          <NodeBlock
            node={node.else_branch}
            depth={depth + 1}
            labelBadge="ELSE"
            hoveredDate={hoveredDate}
            activeNodeIds={activeNodeIds}
            onChange={(else_branch) => onChange({ ...node, else_branch })}
          />
        </div>
      )}

      {/* Body for FilterRankNode */}
      {node.type === "filter_rank" && (
        <div
          style={{
            display: "flex",
            flexDirection: "column",
            gap: 6,
            padding: "6px 8px",
            border: "1px solid var(--hairline)",
            borderRadius: "var(--radius-sm)",
            background: "var(--bg-surface)",
          }}
        >
          <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
            <select
              className="select"
              style={{ height: 26, fontSize: 12 }}
              value={node.select}
              onChange={(e) => onChange({ ...node, select: e.target.value as FilterRankNode["select"] })}
            >
              <option value="top">Top</option>
              <option value="bottom">Bottom</option>
            </select>
            <input
              type="number"
              min={1}
              className="input mono-num"
              style={{ width: 52, height: 26, fontSize: 12 }}
              value={node.count}
              onChange={(e) => onChange({ ...node, count: Math.max(1, Number(e.target.value) || 1) })}
            />
            <span style={{ fontSize: 12, color: "var(--text-muted)" }}>by</span>
            <select
              className="select"
              style={{ height: 26, fontSize: 12 }}
              value={node.metric}
              onChange={(e) => onChange({ ...node, metric: e.target.value as FilterRankNode["metric"] })}
            >
              <option value="cum_return">Cum Return</option>
              <option value="volatility">Volatility</option>
              <option value="rsi">RSI</option>
              <option value="drawdown">Drawdown</option>
            </select>
            <span style={{ fontSize: 12, color: "var(--text-muted)" }}>Window</span>
            <input
              type="number"
              min={5}
              className="input mono-num"
              style={{ width: 60, height: 26, fontSize: 12 }}
              value={node.window}
              onChange={(e) => onChange({ ...node, window: Math.max(5, Number(e.target.value) || 60) })}
            />
            <select
              className="select"
              style={{ height: 26, fontSize: 12 }}
              value={node.weight_method}
              onChange={(e) =>
                onChange({ ...node, weight_method: e.target.value as FilterRankNode["weight_method"] })
              }
            >
              <option value="equal">Equal Weight</option>
              <option value="inverse_vol">Inverse Vol</option>
            </select>
          </div>
          <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
            <span style={{ fontSize: 11.5, color: "var(--text-muted)" }}>Candidates:</span>
            <input
              type="text"
              className="input mono-num"
              style={{ flex: 1, height: 26, fontSize: 12, textTransform: "uppercase" }}
              value={node.candidates.map((c) => c.symbol).join(", ")}
              onChange={(e) => {
                const syms = e.target.value
                  .split(",")
                  .map((s) => s.trim().toUpperCase())
                  .filter(Boolean);
                const nextCandidates = (syms.length ? syms : ["SPY"]).map((sym, i) => ({
                  id: node.candidates[i]?.id || genNodeId("as"),
                  type: "asset" as const,
                  symbol: sym,
                }));
                onChange({ ...node, candidates: nextCandidates });
              }}
              placeholder="SPY, QQQ, IEF, GLD"
            />
          </div>
        </div>
      )}
    </div>
  );
};

export const StrategyTreeEditor: React.FC<StrategyTreeEditorProps> = ({
  tree,
  onChange,
  hoveredDate,
  activeNodeIds,
  activeBranchLabel,
}) => {
  const [mode, setMode] = useState<"visual" | "json">("visual");
  const [jsonText, setJsonText] = useState<string>(() => JSON.stringify(tree, null, 2));
  const [jsonErr, setJsonErr] = useState<string | null>(null);

  useEffect(() => {
    if (mode === "visual") {
      setJsonText(JSON.stringify(tree, null, 2));
      setJsonErr(null);
    }
  }, [tree, mode]);

  const applyJson = () => {
    try {
      const parsed = JSON.parse(jsonText) as StrategyNode;
      if (!parsed || typeof parsed !== "object" || !("type" in parsed)) {
        setJsonErr("Root JSON must contain a valid strategy node 'type'.");
        return;
      }
      onChange(ensureNodeIds(parsed));
      setJsonErr(null);
      setMode("visual");
    } catch (err) {
      setJsonErr(err instanceof Error ? err.message : "Invalid JSON");
    }
  };

  return (
    <div style={{ padding: "12px 14px", borderBottom: "1px solid var(--hairline)" }}>
      <div
        style={{
          display: "flex",
          alignItems: "center",
          justifyContent: "space-between",
          gap: 8,
          marginBottom: 10,
        }}
      >
        <div>
          <div className="section-kicker">Strategy Allocation Tree</div>
          {hoveredDate && activeBranchLabel && (
            <div className="mono-num" style={{ fontSize: 11, color: "var(--accent)", marginTop: 2 }}>
              {hoveredDate}: {activeBranchLabel}
            </div>
          )}
        </div>

        <div className="segmented">
          <button
            type="button"
            className={mode === "visual" ? "active" : ""}
            onClick={() => setMode("visual")}
          >
            <Braces size={11} style={{ marginRight: 4, verticalAlign: "text-bottom" }} />
            Visual
          </button>
          <button
            type="button"
            className={mode === "json" ? "active" : ""}
            onClick={() => {
              setJsonText(JSON.stringify(tree, null, 2));
              setMode("json");
            }}
          >
            <Code2 size={11} style={{ marginRight: 4, verticalAlign: "text-bottom" }} />
            JSON
          </button>
        </div>
      </div>

      {mode === "visual" ? (
        <NodeBlock
          node={tree}
          depth={0}
          onChange={onChange}
          hoveredDate={hoveredDate}
          activeNodeIds={activeNodeIds}
        />
      ) : (
        <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
          <textarea
            className="input mono-num"
            style={{
              width: "100%",
              height: 290,
              padding: 10,
              fontSize: 12,
              lineHeight: 1.45,
              resize: "vertical",
            }}
            value={jsonText}
            onChange={(e) => setJsonText(e.target.value)}
            spellCheck={false}
          />
          {jsonErr && <div style={{ color: "var(--negative)", fontSize: 12 }}>{jsonErr}</div>}
          <div style={{ display: "flex", justifyContent: "flex-end", gap: 8 }}>
            <button type="button" className="btn btn-sm" onClick={() => navigator.clipboard?.writeText(jsonText)}>
              Copy JSON
            </button>
            <button type="button" className="btn btn-primary btn-sm" onClick={applyJson}>
              <Check size={12} /> Apply JSON
            </button>
          </div>
        </div>
      )}
    </div>
  );
};
