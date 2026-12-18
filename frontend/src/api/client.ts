import type {
  BacktestConfig,
  BacktestRunResponse,
  BenchmarkSpec,
  CacheMeta,
  ComparisonSetRecord,
  HealthResponse,
  MonteCarloConfigPayload,
  MonteCarloJobStatus,
  MonteCarloResult,
  RefreshResponse,
  RunDetailRecord,
  RunSummaryRecord,
  StrategyInputSpec,
  StrategyNode,
  StrategyPreset,
  StrategyRecord,
  SweepApiRequest,
  SweepAxisPayload,
  SweepJobStatus,
  SweepMetric,
  SweepResult,
  MonteCarloApiRequest,
  ValidateStrategyResponse,
} from "./types";

export class ApiError extends Error {
  status: number;
  detail: unknown;

  constructor(status: number, message: string, detail?: unknown) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.detail = detail;
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(path, init);
  if (!res.ok) {
    let message = `HTTP ${res.status}`;
    let detail: unknown = null;
    try {
      const payload = await res.json();
      detail = payload?.detail ?? payload;
      if (typeof payload?.detail === "string") {
        message = payload.detail;
      } else if (Array.isArray(payload?.detail)) {
        message = payload.detail
          .map((item: { loc?: unknown[]; msg?: string }) =>
            item?.loc ? `${item.loc.join(".")}: ${item.msg ?? "invalid"}` : item?.msg ?? "invalid",
          )
          .join("; ");
      } else if (payload?.message) {
        message = payload.message;
      }
    } catch {
      const text = await res.text().catch(() => "");
      if (text) message = text;
    }
    throw new ApiError(res.status, message, detail);
  }
  return (await res.json()) as T;
}

function jsonInit(method: string, body: unknown): RequestInit {
  return {
    method,
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  };
}

function cleanOperand(op: StrategyNode extends never ? never : import("./types").Operand): import("./types").Operand {
  if (op.kind === "constant") {
    return { kind: "constant", value: Number(op.value) };
  }
  if (op.kind === "macro") {
    return { kind: "macro", series: op.series, window: op.window ?? null };
  }
  return {
    kind: "indicator",
    symbol: op.symbol.trim().toUpperCase(),
    indicator: op.indicator,
    window: op.window ?? null,
    ...(op.timeframe ? { timeframe: op.timeframe } : {}),
  };
}

/** Ensures clean AST payload matching Pydantic extra="forbid". */
export function cleanStrategyNode(node: StrategyNode): StrategyNode {
  if (node.type === "asset") {
    return {
      ...(node.id ? { id: node.id } : {}),
      type: "asset",
      symbol: node.symbol.trim().toUpperCase(),
    };
  }
  if (node.type === "weight") {
    return {
      ...(node.id ? { id: node.id } : {}),
      type: "weight",
      method: node.method,
      lookback_days: node.lookback_days ?? 60,
      weights: node.method === "specified" ? (node.weights ?? []) : null,
      children: node.children.map(cleanStrategyNode),
    };
  }
  if (node.type === "if_else") {
    return {
      ...(node.id ? { id: node.id } : {}),
      type: "if_else",
      combinator: node.combinator,
      conditions: node.conditions.map((c) => ({
        left: cleanOperand(c.left),
        operator: c.operator,
        right: cleanOperand(c.right),
      })),
      then_branch: cleanStrategyNode(node.then_branch),
      else_branch: cleanStrategyNode(node.else_branch),
    };
  }
  return {
    ...(node.id ? { id: node.id } : {}),
    type: "filter_rank",
    metric: node.metric,
    window: Number(node.window),
    select: node.select,
    count: Number(node.count),
    weight_method: node.weight_method,
    vol_lookback_days: node.vol_lookback_days ?? 60,
    candidates: node.candidates.map((c) => ({
      ...(c.id ? { id: c.id } : {}),
      type: "asset",
      symbol: c.symbol.trim().toUpperCase(),
    })),
  };
}

