export type ThemeMode = "light" | "dark";
export type MainTab = "workbench" | "compare" | "stress" | "library";

export type CurrencyCode = "USD" | "HKD" | "TWD" | "JPY" | "EUR" | "GBP" | "CNY";

/* ─────────────────────────── Strategy AST ─────────────────────────── */

export type IndicatorKind =
  | "price"
  | "sma"
  | "ema"
  | "cum_return"
  | "rsi"
  | "drawdown"
  | "volatility"
  | "bb_upper"
  | "bb_mid"
  | "bb_lower"
  | "atr"
  | "adx"
  | "plus_di"
  | "minus_di"
  | "stoch_k"
  | "stoch_d"
  | "willr"
  | "cci"
  | "vwap"
  | "obv"
  | "macd"
  | "macd_signal"
  | "macd_hist";

export type Timeframe = "daily" | "weekly";

export type MacroSeriesId =
  | "CPI_YOY"
  | "DTB3"
  | "DGS10"
  | "T10Y2Y"
  | "FEDFUNDS"
  | "UNRATE";

export type CompareOperator = ">" | ">=" | "<" | "<=";
export type Combinator = "AND" | "OR";

export type Operand =
  | {
      kind: "constant";
      value: number;
    }
  | {
      kind: "indicator";
      symbol: string;
      indicator: IndicatorKind;
      window?: number | null;
      timeframe?: Timeframe;
    }
  | {
      kind: "macro";
      series: MacroSeriesId;
      window?: number | null;
    };

export interface Condition {
  left: Operand;
  operator: CompareOperator;
  right: Operand;
}

export interface AssetNode {
  id?: string | null;
  type: "asset";
  symbol: string;
}

export interface WeightNode {
  id?: string | null;
  type: "weight";
  method: "equal" | "specified" | "inverse_vol";
  lookback_days?: number;
  weights?: number[] | null;
  children: StrategyNode[];
}

export interface IfElseNode {
  id?: string | null;
  type: "if_else";
  combinator: Combinator;
  conditions: Condition[];
  then_branch: StrategyNode;
  else_branch: StrategyNode;
}

export interface FilterRankNode {
  id?: string | null;
  type: "filter_rank";
  metric: "cum_return" | "volatility" | "rsi" | "drawdown";
  window: number;
  select: "top" | "bottom";
  count: number;
  weight_method: "equal" | "inverse_vol";
  vol_lookback_days?: number;
  candidates: AssetNode[];
}

export type StrategyNode = AssetNode | WeightNode | IfElseNode | FilterRankNode;

/* ─────────────────────────── Backtest Config ─────────────────────────── */

export interface DrawdownBoostTier {
  threshold: number;
  boost_pct: number;
}

export interface DCAConfig {
  frequency: "none" | "weekly" | "biweekly" | "monthly" | "quarterly" | "annual";
  base_amount: number;
  step_up_mode: "none" | "fixed_pct" | "cpi";
  step_up_rate: number;
  drawdown_boost_target: "portfolio" | "symbol";
  drawdown_boost_symbol: string;
  drawdown_boost_tiers: DrawdownBoostTier[];
  dca_on_start_date: boolean;
  start_date?: string | null;
  end_date?: string | null;
}

export interface WithdrawalConfig {
  frequency: "none" | "monthly" | "quarterly" | "annual";
  mode: "fixed_amount" | "percent_of_portfolio";
  annual_amount: number;
  annual_rate: number;
  cpi_adjusted: boolean;
  start_date?: string | null;
  end_date?: string | null;
}

export interface DividendConfig {
  tax_rate: number;
  mode: "drip" | "cash_pool";
  drip_commission_free: boolean;
}

export interface FrictionConfig {
  commission_flat: number;
  commission_bps: number;
  slippage_bps: number;
  fx_spread_bps?: number;
}

export interface RebalanceConfig {
  calendar: "none" | "monthly" | "quarterly" | "semi_annual" | "annual";
  drift_threshold: number | null;
  signal_eval_frequency: "daily" | "weekly" | "monthly";
  min_trade_threshold: number;
}

export interface BacktestConfig {
  start_date?: string | null;
  end_date?: string | null;
  initial_capital: number;
  execution_timing: "next_open" | "same_close";
  share_granularity: "fractional" | "integer";
  cash_yield_mode: "zero" | "tbill";
  inflation_mode: "historical_cpi" | "fixed_rate" | "none";
  fixed_inflation_rate: number;
  base_currency?: CurrencyCode;
  symbol_currencies?: Record<string, string>;
  fx_enabled?: boolean;
  dca: DCAConfig;
  withdrawal: WithdrawalConfig;
  dividend: DividendConfig;
  friction: FrictionConfig;
  rebalance: RebalanceConfig;
}

/* ─────────────────────────── Data & Strategies API ─────────────────────────── */

export interface HealthResponse {
  status: string;
  offline_only: boolean;
  cache_count: number;
  presets_count: number;
}

export interface CacheMeta {
  symbol: string;
  source: "yfinance" | "fred" | "fred_bundled" | "csv";
  first_date: string;
  last_date: string;
  row_count: number;
  last_fetched_at: string;
}

