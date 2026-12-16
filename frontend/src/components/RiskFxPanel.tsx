import React from "react";
import type { FxExposureReport, RiskVaRReport, VarMethodEstimate } from "../api/types";
import { fmtPct } from "../utils/format";

interface RiskFxPanelProps {
  riskVar?: RiskVaRReport | null;
  fxExposure?: FxExposureReport | null;
}

const VAR_ROWS: [keyof Pick<RiskVaRReport, "historical" | "parametric_cov" | "monte_carlo">, string][] = [
  ["historical", "Historical Simulation"],
  ["parametric_cov", "Variance-Covariance (Parametric)"],
  ["monte_carlo", "Monte Carlo Simulation"],
];

const VAR_COLUMNS: [keyof VarMethodEstimate, string][] = [
  ["var_95", "VaR 95%"],
  ["cvar_95", "CVaR 95%"],
  ["var_99", "VaR 99%"],
  ["cvar_99", "CVaR 99%"],
];

const SummaryTag: React.FC<{ label: string; value: string }> = ({ label, value }) => (
  <span
    className="tag-pill mono-num"
    style={{ display: "inline-flex", alignItems: "baseline", gap: 6, padding: "5px 10px", fontSize: 12 }}
  >
    <span style={{ color: "var(--text-muted)", fontSize: 10.5, textTransform: "uppercase", letterSpacing: "0.04em" }}>
      {label}
    </span>
    <b>{value}</b>
  </span>
);

export const RiskFxPanel: React.FC<RiskFxPanelProps> = ({ riskVar, fxExposure }) => {
  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 16, padding: 14 }}>
      {/* Section A — Value at Risk */}
      <div className="hairline-panel" style={{ padding: 14 }}>
        <div className="section-kicker" style={{ marginBottom: 10 }}>
          Value at Risk (VaR &amp; CVaR — 1-Day)
        </div>
        {!riskVar ? (
          <div style={{ padding: "10px 0", color: "var(--text-muted)", fontSize: 13 }}>
            No VaR snapshot available for this run (legacy result or risk engine disabled). Re-run the backtest to
            generate a fresh VaR &amp; CVaR report.
          </div>
        ) : (
          <>
            <div className="mono-num" style={{ display: "flex", gap: 10, flexWrap: "wrap", marginBottom: 12 }}>
              <SummaryTag label="1D Cov Vol" value={fmtPct(riskVar.cov_vol_daily)} />
              <SummaryTag label="Annual Cov Vol" value={fmtPct(riskVar.cov_vol_annual)} />
              <SummaryTag label="Sample Days" value={String(riskVar.sample_size)} />
            </div>
            <div style={{ overflowX: "auto" }}>
              <table style={{ width: "100%", borderCollapse: "collapse", fontSize: 12.5 }}>
                <thead>
                  <tr style={{ borderBottom: "1px solid var(--hairline)", color: "var(--text-muted)", textAlign: "left" }}>
                    <th style={{ padding: "6px 8px" }}>Method</th>
                    {VAR_COLUMNS.map(([key, label]) => (
                      <th key={key} style={{ padding: "6px 8px", textAlign: "right" }}>
                        {label}
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {VAR_ROWS.map(([key, label]) => (
                    <tr key={key} style={{ borderBottom: "1px solid var(--hairline)" }}>
                      <td style={{ padding: "7px 8px", fontWeight: 500 }}>{label}</td>
                      {VAR_COLUMNS.map(([col]) => (
                        <td
                          key={col}
                          className="mono-num"
                          style={{
                            padding: "7px 8px",
                            textAlign: "right",
                            color: riskVar[key][col] < 0 ? "var(--negative)" : undefined,
                          }}
                        >
                          {fmtPct(riskVar[key][col], 2)}
                        </td>
                      ))}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </>
        )}
      </div>

      {/* Section B — FX Exposure */}
      <div className="hairline-panel" style={{ padding: 14 }}>
        <div className="section-kicker" style={{ marginBottom: 10 }}>
          FX Exposure &amp; Return Attribution
        </div>
        {!fxExposure ? (
          <div style={{ padding: "10px 0", color: "var(--text-muted)", fontSize: 13 }}>
            Multi-Currency FX accounting is optional. Enable it under <b>Capital &amp; Macro</b> to see per-currency
            exposure and FX return attribution in your base currency.
          </div>
        ) : (
          <>
            <div className="mono-num" style={{ display: "flex", gap: 10, flexWrap: "wrap", alignItems: "center", marginBottom: 12 }}>
              <span className="tag-pill accent mono-num" style={{ padding: "5px 10px", fontSize: 12 }}>
                Base Currency: <b>{fxExposure.base_currency}</b>
              </span>
              <SummaryTag label="Total Return (Base)" value={fmtPct(fxExposure.total_return_base, 2, true)} />
              <SummaryTag label="Local Return" value={fmtPct(fxExposure.estimated_local_return, 2, true)} />
              <SummaryTag label="FX Contribution" value={fmtPct(fxExposure.estimated_fx_contribution, 2, true)} />
            </div>
            <div style={{ overflowX: "auto" }}>
              <table style={{ width: "100%", borderCollapse: "collapse", fontSize: 12.5 }}>
                <thead>
                  <tr style={{ borderBottom: "1px solid var(--hairline)", color: "var(--text-muted)", textAlign: "left" }}>
                    <th style={{ padding: "6px 8px" }}>Currency</th>
                    <th style={{ padding: "6px 8px", textAlign: "right" }}>Ending Wt</th>
                    <th style={{ padding: "6px 8px", textAlign: "right" }}>Avg Wt</th>
                    <th style={{ padding: "6px 8px", textAlign: "right" }}>FX Return</th>
                  </tr>
                </thead>
                <tbody>
                  {fxExposure.exposures.map((e) => (
                    <tr key={e.currency} style={{ borderBottom: "1px solid var(--hairline)" }}>
                      <td style={{ padding: "7px 8px", fontWeight: 500 }}>
                        <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                          <span>{e.currency}</span>
                          <span
                            aria-hidden="true"
                            style={{
                              width: 72,
                              height: 4,
                              borderRadius: 2,
                              background: "var(--bg-surface)",
                              border: "1px solid var(--hairline)",
                              overflow: "hidden",
                              flexShrink: 0,
                            }}
                          >
                            <span
                              style={{
                                display: "block",
                                width: `${Math.max(0, Math.min(100, e.ending_weight * 100))}%`,
                                height: "100%",
                                background: "var(--series-primary)",
                              }}
                            />
                          </span>
                        </div>
                      </td>
                      <td className="mono-num" style={{ padding: "7px 8px", textAlign: "right" }}>
                        {fmtPct(e.ending_weight)}
                      </td>
                      <td className="mono-num" style={{ padding: "7px 8px", textAlign: "right" }}>
                        {fmtPct(e.average_weight)}
                      </td>
                      <td
                        className="mono-num"
                        style={{
                          padding: "7px 8px",
                          textAlign: "right",
                          color: e.fx_return_total >= 0 ? "var(--positive)" : "var(--negative)",
                        }}
                      >
                        {fmtPct(e.fx_return_total, 2, true)}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </>
        )}
      </div>
    </div>
  );
};
