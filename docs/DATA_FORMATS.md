# FOLIO Data Formats (v1)

This document describes the v1 data contracts for user-supplied CSV imports, versioned ledger CSV exports, and the backtest JSON API payload.

## 1. OHLCV CSV Import Contract

Uploaded via `POST /api/v1/data/import-csv` as multipart form fields `symbol` and `file`.

- **Encoding:** UTF-8 with or without BOM (decoded as `utf-8-sig`; a leading `\ufeff` is stripped).
- **Required columns (case-insensitive, outer whitespace trimmed):**
  - `Date` — parseable date/timestamp.
  - `Close` — numeric closing price.
- **Optional columns (case-insensitive):**
  - `Open`, `High`, `Low`
  - `Adj Close` (also accepts `adj_close`, `adjusted close`)
  - `Volume`
  - `Dividends` (also accepts `dividend`)
  - `Stock Splits` (also accepts `splits`, `split`)
- **Parsing and normalization:**
  - Rows with invalid `Date` or non-numeric/missing `Close` are dropped; if no usable rows remain, the import fails.
  - Dates are normalized to a tz-naive `DatetimeIndex` named `Date`, sorted ascending; duplicate dates keep the last occurrence.
  - Missing `Open`, `High`, `Low` values (or columns) are filled from `Close`.
  - Missing `Volume`, `Dividends`, and `Stock Splits` values (or columns) are filled with `0.0`.
  - If `Adj Close` is entirely absent/empty, it is reconstructed backward from `Close`, `Dividends`, and `Stock Splits` as a total-return adjusted series. Otherwise missing `Adj Close` values are filled from `Close`.
  - The normalized frame is float-typed with columns `Open, High, Low, Close, Adj Close, Volume, Dividends, Stock Splits`.
  - A successful CSV import locks the symbol with `source="csv"` so automatic refresh skips it until the CSV override is reset.

## 2. Versioned Ledger CSV Export

Endpoint: `GET /api/v1/runs/{run_id}/export?format=csv`

- **Content-Type:** `text/csv`
- **Content-Disposition:** `attachment; filename="folio_ledger_{run_id}_v1.csv"`
- **Schema header:** `X-Schema-Version: v1`
- **Source:** ledger entries of the first strategy in the saved run snapshot.
- **Exact column order (10 columns):**

```text
date,event_type,symbol,shares_delta,price,gross_amount,tax,fee_slippage,net_cash_impact,notes
```

- `event_type` values: `INIT`, `DCA`, `WITHDRAWAL`, `DIVIDEND`, `REBALANCE`, `SIGNAL_SWITCH`, `CASH_INTEREST`.
- Missing fields on an entry serialize as empty strings.
- `?format=json` returns the full saved snapshot as an attachment JSON file instead of CSV.

## 3. Backtest API JSON Payload

### `BacktestRunResponse`

Returned by `POST /api/v1/backtest/run` (also stored as `result` in run snapshots, minus runtime-only extras).

| Field | Type | Notes |
|---|---|---|
| `run_id` | `string \| null` | Populated when `save_snapshot=true` |
| `alignment_notice` | `AlignmentNotice` | Market alignment metadata |
| `dates` | `list[string]` | Aligned trading dates (ISO date strings) |
| `strategies` | `list[SingleStrategyResult]` | One entry per strategy |
| `benchmarks` | `list[SingleStrategyResult]` | One entry per benchmark |

### `RunDetailRecord`

Returned by `GET /api/v1/runs/{run_id}`; `GET /api/v1/runs` returns `list[RunSummaryRecord]` (without `request`/`result`).

| Field | Type |
|---|---|
| `id` | `string` |
| `run_type` | `string` (`"single"` or `"comparison"`) |
| `strategy_id` | `string \| null` |
| `title` | `string` |
| `request` | `object` (serialized `BacktestRunRequest`) |
| `summary` | `object` (contains `alignment_notice`, `primary_metrics`, `strategy_names`) |
| `result` | `object` (serialized `BacktestRunResponse`) |
| `created_at` | `string` (UTC ISO timestamp) |

### `SingleStrategyResult`

| Field | Type |
|---|---|
| `name` | `string` |
| `metrics` | `MetricsSummary` |
| `simulation` | `SimulationResult` |
| `rolling_returns` | `map[string, RollingWindowStats \| "insufficient_history"]` |
| `calendar_matrix` | `list[CalendarYearRow]` |
| `crisis_breakdown` | `list[CrisisStats]` |

### `SimulationResult`

| Field | Type |
|---|---|
| `dates` | `list[string]` |
| `nav_nominal` | `list[float]` |
| `nav_real` | `list[float]` |
| `twr_daily_returns` | `list[float]` |
| `twr_index` | `list[float]` |
| `external_cashflows` | `list[float]` |
| `weights_history` | `map[string, list[float]]` |
| `ledger` | `list[LedgerEntry]` |
| `active_node_intervals` | `list[ActiveNodeInterval]` |
| `event_markers` | `list[ChartEventMarker]` |
| `total_contributed` | `float` |
| `total_withdrawn` | `float` |
| `gross_dividends` | `float` |
| `dividend_tax_paid` | `float` |
| `net_dividends` | `float` |
| `total_fees_slippage` | `float` |
| `annualized_turnover` | `float` |
| `depleted_date` | `string \| null` |
| `shortfall_total` | `float` |
| `active_until` | `string \| null` |
| `diagnostics` | `ExecutionDiagnostics` |
| `monthly_returns` | `list[MonthlyReturnEntry]` |

`LedgerEntry` fields: `date`, `event_type`, `symbol`, `shares_delta`, `price`, `gross_amount`, `tax`, `fee_slippage`, `net_cash_impact`, `notes` (matches the 10 CSV export columns).

### `ExecutionDiagnostics`

| Field | Type | Default |
|---|---|---|
| `blocked_entries` | `int` | `0` |
| `min_required_capital` | `float \| null` | `null` |
| `blocked_symbols` | `list[string]` | `[]` |

### `MonthlyReturnEntry`

| Field | Type | Notes |
|---|---|---|
| `year` | `int` | Calendar year |
| `month` | `int` | Calendar month (`1`–`12`) |
| `return_pct` | `float` | Monthly return in percent |

### `MetricsSummary`

All numeric fields are JSON numbers; nullable ratios/dates use `null` when unavailable. Fields: `ending_value_nominal`, `ending_value_real`, `total_contributed`, `total_withdrawn`, `net_profit_nominal`, `gross_dividends`, `dividend_tax_paid`, `net_dividends`, `total_fees_slippage`, `annualized_turnover`, `twr_total_nominal`, `twr_cagr_nominal`, `twr_total_real`, `twr_cagr_real`, `xirr_nominal`, `xirr_real`, `annualized_volatility`, `max_drawdown`, `mdd_peak_date`, `mdd_trough_date`, `mdd_recovery_date`, `max_underwater_days`, `sharpe_ratio`, `sortino_ratio`, `calmar_ratio`, `ulcer_index`, `best_year` (`[int, float] \| null`), `worst_year` (`[int, float] \| null`), `positive_months_pct`, `daily_pnl_variance`, `daily_pnl_std`, `daily_return_variance`, `cvar_95`, `return_skewness`, `active_until`, `depleted_date`.