export interface RefreshResponse {
  refreshed: string[];
  skipped_csv: string[];
  errors: Record<string, string>;
}

export interface StrategyPreset {
  id: string;
  name: string;
  description: string;
  tags: string[];
  tree: StrategyNode;
  default_config: BacktestConfig;
}

export interface StrategyRecord {
  id: string;
  name: string;
  description: string;
  is_preset: boolean;
  tree: StrategyNode;
  default_config: BacktestConfig;
  tags: string[];
  created_at: string;
  updated_at: string;
}

export interface ValidateStrategyResponse {
  tree: StrategyNode;
  symbols: string[];
  max_warmup_days: number;
  warnings: string[];
  macro_series?: string[];
}

export interface ComparisonSetRecord {
  id: string;
  name: string;
  strategy_ids: string[];
  benchmarks: BenchmarkSpec[];
  shared_config: BacktestConfig;
  created_at: string;
  updated_at: string;
}

/* ─────────────────────────── Simulation & Analytics ─────────────────────────── */

export interface BenchmarkSpec {
  kind: "ticker" | "preset";
  value: string;
  label?: string | null;
}

export interface StrategyInputSpec {
  name: string;
  strategy_id?: string | null;
  tree: StrategyNode;
  rebalance_override?: RebalanceConfig | null;
}

export interface MacroSeriesProvenance {
  series: string;
  fred_id: string;
  source: string;
  last_observation_date?: string | null;
  missing_months?: string[];
  stale_days?: number;
  fallback_used?: boolean;
}

export interface AlignmentNotice {
  requested_start_date: string;
  requested_end_date: string;
  effective_start_date: string;
  effective_end_date: string;
  warmup_days_applied: number;
  trimmed_start: boolean;
  trimmed_end: boolean;
  constraining_start_symbols: string[];
  constraining_end_symbols: string[];
  macro_fallback_used: boolean;
  macro_provenance?: MacroSeriesProvenance[];
  data_fingerprint?: string | null;
  symbol_provenance?: Record<string, string>;
  message: string;
}

export interface LedgerEntry {
  date: string;
  event_type: string;
  symbol: string;
  shares_delta: number;
  price: number;
  gross_amount: number;
  tax: number;
  fee_slippage: number;
  net_cash_impact: number;
  notes: string;
}

export interface ActiveNodeInterval {
  start_date: string;
  end_date: string;
  active_node_ids: string[];
  summary_label: string;
}

export interface ChartEventMarker {
  date: string;
  event_type: "SIGNAL_SWITCH" | "DCA_BOOST";
  label: string;
}

export interface ExecutionDiagnostics {
  blocked_entries: number;
  min_required_capital: number | null;
  blocked_symbols: string[];
}

export interface MonthlyReturnEntry {
  year: number;
  month: number;
  return_pct: number;
}

export interface SimulationResult {
  dates: string[];
  nav_nominal: number[];
  nav_real: number[];
  twr_daily_returns: number[];
  twr_index: number[];
  external_cashflows: number[];
  weights_history: Record<string, number[]>;
  ledger: LedgerEntry[];
  active_node_intervals: ActiveNodeInterval[];
  event_markers: ChartEventMarker[];
  total_contributed: number;
  total_withdrawn: number;
  gross_dividends: number;
  dividend_tax_paid: number;
  net_dividends: number;
  total_fees_slippage: number;
  annualized_turnover: number;
  depleted_date: string | null;
  shortfall_total: number;
  active_until: string | null;
  diagnostics?: ExecutionDiagnostics;
  monthly_returns?: MonthlyReturnEntry[];
}

export interface MetricsSummary {
  ending_value_nominal: number;
  ending_value_real: number;
  total_contributed: number;
  total_withdrawn: number;
  net_profit_nominal: number;
  gross_dividends: number;
  dividend_tax_paid: number;
  net_dividends: number;
  total_fees_slippage: number;
  annualized_turnover: number;
  twr_total_nominal: number;
  twr_cagr_nominal: number;
  twr_total_real: number;
  twr_cagr_real: number;
  xirr_nominal: number | null;
  xirr_real: number | null;
  annualized_volatility: number;
  max_drawdown: number;
  mdd_peak_date: string | null;
  mdd_trough_date: string | null;
  mdd_recovery_date: string | null;
  max_underwater_days: number;
  sharpe_ratio: number;
  sortino_ratio: number;
  calmar_ratio: number;
  ulcer_index: number;
  best_year: [number, number] | null;
  worst_year: [number, number] | null;
  positive_months_pct: number;
  daily_pnl_variance: number;
  daily_pnl_std: number;
  daily_return_variance: number;
  cvar_95: number;
  return_skewness: number | null;
  active_until: string | null;
  depleted_date: string | null;
}

export interface RollingWindowStats {
  window_years: number;
  min: number;
  p10: number;
  median: number;
  p90: number;
  max: number;
  positive_pct: number;
  beating_benchmark_pct: number | null;
}

export interface CalendarYearRow {
  year: number;
  months: Record<string, number | null>;
  annual_return: number;
}

