import React, { useState } from "react";
import { AnimatePresence, motion } from "framer-motion";
import { Database, Download, Loader2, RefreshCw, Trash2, Upload } from "lucide-react";
import { api } from "../api/client";
import type { CacheMeta, RunSummaryRecord, StrategyPreset, StrategyRecord } from "../api/types";
import { fmtPct } from "../utils/format";
import { formatRunStrategies, formatRunWindow } from "../utils/runs";

// Aceternity-style gliding hover highlight shared across a card grid.
const CardHoverBackdrop: React.FC<{ active: boolean; layoutId: string }> = ({ active, layoutId }) => (
  <AnimatePresence>
    {active && (
      <motion.span
        layoutId={layoutId}
        initial={{ opacity: 0 }}
        animate={{ opacity: 1 }}
        exit={{ opacity: 0 }}
        transition={{ type: "spring", stiffness: 460, damping: 36 }}
        style={{
          position: "absolute",
          inset: 0,
          borderRadius: "var(--radius-md)",
          background: "var(--accent-tint)",
          border: "1px solid color-mix(in srgb, var(--accent) 28%, transparent)",
          pointerEvents: "none",
          zIndex: 0,
        }}
      />
    )}
  </AnimatePresence>
);

interface LibraryDataPageProps {
  tickers: CacheMeta[];
  presets: StrategyPreset[];
  savedStrategies: StrategyRecord[];
  runs: RunSummaryRecord[];
  onRefreshAll: () => Promise<void>;
  onLoadStrategy: (name: string, presetOrRecord: StrategyPreset | StrategyRecord) => void;
  onLoadRun: (runId: string) => Promise<void>;
}