/** Strips unknown fields from BacktestConfig before API calls. */
export function cleanBacktestConfig(cfg: BacktestConfig): BacktestConfig {
  const num = (value: unknown, fallback: number): number => {
    const parsed = Number(value);
    return Number.isFinite(parsed) ? parsed : fallback;
  };
  const today = new Date().toISOString().slice(0, 10);
  return {
    start_date: cfg.start_date || "2007-01-01",
    end_date: cfg.end_date || today,
    initial_capital: num(cfg.initial_capital, 100000),
    execution_timing: cfg.execution_timing ?? "next_open",
    share_granularity: cfg.share_granularity ?? "fractional",
    cash_yield_mode: cfg.cash_yield_mode ?? "tbill",
    inflation_mode: cfg.inflation_mode ?? "historical_cpi",
    fixed_inflation_rate: num(cfg.fixed_inflation_rate, 0.025),
    base_currency: cfg.base_currency ?? "USD",
    symbol_currencies: cfg.symbol_currencies ?? {},
    fx_enabled: Boolean(cfg.fx_enabled ?? false),
    dca: {
      frequency: cfg.dca?.frequency ?? "none",
      base_amount: num(cfg.dca?.base_amount, 0),
      step_up_mode: cfg.dca?.step_up_mode ?? "none",
      step_up_rate: num(cfg.dca?.step_up_rate, 0),
      drawdown_boost_target: cfg.dca?.drawdown_boost_target ?? "portfolio",
      drawdown_boost_symbol: cfg.dca?.drawdown_boost_symbol ?? null,
      drawdown_boost_tiers: Array.isArray(cfg.dca?.drawdown_boost_tiers)
        ? cfg.dca.drawdown_boost_tiers.map((t) => ({
            threshold: num(t.threshold, -0.1),
            boost_pct: num(t.boost_pct, 0),
          }))
        : [],
      dca_on_start_date: Boolean(cfg.dca?.dca_on_start_date ?? true),
      start_date: cfg.dca?.start_date || null,
      end_date: cfg.dca?.end_date || null,
    },
    withdrawal: {
      frequency: cfg.withdrawal?.frequency ?? "none",
      mode: cfg.withdrawal?.mode ?? "fixed_amount",
      annual_amount: num(cfg.withdrawal?.annual_amount, 0),
      annual_rate: num(cfg.withdrawal?.annual_rate, 0),
      cpi_adjusted: Boolean(cfg.withdrawal?.cpi_adjusted ?? true),
      start_date: cfg.withdrawal?.start_date || null,
      end_date: cfg.withdrawal?.end_date || null,
    },
    dividend: {
      tax_rate: num(cfg.dividend?.tax_rate, 0),
      mode: cfg.dividend?.mode ?? "drip",
      drip_commission_free: Boolean(cfg.dividend?.drip_commission_free ?? true),
    },
    friction: {
      commission_flat: num(cfg.friction?.commission_flat, 0),
      commission_bps: num(cfg.friction?.commission_bps, 0),
      slippage_bps: num(cfg.friction?.slippage_bps, 5),
      fx_spread_bps: num(cfg.friction?.fx_spread_bps, 0),
    },
    rebalance: {
      calendar: cfg.rebalance?.calendar ?? "none",
      drift_threshold:
        cfg.rebalance?.drift_threshold === null || cfg.rebalance?.drift_threshold === undefined
          ? null
          : num(cfg.rebalance.drift_threshold, 0.05),
      signal_eval_frequency: cfg.rebalance?.signal_eval_frequency ?? "monthly",
      min_trade_threshold: num(cfg.rebalance?.min_trade_threshold, 0.005),
    },
  };
}