export interface CrisisStats {
  name: string;
  start_date: string;
  end_date: string;
  overlap_start: string;
  overlap_end: string;
  total_return: number;
  max_drawdown: number;
  recovery_days: number | null;
  benchmark_return: number | null;
  excess_return: number | null;
}

export interface VarMethodEstimate {
  var_95: number;
  cvar_95: number;
  var_99: number;
  cvar_99: number;
}

export interface RiskVaRReport {
  historical: VarMethodEstimate;
  parametric_cov: VarMethodEstimate;
  monte_carlo: VarMethodEstimate;
  cov_vol_daily: number;
  cov_vol_annual: number;
  sample_size: number;
}

export interface CurrencyExposureEntry {
  currency: string;
  ending_weight: number;
  average_weight: number;
  fx_return_total: number;
}

export interface FxExposureReport {
  base_currency: string;
  exposures: CurrencyExposureEntry[];
  total_return_base: number;
  estimated_local_return: number;
  estimated_fx_contribution: number;
}

export interface SingleStrategyResult {
  name: string;
  metrics: MetricsSummary;
  simulation: SimulationResult;
  rolling_returns: Record<"1Y" | "3Y" | "5Y" | "10Y", RollingWindowStats | "insufficient_history">;
  calendar_matrix: CalendarYearRow[];
  crisis_breakdown: CrisisStats[];
  risk_var?: RiskVaRReport | null;
  fx_exposure?: FxExposureReport | null;
}

export interface BacktestRunResponse {
  run_id: string | null;
  alignment_notice: AlignmentNotice;
  dates: string[];
  strategies: SingleStrategyResult[];
  benchmarks: SingleStrategyResult[];
}

export interface RunSummaryPayload {
  alignment_notice?: AlignmentNotice;
  primary_metrics?: Partial<MetricsSummary>;
  strategy_names?: string[];
  data_fingerprint?: string | null;
  symbol_provenance?: Record<string, string>;
  [key: string]: unknown;
}

export interface RunSummaryRecord {
  id: string;
  run_type: string;
  strategy_id: string | null;
  title: string;
  summary: RunSummaryPayload;
  created_at: string;
}

export interface RunDetailRecord {
  id: string;
  run_type: string;
  strategy_id: string | null;
  title: string;
  request: Record<string, unknown>;
  summary: RunSummaryPayload;
  result: BacktestRunResponse;
  created_at: string;
}

/* ─────────────────────────── Monte Carlo & Sweep ─────────────────────────── */

export interface MonteCarloConfigPayload {
  num_simulations: number;
  horizon_years: number;
  block_size: number;
  random_seed: number;
  initial_capital?: number | null;
  dca?: DCAConfig | null;
  withdrawal?: WithdrawalConfig | null;
  inflation_mode?: "historical_cpi" | "fixed_rate" | "none" | null;
  fixed_inflation_rate?: number | null;
}

export interface MonteCarloResult {
  years: number[];
  percentiles_nominal: Record<"p10" | "p25" | "p50" | "p75" | "p90", number[]>;
  percentiles_real: Record<"p10" | "p25" | "p50" | "p75" | "p90", number[]>;
  fire_survival_rate: number;
  median_terminal_nominal: number;
  median_terminal_real: number;
  p10_terminal_real: number;
  p10_depletion_year: number | null;
  median_depletion_year: number | null;
  terminal_histogram: { bin_start: number; bin_end: number; count: number }[];
}

export interface SweepAxisPayload {
  target: "ast" | "config";
  path: string;
  label: string;
  values: (number | string)[];
}

export type SweepMetric =
  | "twr_cagr_nominal"
  | "sharpe_ratio"
  | "max_drawdown"
  | "calmar_ratio"
  | "xirr_nominal";

export interface SweepBestPoint {
  x_index: number;
  y_index: number;
  x_value: number | string;
  y_value: number | string | null;
  value: number;
}

export interface SweepResult {
  axes: SweepAxisPayload[];
  effective_start_date: string;
  effective_end_date: string;
  metrics: Record<string, (number | null)[][]>;
  best_point: SweepBestPoint | null;
}

export interface SweepApiRequest {
  tree: StrategyNode;
  config: BacktestConfig;
  sweep: {
    axes: SweepAxisPayload[];
    metric: SweepMetric;
  };
  offline_only?: boolean;
}

export interface MonteCarloApiRequest {
  tree: StrategyNode;
  config: BacktestConfig;
  monte_carlo?: MonteCarloConfigPayload;
  offline_only?: boolean;
}

export interface SweepJobStatus {
  job_id: string;
  status: "running" | "done" | "error" | "cancelled";
  completed: number;
  total: number;
  alignment_notice?: AlignmentNotice | null;
  result?: SweepResult | null;
  error?: string | null;
}

export interface MonteCarloJobStatus {
  job_id: string;
  status: "running" | "done" | "error" | "cancelled";
  completed: number;
  total: number;
  alignment_notice?: AlignmentNotice | null;
  result?: MonteCarloResult | null;
  error?: string | null;
}