export const LibraryDataPage: React.FC<LibraryDataPageProps> = ({
  tickers,
  presets,
  savedStrategies,
  runs,
  onRefreshAll,
  onLoadStrategy,
  onLoadRun,
}) => {
  const [refreshSymbols, setRefreshSymbols] = useState("SPY, QQQ, TLT, GLD, AGG, IEF, VTI");
  const [refreshBusy, setRefreshBusy] = useState(false);
  const [csvSymbol, setCsvSymbol] = useState("");
  const [csvFile, setCsvFile] = useState<File | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [actionBusy, setActionBusy] = useState(false);
  // Aceternity-style shared hover highlights (one per card grid).
  const [hoveredPresetId, setHoveredPresetId] = useState<string | null>(null);
  const [hoveredSavedId, setHoveredSavedId] = useState<string | null>(null);
  const customSavedStrategies = savedStrategies.filter((s) => !s.is_preset);

  const handleRefresh = async () => {
    const syms = refreshSymbols
      .split(",")
      .map((s) => s.trim().toUpperCase())
      .filter(Boolean);
    if (!syms.length) return;
    setRefreshBusy(true);
    setMessage(null);
    setError(null);
    try {
      const res = await api.refreshTickers({ symbols: syms, include_macro: true, force: false });
      const errEntries = Object.entries(res.errors);
      setMessage(
        `Refreshed: ${res.refreshed.join(", ") || "none"}${
          res.skipped_csv.length ? ` · Skipped CSV: ${res.skipped_csv.join(", ")}` : ""
        }`,
      );
      if (errEntries.length) {
        setError(errEntries.map(([k, v]) => `${k}: ${v}`).join("; "));
      }
      await onRefreshAll();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Refresh failed");
    } finally {
      setRefreshBusy(false);
    }
  };

  const runAction = async (fn: () => Promise<void>) => {
    if (actionBusy) return;
    setActionBusy(true);
    setError(null);
    setMessage(null);
    try {
      await fn();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Action failed");
    } finally {
      setActionBusy(false);
    }
  };

  const handleCsvUpload = async () => {
    if (!csvSymbol.trim() || !csvFile) return;
    await runAction(async () => {
      const meta = await api.importCsv(csvSymbol, csvFile);
      setMessage(`Imported CSV for ${meta.symbol} (${meta.row_count} rows, ${meta.first_date} → ${meta.last_date}).`);
      setCsvSymbol("");
      setCsvFile(null);
      await onRefreshAll();
    });
  };

  return (
    <div style={{ padding: 16, display: "flex", flexDirection: "column", gap: 16 }}>
      {/* Data Cache Manager */}
      <div className="hairline-panel" style={{ padding: 14 }}>
        <div
          style={{
            display: "flex",
            justifyContent: "space-between",
            alignItems: "center",
            flexWrap: "wrap",
            gap: 10,
            marginBottom: 12,
          }}
        >
          <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
            <Database size={16} color="var(--accent)" />
            <h2 className="serif-title" style={{ margin: 0, fontSize: 18 }}>
              Local Parquet Data Cache ({tickers.length} datasets)
            </h2>
          </div>

          <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
            <input
              type="text"
              className="input mono-num"
              style={{ width: 260 }}
              value={refreshSymbols}
              onChange={(e) => setRefreshSymbols(e.target.value)}
            />
            <button type="button" className="btn btn-primary" onClick={handleRefresh} disabled={refreshBusy}>
              {refreshBusy ? <Loader2 size={14} /> : <RefreshCw size={14} />}
              <span>Refresh Market + Macro</span>
            </button>
          </div>
        </div>

        {/* CSV Import */}
        <div
          style={{
            display: "flex",
            alignItems: "center",
            gap: 8,
            flexWrap: "wrap",
            padding: 10,
            marginBottom: 12,
            border: "1px dashed var(--hairline-strong)",
            borderRadius: "var(--radius-sm)",
            background: "var(--bg-surface)",
          }}
        >
          <span className="section-kicker">Manual CSV Override</span>
          <input
            type="text"
            className="input mono-num"
            placeholder="SYMBOL"
            style={{ width: 96, textTransform: "uppercase" }}
            value={csvSymbol}
            onChange={(e) => setCsvSymbol(e.target.value.toUpperCase())}
          />
          <input
            type="file"
            accept=".csv"
            onChange={(e) => setCsvFile(e.target.files?.[0] ?? null)}
            style={{ fontSize: 12 }}
          />
          <button
            type="button"
            className="btn btn-sm"
            disabled={!csvSymbol.trim() || !csvFile || actionBusy}
            onClick={handleCsvUpload}
          >
            <Upload size={12} /> Import CSV
          </button>
        </div>

        {message && <div style={{ color: "var(--positive)", fontSize: 12.5, marginBottom: 8 }}>{message}</div>}
        {error && <div style={{ color: "var(--negative)", fontSize: 12.5, marginBottom: 8 }}>{error}</div>}

        <div style={{ overflowX: "auto" }}>
          <table style={{ width: "100%", borderCollapse: "collapse", fontSize: 12.5 }}>
            <thead>
              <tr style={{ borderBottom: "1px solid var(--hairline)", color: "var(--text-muted)", textAlign: "left" }}>
                <th style={{ padding: "6px 8px" }}>Symbol</th>
                <th style={{ padding: "6px 8px" }}>Source</th>
                <th style={{ padding: "6px 8px" }}>First Date</th>
                <th style={{ padding: "6px 8px" }}>Last Date</th>
                <th style={{ padding: "6px 8px", textAlign: "right" }}>Rows</th>
                <th style={{ padding: "6px 8px", textAlign: "right" }}>Actions</th>
              </tr>
            </thead>
            <tbody>
              {tickers.map((t) => (
                <tr key={t.symbol} style={{ borderBottom: "1px solid var(--hairline)" }}>
                  <td className="mono-num" style={{ padding: "6px 8px", fontWeight: 600 }}>
                    {t.symbol}
                  </td>
                  <td style={{ padding: "6px 8px" }}>
                    <span className={`tag-pill ${t.source === "csv" ? "accent" : ""}`}>{t.source}</span>
                  </td>
                  <td className="mono-num" style={{ padding: "6px 8px" }}>
                    {t.first_date}
                  </td>
                  <td className="mono-num" style={{ padding: "6px 8px" }}>
                    {t.last_date}
                  </td>
                  <td className="mono-num" style={{ padding: "6px 8px", textAlign: "right" }}>
                    {t.row_count.toLocaleString()}
                  </td>
                  <td style={{ padding: "6px 8px", textAlign: "right" }}>
                    {t.source === "csv" && (
                      <button
                        type="button"
                        className="btn btn-sm"
                        disabled={actionBusy}
                        onClick={() =>
                          void runAction(async () => {
                            await api.deleteCsvOverride(t.symbol);
                            await onRefreshAll();
                          })
                        }
                      >
                        <Trash2 size={11} /> Remove Override
                      </button>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>

      {/* Presets & Saved Strategies */}
      <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(360px, 1fr))", gap: 14 }}>
        <div className="hairline-panel" style={{ padding: 14 }}>
          <div className="section-kicker" style={{ marginBottom: 10 }}>
            Built-in Strategy Presets ({presets.length})
          </div>
          <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
            {presets.map((p) => (
              <div
                key={p.id}
                onMouseEnter={() => setHoveredPresetId(p.id)}
                onMouseLeave={() => setHoveredPresetId(null)}
                style={{
                  position: "relative",
                  padding: 10,
                  border: "1px solid var(--hairline)",
                  borderRadius: "var(--radius-sm)",
                }}
              >
                <CardHoverBackdrop active={hoveredPresetId === p.id} layoutId="library-preset-hover" />
                <div style={{ position: "relative", zIndex: 1, display: "flex", justifyContent: "space-between", alignItems: "center", gap: 10 }}>
                  <div>
                    <div style={{ fontWeight: 600 }}>{p.name}</div>
                    <div style={{ fontSize: 12, color: "var(--text-muted)" }}>{p.description}</div>
                  </div>
                  <button type="button" className="btn btn-sm" onClick={() => onLoadStrategy(p.name, p)}>
                    Load
                  </button>
                </div>
              </div>
            ))}
          </div>
        </div>

        <div className="hairline-panel" style={{ padding: 14 }}>
          <div className="section-kicker" style={{ marginBottom: 10 }}>
            Saved Custom Strategies ({customSavedStrategies.length})
          </div>
          {customSavedStrategies.length === 0 ? (
            <div style={{ color: "var(--text-muted)", fontSize: 12.5 }}>
              Click <b>Save</b> in the Workbench to store custom strategies in SQLite.
            </div>
          ) : (
            <div className="animated-list-scroll" style={{ display: "flex", flexDirection: "column", gap: 8 }}>
              {customSavedStrategies.map((s, idx) => (
                <motion.div
                  key={s.id}
                  initial={{ opacity: 0, y: 6 }}
                  animate={{ opacity: 1, y: 0 }}
                  transition={{ duration: 0.16, delay: Math.min(idx * 0.025, 0.2) }}
                  onMouseEnter={() => setHoveredSavedId(s.id)}
                  onMouseLeave={() => setHoveredSavedId(null)}
                  style={{
                    position: "relative",
                    padding: 10,
                    border: "1px solid var(--hairline)",
                    borderRadius: "var(--radius-sm)",
                  }}
                >
                  <CardHoverBackdrop active={hoveredSavedId === s.id} layoutId="library-saved-hover" />
                  <div style={{ position: "relative", zIndex: 1, display: "flex", justifyContent: "space-between", alignItems: "center", gap: 10 }}>
                    <div>
                      <div style={{ fontWeight: 600 }}>{s.name}</div>
                      <div className="mono-num" style={{ fontSize: 11, color: "var(--text-muted)" }}>
                        Updated {s.updated_at.slice(0, 10)}
                      </div>
                    </div>
                    <div style={{ display: "flex", gap: 6 }}>
                      <button type="button" className="btn btn-sm" onClick={() => onLoadStrategy(s.name, s)}>
                        Load
                      </button>
                      <button
                        type="button"
                        className="btn btn-ghost btn-sm"
                        disabled={actionBusy}
                        onClick={() =>
                          void runAction(async () => {
                            await api.deleteStrategy(s.id);
                            await onRefreshAll();
                          })
                        }
                      >
                        <Trash2 size={12} />
                      </button>
                    </div>
                  </div>
                </motion.div>
              ))}
            </div>
          )}
        </div>
      </div>

      {/* Saved Run Snapshots */}
      <div className="hairline-panel" style={{ padding: 14 }}>
        <div className="section-kicker" style={{ marginBottom: 10 }}>
          Run History Snapshots ({runs.length})
        </div>
        {runs.length === 0 ? (
          <div style={{ color: "var(--text-muted)", fontSize: 12.5 }}>No saved runs yet.</div>
        ) : (
          <div className="animated-list-scroll" style={{ overflowX: "auto" }}>
            <table style={{ width: "100%", borderCollapse: "collapse", fontSize: 12.5 }}>
              <thead>
                <tr style={{ borderBottom: "1px solid var(--hairline)", color: "var(--text-muted)", textAlign: "left" }}>
                  <th style={{ padding: "6px 8px" }}>Title</th>
                  <th style={{ padding: "6px 8px" }}>Window</th>
                  <th style={{ padding: "6px 8px" }}>Strategies</th>
                  <th style={{ padding: "6px 8px", textAlign: "right" }}>Actions</th>
                </tr>
              </thead>
              <tbody>
                {runs.map((r, idx) => {
                  const cagr = r.summary?.primary_metrics?.twr_cagr_nominal;
                  const fingerprint = r.summary?.data_fingerprint;
                  const provenanceTooltip = fingerprint
                    ? Object.entries(r.summary?.symbol_provenance ?? {})
                        .map(([sym, prov]) => `${sym}: ${prov}`)
                        .join(" · ") || "Data fingerprint"
                    : "";
                  return (
                    <motion.tr
                      key={r.id}
                      initial={{ opacity: 0, y: 6 }}
                      animate={{ opacity: 1, y: 0 }}
                      transition={{ duration: 0.16, delay: Math.min(idx * 0.025, 0.2) }}
                      style={{ borderBottom: "1px solid var(--hairline)" }}
                    >
                      <td style={{ padding: "6px 8px", fontWeight: 600 }}>
                        <span>{r.title}</span>
                        {typeof cagr === "number" && Number.isFinite(cagr) && (
                          <span
                            className="tag-pill mono-num"
                            style={{
                              marginLeft: 8,
                              color: cagr >= 0 ? "var(--positive)" : "var(--negative)",
                            }}
                          >
                            {fmtPct(cagr, 1, true)}
                          </span>
                        )}
                        {fingerprint && (
                          <span
                            className="mono-num"
                            title={provenanceTooltip}
                            style={{
                              marginLeft: 8,
                              fontSize: 11,
                              color: "var(--text-muted)",
                              border: "1px solid var(--hairline)",
                              background: "var(--bg-surface-elevated)",
                              borderRadius: 4,
                              padding: "1px 5px",
                            }}
                          >
                            #{fingerprint.slice(0, 8)}
                          </span>
                        )}
                      </td>
                      <td className="mono-num" style={{ padding: "6px 8px" }}>
                        {formatRunWindow(r)}
                      </td>
                      <td style={{ padding: "6px 8px", color: "var(--text-muted)" }}>
                        {formatRunStrategies(r)}
                      </td>
                      <td style={{ padding: "6px 8px", textAlign: "right", display: "flex", justifyContent: "flex-end", gap: 6 }}>
                        <button type="button" className="btn btn-sm" onClick={() => onLoadRun(r.id)}>
                          Inspect
                        </button>
                        <a className="btn btn-sm" href={api.exportRunUrl(r.id, "csv")} style={{ textDecoration: "none" }}>
                          <Download size={11} /> CSV
                        </a>
                        <button
                          type="button"
                          className="btn btn-ghost btn-sm"
                          disabled={actionBusy}
                          onClick={() =>
                            void runAction(async () => {
                              await api.deleteRun(r.id);
                              await onRefreshAll();
                            })
                          }
                        >
                          <Trash2 size={12} />
                        </button>
                      </td>
                    </motion.tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </div>
  );
};
