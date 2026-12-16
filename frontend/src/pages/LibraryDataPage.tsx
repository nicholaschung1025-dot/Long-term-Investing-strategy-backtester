import React, { useState } from "react";
import { Database, Download, Loader2, RefreshCw, Trash2, Upload } from "lucide-react";
import { api } from "../api/client";
import type { CacheMeta, RunSummaryRecord, StrategyPreset, StrategyRecord } from "../api/types";
import { fmtPct } from "../utils/format";
import { formatRunStrategies, formatRunWindow } from "../utils/runs";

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

  const handleCsvUpload = async () => {
    if (!csvSymbol.trim() || !csvFile) return;
    setError(null);
    setMessage(null);
    try {
      const meta = await api.importCsv(csvSymbol, csvFile);
      setMessage(`Imported CSV for ${meta.symbol} (${meta.row_count} rows, ${meta.first_date} → ${meta.last_date}).`);
      setCsvSymbol("");
      setCsvFile(null);
      await onRefreshAll();
    } catch (e) {
      setError(e instanceof Error ? e.message : "CSV upload failed");
    }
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
            disabled={!csvSymbol.trim() || !csvFile}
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
                        onClick={async () => {
                          await api.deleteCsvOverride(t.symbol);
                          await onRefreshAll();
                        }}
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
                style={{
                  padding: 10,
                  border: "1px solid var(--hairline)",
                  borderRadius: "var(--radius-sm)",
                  display: "flex",
                  justifyContent: "space-between",
                  alignItems: "center",
                  gap: 10,
                }}
              >
                <div>
                  <div style={{ fontWeight: 600 }}>{p.name}</div>
                  <div style={{ fontSize: 12, color: "var(--text-muted)" }}>{p.description}</div>
                </div>
                <button type="button" className="btn btn-sm" onClick={() => onLoadStrategy(p.name, p)}>
                  Load
                </button>
              </div>
            ))}
          </div>
        </div>

        <div className="hairline-panel" style={{ padding: 14 }}>
          <div className="section-kicker" style={{ marginBottom: 10 }}>
            Saved Custom Strategies ({savedStrategies.length})
          </div>
          {savedStrategies.length === 0 ? (
            <div style={{ color: "var(--text-muted)", fontSize: 12.5 }}>
              Click <b>Save</b> in the Workbench to store custom strategies in SQLite.
            </div>
          ) : (
            <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
              {savedStrategies.map((s) => (
                <div
                  key={s.id}
                  style={{
                    padding: 10,
                    border: "1px solid var(--hairline)",
                    borderRadius: "var(--radius-sm)",
                    display: "flex",
                    justifyContent: "space-between",
                    alignItems: "center",
                    gap: 10,
                  }}
                >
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
                      onClick={async () => {
                        await api.deleteStrategy(s.id);
                        await onRefreshAll();
                      }}
                    >
                      <Trash2 size={12} />
                    </button>
                  </div>
                </div>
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
              {runs.map((r) => {
                const cagr = r.summary?.primary_metrics?.twr_cagr_nominal;
                return (
                  <tr key={r.id} style={{ borderBottom: "1px solid var(--hairline)" }}>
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
                        onClick={async () => {
                          await api.deleteRun(r.id);
                          await onRefreshAll();
                        }}
                      >
                        <Trash2 size={12} />
                      </button>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        )}
      </div>
    </div>
  );
};