export const api = {
  health: () => request<HealthResponse>("/api/v1/health"),

  listTickers: () => request<CacheMeta[]>("/api/v1/data/tickers"),
  getTickerMeta: (symbol: string) => request<CacheMeta>(`/api/v1/data/tickers/${encodeURIComponent(symbol)}/meta`),
  refreshTickers: (payload: { symbols: string[]; include_macro?: boolean; force?: boolean }) =>
    request<RefreshResponse>("/api/v1/data/refresh", jsonInit("POST", payload)),
  importCsv: (symbol: string, file: File) => {
    const fd = new FormData();
    fd.append("symbol", symbol.trim().toUpperCase());
    fd.append("file", file);
    return request<CacheMeta>("/api/v1/data/import-csv", { method: "POST", body: fd });
  },
  deleteCsvOverride: (symbol: string) =>
    request<CacheMeta>(`/api/v1/data/tickers/${encodeURIComponent(symbol)}/csv`, { method: "DELETE" }),

  listPresets: () => request<StrategyPreset[]>("/api/v1/strategies/presets"),
  validateStrategy: (tree: StrategyNode) =>
    request<ValidateStrategyResponse>("/api/v1/strategies/validate", jsonInit("POST", { tree: cleanStrategyNode(tree) })),
  listStrategies: () => request<StrategyRecord[]>("/api/v1/strategies"),
  createStrategy: (payload: {
    name: string;
    description: string;
    tree: StrategyNode;
    default_config: BacktestConfig;
    tags: string[];
  }) =>
    request<StrategyRecord>(
      "/api/v1/strategies",
      jsonInit("POST", {
        ...payload,
        tree: cleanStrategyNode(payload.tree),
        default_config: cleanBacktestConfig(payload.default_config),
      }),
    ),
  updateStrategy: (
    id: string,
    payload: {
      name: string;
      description: string;
      tree: StrategyNode;
      default_config: BacktestConfig;
      tags: string[];
    },
  ) =>
    request<StrategyRecord>(
      `/api/v1/strategies/${encodeURIComponent(id)}`,
      jsonInit("PUT", {
        ...payload,
        tree: cleanStrategyNode(payload.tree),
        default_config: cleanBacktestConfig(payload.default_config),
      }),
    ),
  deleteStrategy: (id: string) =>
    request<{ deleted: boolean }>(`/api/v1/strategies/${encodeURIComponent(id)}`, { method: "DELETE" }),

  listComparisonSets: () => request<ComparisonSetRecord[]>("/api/v1/comparison-sets"),
  createComparisonSet: (payload: {
    name: string;
    strategy_ids: string[];
    benchmarks: BenchmarkSpec[];
    shared_config: BacktestConfig;
  }) =>
    request<ComparisonSetRecord>(
      "/api/v1/comparison-sets",
      jsonInit("POST", {
        ...payload,
        shared_config: cleanBacktestConfig(payload.shared_config),
      }),
    ),
  deleteComparisonSet: (id: string) =>
    request<{ deleted: boolean }>(`/api/v1/comparison-sets/${encodeURIComponent(id)}`, { method: "DELETE" }),

  runBacktest: (payload: {
    strategies: StrategyInputSpec[];
    benchmarks: BenchmarkSpec[];
    config?: BacktestConfig;
    comparison_set_id?: string | null;
    offline_only?: boolean;
    save_snapshot?: boolean;
    title?: string | null;
  }) =>
    request<BacktestRunResponse>(
      "/api/v1/backtest/run",
      jsonInit("POST", {
        ...payload,
        strategies: payload.strategies.map((s) => ({
          ...s,
          tree: cleanStrategyNode(s.tree),
        })),
        config: payload.config ? cleanBacktestConfig(payload.config) : undefined,
      }),
    ),

  runMonteCarlo: (payload: {
    tree: StrategyNode;
    config: BacktestConfig;
    monte_carlo: MonteCarloConfigPayload;
    offline_only?: boolean;
  }) =>
    request<{ alignment_notice: BacktestRunResponse["alignment_notice"]; result: MonteCarloResult }>(
      "/api/v1/backtest/monte-carlo",
      jsonInit("POST", {
        ...payload,
        tree: cleanStrategyNode(payload.tree),
        config: cleanBacktestConfig(payload.config),
      }),
    ),

  runSweep: (payload: {
    tree: StrategyNode;
    config: BacktestConfig;
    sweep: {
      axes: SweepAxisPayload[];
      metric: SweepMetric;
    };
    offline_only?: boolean;
  }) =>
    request<{ alignment_notice: BacktestRunResponse["alignment_notice"]; result: SweepResult }>(
      "/api/v1/backtest/sweep",
      jsonInit("POST", {
        ...payload,
        tree: cleanStrategyNode(payload.tree),
        config: cleanBacktestConfig(payload.config),
      }),
    ),

  startSweepJob: (payload: SweepApiRequest) =>
    request<SweepJobStatus>(
      "/api/v1/backtest/sweep/jobs",
      jsonInit("POST", {
        ...payload,
        tree: cleanStrategyNode(payload.tree),
        config: cleanBacktestConfig(payload.config),
      }),
    ),

  getSweepJob: (jobId: string) =>
    request<SweepJobStatus>(`/api/v1/backtest/sweep/jobs/${encodeURIComponent(jobId)}`),

  cancelSweepJob: (jobId: string) =>
    request<SweepJobStatus>(`/api/v1/backtest/sweep/jobs/${encodeURIComponent(jobId)}/cancel`, { method: "POST" }),

  startMonteCarloJob: (payload: MonteCarloApiRequest) =>
    request<MonteCarloJobStatus>(
      "/api/v1/backtest/montecarlo/jobs",
      jsonInit("POST", {
        ...payload,
        tree: cleanStrategyNode(payload.tree),
        config: cleanBacktestConfig(payload.config),
      }),
    ),

  getMonteCarloJob: (jobId: string) =>
    request<MonteCarloJobStatus>(`/api/v1/backtest/montecarlo/jobs/${encodeURIComponent(jobId)}`),

  cancelMonteCarloJob: (jobId: string) =>
    request<MonteCarloJobStatus>(`/api/v1/backtest/montecarlo/jobs/${encodeURIComponent(jobId)}/cancel`, {
      method: "POST",
    }),

  listRuns: () => request<RunSummaryRecord[]>("/api/v1/runs"),
  getRun: (id: string) => request<RunDetailRecord>(`/api/v1/runs/${encodeURIComponent(id)}`),
  deleteRun: (id: string) =>
    request<{ deleted: boolean }>(`/api/v1/runs/${encodeURIComponent(id)}`, { method: "DELETE" }),
  exportRunUrl: (id: string, format: "csv" | "json") =>
    `/api/v1/runs/${encodeURIComponent(id)}/export?format=${format}`,
};

