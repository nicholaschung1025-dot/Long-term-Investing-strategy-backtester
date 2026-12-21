import React, { useState } from "react";
import { ChevronDown, ChevronRight, Plus, Trash2 } from "lucide-react";
import type { BacktestConfig } from "../api/types";
import { fmtCurrency } from "../utils/format";

interface ConfigPanelProps {
  config: BacktestConfig;
  onChange: (next: BacktestConfig) => void;
}

const Section: React.FC<{
  title: string;
  badge?: string;
  defaultOpen?: boolean;
  children: React.ReactNode;
}> = ({ title, badge, defaultOpen = false, children }) => {
  const [open, setOpen] = useState(defaultOpen);
  return (
    <div style={{ borderBottom: "1px solid var(--hairline)" }}>
      <button
        type="button"
        onClick={() => setOpen((o) => !o)}
        style={{
          width: "100%",
          border: "none",
          background: "transparent",
          padding: "10px 14px",
          display: "flex",
          alignItems: "center",
          justifyContent: "space-between",
          cursor: "pointer",
          textAlign: "left",
        }}
      >
        <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
          {open ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
          <span className="section-kicker" style={{ color: "var(--text-primary)" }}>
            {title}
          </span>
        </div>
        {badge && (
          <span className="tag-pill mono-num" style={{ fontSize: 10.5 }}>
            {badge}
          </span>
        )}
      </button>
      {open && <div style={{ padding: "0 14px 12px 14px" }}>{children}</div>}
    </div>
  );
};

const FieldRow: React.FC<{ label: string; children: React.ReactNode }> = ({ label, children }) => (
  <label
    style={{
      display: "grid",
      gridTemplateColumns: "1fr 136px",
      alignItems: "center",
      gap: 8,
      fontSize: 12.5,
      color: "var(--text-muted)",
      marginBottom: 7,
    }}
  >
    <span>{label}</span>
    {children}
  </label>
);

export const ConfigPanel: React.FC<ConfigPanelProps> = ({ config, onChange }) => {
  const { dca, withdrawal, dividend, friction, rebalance } = config;
  const displayCurrency = config.fx_enabled ? (config.base_currency ?? "USD") : "USD";

  return (
    <div>
      {/* 1. Capital & Macro */}
      <Section title="Capital & Macro" badge={fmtCurrency(config.initial_capital, false, displayCurrency)} defaultOpen>
        <FieldRow label={`Initial Capital (${config.fx_enabled ? (config.base_currency ?? "USD") : "USD"})`}>
          <input
            type="number"
            min={0}
            step={1000}
            className="input mono-num"
            value={config.initial_capital}
            onChange={(e) => onChange({ ...config, initial_capital: Math.max(0, Number(e.target.value) || 0) })}
          />
        </FieldRow>
        <FieldRow label="Multi-Currency FX">
          <input
            type="checkbox"
            checked={Boolean(config.fx_enabled)}
            onChange={(e) => onChange({ ...config, fx_enabled: e.target.checked })}
          />
        </FieldRow>
        {Boolean(config.fx_enabled) && (
          <FieldRow label="Base Currency">
            <select
              className="select"
              value={config.base_currency ?? "USD"}
              onChange={(e) => onChange({ ...config, base_currency: e.target.value as BacktestConfig["base_currency"] })}
            >
              <option value="USD">USD</option>
              <option value="HKD">HKD</option>
              <option value="TWD">TWD</option>
              <option value="JPY">JPY</option>
              <option value="EUR">EUR</option>
              <option value="GBP">GBP</option>
              <option value="CNY">CNY</option>
            </select>
          </FieldRow>
        )}
        <FieldRow label="Execution Timing">
          <select
            className="select"
            value={config.execution_timing}
            onChange={(e) =>
              onChange({ ...config, execution_timing: e.target.value as BacktestConfig["execution_timing"] })
            }
          >
            <option value="next_open">Next Open</option>
            <option value="same_close">Same Close</option>
          </select>
        </FieldRow>
        <FieldRow label="Share Granularity">
          <select
            className="select"
            value={config.share_granularity}
            onChange={(e) =>
              onChange({ ...config, share_granularity: e.target.value as BacktestConfig["share_granularity"] })
            }
          >
            <option value="fractional">Fractional</option>
            <option value="integer">Whole Shares</option>
          </select>
        </FieldRow>
        <FieldRow label="Cash Yield">
          <select
            className="select"
            value={config.cash_yield_mode}
            onChange={(e) =>
              onChange({ ...config, cash_yield_mode: e.target.value as BacktestConfig["cash_yield_mode"] })
            }
          >
            <option value="tbill">T-Bill (DTB3)</option>
            <option value="zero">0%</option>
          </select>
        </FieldRow>
        <FieldRow label="Inflation Deflator">
          <select
            className="select"
            value={config.inflation_mode}
            onChange={(e) =>
              onChange({ ...config, inflation_mode: e.target.value as BacktestConfig["inflation_mode"] })
            }
          >
            <option value="historical_cpi">Historical CPI</option>
            <option value="fixed_rate">Fixed Rate</option>
            <option value="none">None</option>
          </select>
        </FieldRow>
        {config.inflation_mode === "fixed_rate" && (
          <FieldRow label="Fixed Inflation (% / yr)">
            <input
              type="number"
              step="0.1"
              className="input mono-num"
              value={Number((config.fixed_inflation_rate * 100).toFixed(2))}
              onChange={(e) => onChange({ ...config, fixed_inflation_rate: (Number(e.target.value) || 0) / 100 })}
            />
          </FieldRow>
        )}
      </Section>

      {/* 2. DCA & Drawdown Boost */}
      <Section
        title="DCA & Drawdown Boost"
        badge={dca.frequency === "none" ? "Off" : `${dca.frequency} ${fmtCurrency(dca.base_amount, false, displayCurrency)}`}
      >
        <FieldRow label="DCA Frequency">
          <select
            className="select"
            value={dca.frequency}
            onChange={(e) =>
              onChange({ ...config, dca: { ...dca, frequency: e.target.value as BacktestConfig["dca"]["frequency"] } })
            }
          >
            <option value="none">Off</option>
            <option value="weekly">Weekly</option>
            <option value="biweekly">Biweekly</option>
            <option value="monthly">Monthly</option>
            <option value="quarterly">Quarterly</option>
            <option value="annual">Annual</option>
          </select>
        </FieldRow>
        {dca.frequency !== "none" && (
          <>
            <FieldRow label="Contribution (USD)">
              <input
                type="number"
                min={0}
                step={100}
                className="input mono-num"
                value={dca.base_amount}
                onChange={(e) => onChange({ ...config, dca: { ...dca, base_amount: Math.max(0, Number(e.target.value) || 0) } })}
              />
            </FieldRow>
            <FieldRow label="Annual Step-Up">
              <select
                className="select"
                value={dca.step_up_mode}
                onChange={(e) =>
                  onChange({
                    ...config,
                    dca: { ...dca, step_up_mode: e.target.value as BacktestConfig["dca"]["step_up_mode"] },
                  })
                }
              >
                <option value="none">None</option>
                <option value="fixed_pct">Fixed %</option>
                <option value="cpi">CPI Indexed</option>
              </select>
            </FieldRow>
            {dca.step_up_mode === "fixed_pct" && (
              <FieldRow label="Step-Up Rate (% / yr)">
                <input
                  type="number"
                  step="0.5"
                  className="input mono-num"
                  value={Number((dca.step_up_rate * 100).toFixed(2))}
                  onChange={(e) =>
                    onChange({ ...config, dca: { ...dca, step_up_rate: (Number(e.target.value) || 0) / 100 } })
                  }
                />
              </FieldRow>
            )}
            <FieldRow label="Drawdown Boost Target">
              <select
                className="select"
                value={dca.drawdown_boost_target}
                onChange={(e) =>
                  onChange({
                    ...config,
                    dca: {
                      ...dca,
                      drawdown_boost_target: e.target.value as BacktestConfig["dca"]["drawdown_boost_target"],
                    },
                  })
                }
              >
                <option value="portfolio">Portfolio DD</option>
                <option value="symbol">Benchmark Symbol DD</option>
              </select>
            </FieldRow>
            {dca.drawdown_boost_target === "symbol" && (
              <FieldRow label="Reference Ticker">
                <input
                  type="text"
                  className="input mono-num"
                  style={{ textTransform: "uppercase" }}
                  value={dca.drawdown_boost_symbol}
                  onChange={(e) =>
                    onChange({ ...config, dca: { ...dca, drawdown_boost_symbol: e.target.value.toUpperCase() } })
                  }
                />
              </FieldRow>
            )}

            <div style={{ marginTop: 8, marginBottom: 6 }}>
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 4 }}>
                <span style={{ fontSize: 12, color: "var(--text-muted)" }}>Drawdown Boost Tiers</span>
                <button
                  type="button"
                  className="btn btn-sm"
                  onClick={() =>
                    onChange({
                      ...config,
                      dca: {
                        ...dca,
                        drawdown_boost_tiers: [...dca.drawdown_boost_tiers, { threshold: -0.15, boost_pct: 0.5 }],
                      },
                    })
                  }
                >
                  <Plus size={11} /> Tier
                </button>
              </div>
              {dca.drawdown_boost_tiers.map((tier, idx) => (
                <div key={idx} style={{ display: "flex", alignItems: "center", gap: 6, marginBottom: 4 }}>
                  <span style={{ fontSize: 11, color: "var(--text-muted)" }}>DD ≤</span>
                  <input
                    type="number"
                    step="1"
                    className="input mono-num"
                    style={{ width: 64, height: 26 }}
                    value={Math.round(tier.threshold * 100)}
                    onChange={(e) => {
                      const next = [...dca.drawdown_boost_tiers];
                      next[idx] = { ...tier, threshold: (Number(e.target.value) || -10) / 100 };
                      onChange({ ...config, dca: { ...dca, drawdown_boost_tiers: next } });
                    }}
                  />
                  <span style={{ fontSize: 11, color: "var(--text-muted)" }}>% → +</span>
                  <input
                    type="number"
                    step="10"
                    className="input mono-num"
                    style={{ width: 64, height: 26 }}
                    value={Math.round(tier.boost_pct * 100)}
                    onChange={(e) => {
                      const next = [...dca.drawdown_boost_tiers];
                      next[idx] = { ...tier, boost_pct: (Number(e.target.value) || 0) / 100 };
                      onChange({ ...config, dca: { ...dca, drawdown_boost_tiers: next } });
                    }}
                  />
                  <span style={{ fontSize: 11, color: "var(--text-muted)" }}>%</span>
                  <button
                    type="button"
                    className="btn btn-ghost btn-sm"
                    onClick={() =>
                      onChange({
                        ...config,
                        dca: {
                          ...dca,
                          drawdown_boost_tiers: dca.drawdown_boost_tiers.filter((_, i) => i !== idx),
                        },
                      })
                    }
                  >
                    <Trash2 size={11} />
                  </button>
                </div>
              ))}
            </div>
          </>
        )}
      </Section>

      {/* 3. FIRE Withdrawals */}
      <Section
        title="FIRE Withdrawals"
        badge={withdrawal.frequency === "none" ? "Off" : `${withdrawal.frequency}`}
      >
        <FieldRow label="Withdrawal Frequency">
          <select
            className="select"
            value={withdrawal.frequency}
            onChange={(e) =>
              onChange({
                ...config,
                withdrawal: {
                  ...withdrawal,
                  frequency: e.target.value as BacktestConfig["withdrawal"]["frequency"],
                },
              })
            }
          >
            <option value="none">Off</option>
            <option value="monthly">Monthly</option>
            <option value="quarterly">Quarterly</option>
            <option value="annual">Annual</option>
          </select>
        </FieldRow>
        {withdrawal.frequency !== "none" && (
          <>
            <FieldRow label="Withdrawal Mode">
              <select
                className="select"
                value={withdrawal.mode}
                onChange={(e) =>
                  onChange({
                    ...config,
                    withdrawal: {
                      ...withdrawal,
                      mode: e.target.value as BacktestConfig["withdrawal"]["mode"],
                    },
                  })
                }
              >
                <option value="fixed_amount">Fixed Annual ($)</option>
                <option value="percent_of_portfolio">% of Portfolio</option>
              </select>
            </FieldRow>
            {withdrawal.mode === "fixed_amount" ? (
              <FieldRow label="Annual Spend (USD)">
                <input
                  type="number"
                  min={0}
                  step={1000}
                  className="input mono-num"
                  value={withdrawal.annual_amount}
                  onChange={(e) =>
                    onChange({
                      ...config,
                      withdrawal: { ...withdrawal, annual_amount: Math.max(0, Number(e.target.value) || 0) },
                    })
                  }
                />
              </FieldRow>
            ) : (
              <FieldRow label="Annual Rate (%)">
                <input
                  type="number"
                  step="0.25"
                  min={0}
                  className="input mono-num"
                  value={Number((withdrawal.annual_rate * 100).toFixed(2))}
                  onChange={(e) =>
                    onChange({
                      ...config,
                      withdrawal: { ...withdrawal, annual_rate: Math.max(0, Number(e.target.value) || 0) / 100 },
                    })
                  }
                />
              </FieldRow>
            )}
            <FieldRow label="CPI Adjusted Spend">
              <input
                type="checkbox"
                checked={withdrawal.cpi_adjusted}
                onChange={(e) =>
                  onChange({ ...config, withdrawal: { ...withdrawal, cpi_adjusted: e.target.checked } })
                }
              />
            </FieldRow>
          </>
        )}
      </Section>

      {/* 4. Rebalance, Dividends & Friction */}
      <Section
        title="Rebalance, Dividends & Friction"
        badge={`${rebalance.calendar} · ${friction.slippage_bps}bps`}
      >
        <FieldRow label="Calendar Rebalance">
          <select
            className="select"
            value={rebalance.calendar}
            onChange={(e) =>
              onChange({
                ...config,
                rebalance: { ...rebalance, calendar: e.target.value as BacktestConfig["rebalance"]["calendar"] },
              })
            }
          >
            <option value="none">None (Buy & Hold)</option>
            <option value="monthly">Monthly</option>
            <option value="quarterly">Quarterly</option>
            <option value="semi_annual">Semi-Annual</option>
            <option value="annual">Annual</option>
          </select>
        </FieldRow>
        <FieldRow label="Drift Band (% or blank)">
          <input
            type="number"
            step="1"
            min={1}
            max={50}
            className="input mono-num"
            placeholder="Off"
            value={rebalance.drift_threshold !== null ? Number((rebalance.drift_threshold * 100).toFixed(1)) : ""}
            onChange={(e) =>
              onChange({
                ...config,
                rebalance: {
                  ...rebalance,
                  drift_threshold: e.target.value === "" ? null : Math.max(0.01, Number(e.target.value) / 100),
                },
              })
            }
          />
        </FieldRow>
        <FieldRow label="Signal Eval Cadence">
          <select
            className="select"
            value={rebalance.signal_eval_frequency}
            onChange={(e) =>
              onChange({
                ...config,
                rebalance: {
                  ...rebalance,
                  signal_eval_frequency: e.target.value as BacktestConfig["rebalance"]["signal_eval_frequency"],
                },
              })
            }
          >
            <option value="daily">Daily</option>
            <option value="weekly">Weekly</option>
            <option value="monthly">Monthly</option>
          </select>
        </FieldRow>
        <FieldRow label="Dividend Mode">
          <select
            className="select"
            value={dividend.mode}
            onChange={(e) =>
              onChange({
                ...config,
                dividend: { ...dividend, mode: e.target.value as BacktestConfig["dividend"]["mode"] },
              })
            }
          >
            <option value="drip">Auto DRIP</option>
            <option value="cash_pool">Cash Pool</option>
          </select>
        </FieldRow>
        <FieldRow label="Dividend Tax (%)">
          <input
            type="number"
            step="1"
            min={0}
            max={50}
            className="input mono-num"
            value={Number((dividend.tax_rate * 100).toFixed(1))}
            onChange={(e) =>
              onChange({ ...config, dividend: { ...dividend, tax_rate: Math.max(0, Number(e.target.value) || 0) / 100 } })
            }
          />
        </FieldRow>
        {Boolean(config.fx_enabled) && (
          <FieldRow label="FX Spread (bps)">
            <input
              type="number"
              step="1"
              min={0}
              className="input mono-num"
              value={friction.fx_spread_bps ?? 0}
              onChange={(e) =>
                onChange({ ...config, friction: { ...friction, fx_spread_bps: Math.max(0, Number(e.target.value) || 0) } })
              }
            />
          </FieldRow>
        )}
        <FieldRow label="Slippage (bps)">
          <input
            type="number"
            step="1"
            min={0}
            className="input mono-num"
            value={friction.slippage_bps}
            onChange={(e) =>
              onChange({ ...config, friction: { ...friction, slippage_bps: Math.max(0, Number(e.target.value) || 0) } })
            }
          />
        </FieldRow>
        <FieldRow label="Commission (bps)">
          <input
            type="number"
            step="1"
            min={0}
            className="input mono-num"
            value={friction.commission_bps}
            onChange={(e) =>
              onChange({ ...config, friction: { ...friction, commission_bps: Math.max(0, Number(e.target.value) || 0) } })
            }
          />
        </FieldRow>
      </Section>
    </div>
  );
};
