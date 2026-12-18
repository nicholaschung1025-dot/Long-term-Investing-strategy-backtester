import React, { useEffect, useMemo, useState } from "react";
import { Download } from "lucide-react";
import type { BacktestRunResponse, LedgerEntry } from "../api/types";
import { api } from "../api/client";
import { fmtCurrency } from "../utils/format";

interface LedgerTableProps {
  ledger: LedgerEntry[];
  runId: string | null;
  fullRun?: BacktestRunResponse | null;
  currency?: string;
}

export const LedgerTable: React.FC<LedgerTableProps> = ({ ledger, runId, fullRun, currency = "USD" }) => {
  const [typeFilter, setTypeFilter] = useState<string>("ALL");
  const [symbolQuery, setSymbolQuery] = useState<string>("");
  const [page, setPage] = useState(0);
  const pageSize = 50;

  useEffect(() => {
    setPage(0);
  }, [ledger]);

  const eventTypes = useMemo(() => {
    const s = new Set(ledger.map((l) => l.event_type));
    return ["ALL", ...Array.from(s).sort()];
  }, [ledger]);

  const filtered = useMemo(() => {
    const q = symbolQuery.trim().toUpperCase();
    return ledger.filter((row) => {
      if (typeFilter !== "ALL" && row.event_type !== typeFilter) return false;
      if (q && !row.symbol.toUpperCase().includes(q) && !row.notes.toUpperCase().includes(q)) return false;
      return true;
    });
  }, [ledger, typeFilter, symbolQuery]);

  const totalPages = Math.max(1, Math.ceil(filtered.length / pageSize));
  const slice = filtered.slice(page * pageSize, (page + 1) * pageSize);

  const downloadFallback = (format: "csv" | "json") => {
    if (runId) {
      window.open(api.exportRunUrl(runId, format), "_blank");
      return;
    }
    const content =
      format === "json"
        ? JSON.stringify(fullRun ?? ledger, null, 2)
        : [
            "date,event_type,symbol,shares_delta,price,gross_amount,tax,fee_slippage,net_cash_impact,notes",
            ...ledger.map(
              (r) =>
                `${r.date},${r.event_type},${r.symbol},${r.shares_delta},${r.price},${r.gross_amount},${r.tax},${r.fee_slippage},${r.net_cash_impact},"${r.notes.replace(/"/g, '""')}"`,
            ),
          ].join("\n");
    const blob = new Blob([content], { type: format === "json" ? "application/json" : "text/csv" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `backtest-ledger.${format}`;
    a.click();
    URL.revokeObjectURL(url);
  };

  return (
    <div style={{ padding: 14 }}>
      <div
        style={{
          display: "flex",
          alignItems: "center",
          justifyContent: "space-between",
          gap: 8,
          flexWrap: "wrap",
          marginBottom: 10,
        }}
      >
        <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
          <select
            className="select"
            value={typeFilter}
            onChange={(e) => {
              setTypeFilter(e.target.value);
              setPage(0);
            }}
          >
            {eventTypes.map((et) => (
              <option key={et} value={et}>
                {et}
              </option>
            ))}
          </select>
          <input
            type="text"
            className="input"
            placeholder="Filter symbol or note..."
            value={symbolQuery}
            onChange={(e) => {
              setSymbolQuery(e.target.value);
              setPage(0);
            }}
            style={{ width: 180 }}
          />
          <span className="mono-num" style={{ fontSize: 11.5, color: "var(--text-muted)" }}>
            {filtered.length.toLocaleString()} entries
          </span>
        </div>

        <div style={{ display: "flex", gap: 6 }}>
          <button type="button" className="btn btn-sm" onClick={() => downloadFallback("csv")}>
            <Download size={12} /> Export CSV
          </button>
          <button type="button" className="btn btn-sm" onClick={() => downloadFallback("json")}>
            <Download size={12} /> Export JSON
          </button>
        </div>
      </div>

      <div className="hairline-panel" style={{ overflowX: "auto" }}>
        <table style={{ width: "100%", borderCollapse: "collapse", fontSize: 12 }}>
          <thead>
            <tr style={{ borderBottom: "1px solid var(--hairline)", color: "var(--text-muted)", textAlign: "left" }}>
              <th style={{ padding: "7px 8px" }}>Date</th>
              <th style={{ padding: "7px 8px" }}>Event</th>
              <th style={{ padding: "7px 8px" }}>Symbol</th>
              <th style={{ padding: "7px 8px", textAlign: "right" }}>Shares Δ</th>
              <th style={{ padding: "7px 8px", textAlign: "right" }}>Price</th>
              <th style={{ padding: "7px 8px", textAlign: "right" }}>Cash Δ</th>
              <th style={{ padding: "7px 8px", textAlign: "right" }}>Fee+Slip</th>
              <th style={{ padding: "7px 8px" }}>Note</th>
            </tr>
          </thead>
          <tbody>
            {slice.map((row, i) => (
              <tr key={`${row.date}-${row.event_type}-${row.symbol}-${i}`} style={{ borderBottom: "1px solid var(--hairline)" }}>
                <td className="mono-num" style={{ padding: "6px 8px", whiteSpace: "nowrap" }}>
                  {row.date}
                </td>
                <td className="mono-num" style={{ padding: "6px 8px" }}>
                  <span className="tag-pill">{row.event_type}</span>
                </td>
                <td className="mono-num" style={{ padding: "6px 8px", fontWeight: 600 }}>
                  {row.symbol}
                </td>
                <td className="mono-num" style={{ padding: "6px 8px", textAlign: "right" }}>
                  {row.shares_delta !== 0 ? row.shares_delta.toFixed(4) : "—"}
                </td>
                <td className="mono-num" style={{ padding: "6px 8px", textAlign: "right" }}>
                  {row.price > 0 ? fmtCurrency(row.price, false, currency) : "—"}
                </td>
                <td
                  className="mono-num"
                  style={{
                    padding: "6px 8px",
                    textAlign: "right",
                    color: row.net_cash_impact >= 0 ? "var(--positive)" : "var(--negative)",
                  }}
                >
                  {fmtCurrency(row.net_cash_impact, false, currency)}
                </td>
                <td className="mono-num" style={{ padding: "6px 8px", textAlign: "right", color: "var(--text-muted)" }}>
                  {fmtCurrency(row.fee_slippage + row.tax, false, currency)}
                </td>
                <td style={{ padding: "6px 8px", color: "var(--text-muted)", maxWidth: 260 }}>{row.notes}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      {totalPages > 1 && (
        <div style={{ display: "flex", justifyContent: "flex-end", alignItems: "center", gap: 8, marginTop: 8 }}>
          <button
            type="button"
            className="btn btn-sm"
            disabled={page === 0}
            onClick={() => setPage((p) => Math.max(0, p - 1))}
          >
            Prev
          </button>
          <span className="mono-num" style={{ fontSize: 12, color: "var(--text-muted)" }}>
            Page {page + 1} / {totalPages}
          </span>
          <button
            type="button"
            className="btn btn-sm"
            disabled={page >= totalPages - 1}
            onClick={() => setPage((p) => Math.min(totalPages - 1, p + 1))}
          >
            Next
          </button>
        </div>
      )}
    </div>
  );
};