export function createDefaultConfig(): BacktestConfig {
  return {
    start_date: "2007-01-01",
    end_date: new Date().toISOString().slice(0, 10),
    initial_capital: 100000,
    execution_timing: "next_open",
    share_granularity: "fractional",
    cash_yield_mode: "tbill",
    inflation_mode: "historical_cpi",
    fixed_inflation_rate: 0.025,
    base_currency: "USD",
    symbol_currencies: {},
    fx_enabled: false,
    dca: {
      frequency: "none",
      base_amount: 1000,
      step_up_mode: "none",
      step_up_rate: 0.03,
      drawdown_boost_target: "portfolio",
      drawdown_boost_symbol: "SPY",
      drawdown_boost_tiers: [],
      dca_on_start_date: false,
      start_date: null,
      end_date: null,
    },
    withdrawal: {
      frequency: "none",
      mode: "percent_of_portfolio",
      annual_amount: 40000,
      annual_rate: 0.04,
      cpi_adjusted: true,
      start_date: null,
      end_date: null,
    },
    dividend: {
      tax_rate: 0,
      mode: "drip",
      drip_commission_free: true,
    },
    friction: {
      commission_flat: 0,
      commission_bps: 0,
      slippage_bps: 5,
      fx_spread_bps: 0,
    },
    rebalance: {
      calendar: "quarterly",
      drift_threshold: null,
      signal_eval_frequency: "daily",
      min_trade_threshold: 0.01,
    },
  };
}
