# Long-Term Strategy Backtester Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.
>
> **Delegation Split (per user rule & explicit request):**
> - **Tasks 1–9 (Backend Math Engine, Analytics, Data Pipeline, SQLite & FastAPI)** → Delegate via `delegate_to_opencode` (`worker-backend`), strictly ≤ 3 write files per slice with Git checkpoints before each write slice (requires local `git init` in Task 0).
> - **Tasks 0, 10–14 (Workspace Scaffold, Frontend React/TS/ECharts UI & Final Verification)** → Owned directly by **Antigravity**.

**Goal:** Build a local-first interactive Web App for long-term US stock and ETF investors featuring a unified Strategy Tree AST, realistic cashflow/dividend/tax/inflation simulation, multi-strategy benchmarking, rolling/crisis analytics, Block Bootstrap Monte Carlo FIRE survival, and 1D/2D parameter sweeps.

**Architecture:** Python FastAPI + NumPy/Pandas/SciPy backend (`backend/`) cleanly separated into pure-Python simulation kernel (`engine/`), Parquet/FRED/yfinance/CSV data layer (`data/`), SQLite persistence (`storage/`), and REST API (`api/`) serving a built React/TypeScript/Vite + Apache ECharts SPA (`frontend/`).

**Tech Stack:** Python 3.12+ (`uv`, FastAPI, Pydantic v2, Pandas, NumPy, SciPy, PyArrow, yfinance, pytest), SQLite + Parquet, React 19 + TypeScript + Vite + Apache ECharts + `echarts-gl` + Framer Motion + Lucide React.

**Spec:** [2026-12-14-long-term-backtester-design.md](file:///d:/Long%20term%20backtester/docs/superpowers/specs/2026-12-14-long-term-backtester-design.md)

---

## Global Constraints

- US stocks and US-listed ETFs only, USD-denominated only (no FX conversion or capital gains tax lots).
- Long-only portfolios: normalized daily target weights `>= 0` summing to `1.0` (remainder implicitly allocated to `"CASH"`).
- Dual-series price model: Total-Return `adj_close` for indicators/signals; split-adjusted raw `open`/`close` + split-adjusted `dividend` for share accounting, DRIP, and withholding tax.
- Default `next_open` execution timing (evaluate signal at day `T` close → execute at day `T+1` open; day `0` uses pre-start warmup only).
- Dual cash sub-ledgers: `strategic_cash` (explicit `"CASH"` target allocation) vs `unallocated_cash_pool` (`cash_pool` dividends & integer-share remainders); DCA invests `dca_amount + unallocated_cash_pool` without draining `strategic_cash`.
- Deterministic reproducibility: `drawdown(null)` expands from `effective_start_date`; Monte Carlo uses seeded RNG and paired `(strategy_twr, cpi_rate, ref_return)` circular block bootstrap; Sweep aligns the entire grid to max warmup across all cells (capped at 100 combos).
- English UI with Light-first Craft Fintech Luxury dual theme (`Light = Editorial Paper & Ink Elevated #F7F5F0`, `Dark = Obsidian Carbon Elevated #0B0D10`): subtle paper/carbon micro-grain, frosted-glass top bar & tooltips, 200–350ms `framer-motion` spring transitions (`prefers-reduced-motion` respected), zero purple/violet, zero cluttered nested rounded cards, zero emojis, unified Apache ECharts + `echarts-gl` Canvas.
- Workspace hygiene: do NOT commit `.opencode/`, `data_cache/market/`, `data_cache/macro/`, `data_cache/runs/`, `data_cache/*.db`, `.venv/`, or `frontend/node_modules/`. Never run `git commit` or `git push` without explicit user confirmation.

## Review Focus

1. **Ex-dividend date coinciding with `next_open` rebalance or DCA**: Per Spec §5.2 Single-day Ordering, `t` open pending fills (Step 2) settle *before* `t` ex-dividend accrual (Step 3), so `shares_at_open` after Step 2 receives the dividend and `integer` remainder stays in `unallocated_cash_pool` (pinned in Task 3).
2. **`initial_capital = 0` with delayed first DCA and mid-run FIRE `depleted_date`**: Must never raise `ZeroDivisionError` in TWR, Sharpe, or XIRR; post-depletion `0.0` NAV days must be excluded from Volatility/Sharpe/Sortino/Ulcer/Rolling denominators and flagged with `active_until` (pinned in Task 5).
3. **Incremental Parquet cache encountering a new Stock Split**: Incremental tail fetch detecting `Stock Splits != 0` in the delta window must trigger an automatic full-history refetch so split-adjusted prices and dividends remain consistent (pinned in Task 7).
4. **Malformed Strategy Tree, Oversized Sweep, and Missing Offline Ticker**: Weights `> 1.0`, `FilterRank` `count > len(candidates)`, Sweep `> 100` combinations, or uncached ticker in offline mode must fail cleanly with explicit node `id` / ticker error details (pinned in Tasks 1, 6, 7, 8b).
5. **`"CASH"` and zero-volatility assets inside `IfElse`, `FilterRank`, `rsi`, or `inverse_vol`**: Must synthesize `CASH` daily return index (`1.0` for `zero`, T-Bill compounded for `tbill`), return `RSI = 50.0` for flat series / `100.0` for gain-only series, and apply `epsilon = 1e-4` floor in `inverse_vol` (pinned in Task 2).

---

## File Structure Map

```text
d:\Long term backtester\
├── pyproject.toml                       # Python 3.12+ uv project & dependencies
├── .gitignore                           # Ignore .venv, .opencode, data_cache runtime files, node_modules, dist
├── data_cache/
│   └── bundled/
│       ├── CPIAUCSL.csv                 # Bundled offline US CPI fallback snapshot
│       └── DTB3.csv                     # Bundled offline 3M T-Bill fallback snapshot
├── backend/
│   ├── __init__.py
│   ├── engine/
│   │   ├── __init__.py
│   │   ├── ast.py                       # Strategy Tree AST Pydantic models, validator, node IDs, 6 presets
│   │   ├── config.py                    # BacktestConfig, DCA/FIRE/Tax/Friction/Inflation/Execution schemas
│   │   ├── indicators.py                # SMA, EMA, CumReturn, RSI, Drawdown, Volatility + CASH synthetic index
│   │   ├── evaluator.py                 # Daily AST weight evaluator + max_warmup_days + symbol extractor
│   │   ├── simulator.py                 # Dual-cash daily accounting engine, execution timing, cashflows, ledger
│   │   ├── metrics.py                   # TWR, Brent XIRR (Nominal/Real), MDD, Sharpe, Sortino, Calmar, Ulcer
│   │   ├── analytics.py                 # Rolling 1Y/3Y/5Y/10Y, Calendar Matrix, 4 Crisis Breakdowns
│   │   ├── montecarlo.py                # Paired Circular Block Bootstrap & FIRE Survival simulator
│   │   └── sweep.py                     # 1D/2D Parameter Sensitivity Sweep (<= 100 combos, unified alignment)
│   ├── data/
│   │   ├── __init__.py
│   │   ├── provider.py                  # DataProvider ABC, YFinanceProvider, FredProvider, CsvImportProvider
│   │   └── cache.py                     # ParquetCacheManager (incremental, split refetch, CSV lock) & DateAligner
│   ├── storage/
│   │   ├── __init__.py
│   │   └── db.py                        # SQLite DAO (strategies, presets, comparison_sets, runs + .json.gz blobs)
│   └── api/
│       ├── __init__.py
│       ├── routes_data.py               # /api/v1/data/* endpoints
│       ├── routes_strategies.py         # /api/v1/strategies/* & /api/v1/comparison-sets/* endpoints
│       ├── routes_backtest.py           # /api/v1/backtest/* & /api/v1/runs/* endpoints
│       └── app.py                       # FastAPI app factory, lifespan preset seeding, static SPA serving
├── tests/
│   ├── test_ast_and_config.py
│   ├── test_indicators_and_evaluator.py
│   ├── test_simulator_core.py
│   ├── test_simulator_cashflows.py
│   ├── test_metrics_and_analytics.py
│   ├── test_montecarlo_and_sweep.py
│   ├── test_data_and_storage.py
│   ├── test_storage.py
│   ├── test_routes_data_strategies.py
│   └── test_api.py
└── frontend/
    ├── package.json
    ├── index.html
    ├── tsconfig.json
    ├── vite.config.ts
    └── src/
        ├── main.tsx
        ├── App.tsx
        ├── styles/tokens.css            # Dual-theme CSS variables (Light Concept A / Dark Concept B) + typography
        ├── api/types.ts                 # TypeScript mirrors of AST, Config, RunResult, MonteCarlo, Sweep
        ├── api/client.ts                # Typed fetch wrapper for /api/v1/*
        ├── components/
        │   ├── AppShell.tsx             # 52px top bar, 4 tabs, theme toggle, Run CTA, bottom cache status bar
        │   ├── KpiRibbon.tsx            # Hairline-divided open KPI metrics strip
        │   ├── StrategyTreeEditor.tsx   # Indented block AST editor + inline edit + Visual/JSON toggle
        │   ├── ConfigPanel.tsx          # Hairline parameter rows (DCA, FIRE, Tax, Rebalance, Friction, Inflation)
        │   ├── LedgerTable.tsx          # Filterable Audit Ledger + CSV/JSON export
        │   └── charts/
        │       ├── EChartBox.tsx        # Theme-aware Apache ECharts Canvas wrapper + ResizeObserver
        │       ├── EquityDrawdownChart.tsx
        │       ├── AllocationChart.tsx
        │       ├── RollingCrisisView.tsx
        │       ├── MonteCarloChart.tsx
        │       └── SweepHeatmap.tsx
        └── pages/
            ├── WorkbenchPage.tsx        # 32%/68% hairline split workbench
            ├── ComparePage.tsx          # 1-4 strategies + 1-2 benchmarks side-by-side comparison
            ├── StressTestPage.tsx       # Monte Carlo FIRE & Parameter Sensitivity Sweep workspace
            └── LibraryDataPage.tsx      # Saved strategies, run snapshots, Parquet cache & CSV import/unlock
```

---

### Task 0: Workspace Scaffold & Offline Macro Snapshots

**Owner:** Antigravity (requires user confirmation before running `git init` / baseline commit)

**Files:**
- Create: `pyproject.toml`
- Create: `.gitignore`
- Create: `data_cache/bundled/CPIAUCSL.csv`
- Create: `data_cache/bundled/DTB3.csv`
- Create: `backend/__init__.py`, `backend/engine/__init__.py`, `backend/data/__init__.py`, `backend/storage/__init__.py`, `backend/api/__init__.py`

**Interfaces:**
- Produces: runnable `uv` virtual environment with `fastapi`, `uvicorn[standard]`, `pydantic>=2.7`, `pandas`, `numpy`, `scipy`, `pyarrow`, `yfinance`, `python-multipart`, `pytest`, `httpx`; and bundled FRED CSV fallback files (`DATE,VALUE`).

- [ ] **Step 1: Write `pyproject.toml` and `.gitignore`**

`.gitignore` excludes `.venv/`, `.opencode/`, `data_cache/market/`, `data_cache/macro/`, `data_cache/runs/`, `data_cache/*.db`, `frontend/node_modules/`, `frontend/dist/`, `__pycache__/`, `.pytest_cache/`. `pyproject.toml` configures Python `>=3.12`, `[project.dependencies]`, and `[tool.pytest.ini_options]` (`testpaths = ["tests"]`, `pythonpath = ["."]`).

- [ ] **Step 2: Fetch or generate `data_cache/bundled/CPIAUCSL.csv` and `data_cache/bundled/DTB3.csv`**

Download official FRED CSV snapshots (fallback to minimal valid historical monthly CPI `1990-01-01..2026-11-01` & daily 3M T-Bill series if network restricted, noting source date).

- [ ] **Step 3: Initialize Python environment and verify `pytest` runs**

Run: `uv sync; uv run pytest --version`
Expected: `pytest` version printed with exit code 0.

- [ ] **Step 4: Initialize Git repository (only after user confirmation)**

Run: `git init; git add pyproject.toml .gitignore data_cache/bundled backend; git commit -m "chore: scaffold project and bundled macro fallbacks"`

---

### Task 1: Strategy Tree AST, Validation, Presets & Config Schemas

**Owner:** OpenCode (`worker-backend` — 3 files)

**Files:**
- Create: `backend/engine/ast.py`
- Create: `backend/engine/config.py`
- Test: `tests/test_ast_and_config.py`

**Interfaces:**
- Produces in `backend/engine/ast.py`:
  - `AssetNode`, `WeightNode`, `IfElseNode`, `FilterRankNode`, `Condition`, `ConstantOperand`, `IndicatorOperand`, `StrategyNode` (discriminated union on `type`)
  - `validate_strategy_tree(node: dict | StrategyNode) -> ValidationResult` (`tree: StrategyNode`, `symbols: list[str]`, `max_warmup_days: int`, `warnings: list[str]`; auto-populates deterministic `id` if missing)
  - `get_builtin_presets() -> list[StrategyPreset]` (all 6 presets from Spec §5.1)
- Produces in `backend/engine/config.py`:
  - `DcaConfig`, `DrawdownBoostTier`, `WithdrawalConfig`, `DividendConfig`, `FrictionConfig`, `RebalanceConfig`, `BacktestConfig`

- [ ] **Step 1: Write failing tests in `tests/test_ast_and_config.py`**

```python
import pytest
from pydantic import ValidationError
from backend.engine.ast import validate_strategy_tree, get_builtin_presets
from backend.engine.config import BacktestConfig

def test_specified_weights_exceeding_one_rejected():
    raw = {
        "type": "weight",
        "method": "specified",
        "weights": [0.7, 0.4],
        "children": [{"type": "asset", "symbol": "vti"}, {"type": "asset", "symbol": "bnd"}],
    }
    with pytest.raises(ValueError, match="sum"):
        validate_strategy_tree(raw)

def test_specified_weights_under_one_warns_implicit_cash_and_assigns_ids():
    raw = {
        "type": "weight",
        "method": "specified",
        "weights": [0.6],
        "children": [{"type": "asset", "symbol": "vti"}],
    }
    res = validate_strategy_tree(raw)
    assert res.tree.id
    assert res.tree.children[0].id
    assert res.symbols == ["VTI", "CASH"]
    assert any("CASH" in w for w in res.warnings)

def test_filter_rank_rejects_count_gt_candidates_and_non_asset_candidate():
    raw = {
        "type": "filter_rank",
        "metric": "cum_return",
        "window": 252,
        "select": "top",
        "count": 3,
        "weight_method": "equal",
        "candidates": [{"type": "asset", "symbol": "SPY"}, {"type": "asset", "symbol": "VXUS"}],
    }
    with pytest.raises(ValueError):
        validate_strategy_tree(raw)

def test_presets_all_six_valid_and_warmup_computed():
    presets = get_builtin_presets()
    assert len(presets) == 6
    gem = next(p for p in presets if "GEM" in p.name or "Dual Momentum" in p.name)
    res = validate_strategy_tree(gem.tree)
    assert res.max_warmup_days >= 252

def test_backtest_config_defaults_anti_lookahead_and_fractional():
    cfg = BacktestConfig(start_date="2010-01-01", end_date="2020-12-31")
    assert cfg.execution_timing == "next_open"
    assert cfg.share_granularity == "fractional"
    assert cfg.friction.slippage_bps == 5.0
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_ast_and_config.py -v`
Expected: FAIL (`ModuleNotFoundError: No module named 'backend.engine.ast'`).

- [ ] **Step 3: Implement `backend/engine/config.py` and `backend/engine/ast.py`**

Implement Pydantic v2 models matching Spec §5.1 and §5.3 (`DcaConfig` with `dca_on_start_date: bool = True`, `WithdrawalConfig` with annualized `fixed_amount` / `percent_of_portfolio`, `DividendConfig`, `FrictionConfig`, `RebalanceConfig`, `BacktestConfig`). In `ast.py`, enforce ticker uppercase normalization, `weights` length & sum `<= 1.0 + 1e-6`, `FilterRankNode.candidates` restricted to `AssetNode`, `inverse_vol` warning when mixing `"CASH"`, deterministic `id` assignment (`n0`, `n0.0`, ...), `max_warmup_days` calculation, and all 6 presets with default `BacktestConfig`.

- [ ] **Step 4: Run tests to verify pass**

Run: `uv run pytest tests/test_ast_and_config.py -v`
Expected: PASS (5 passed).

---

### Task 2: Indicator Engine, `"CASH"` Synthetic Series & Daily AST Evaluator

**Owner:** OpenCode (`worker-backend` — 3 files)

**Files:**
- Create: `backend/engine/indicators.py`
- Create: `backend/engine/evaluator.py`
- Test: `tests/test_indicators_and_evaluator.py`

**Interfaces:**
- Consumes: `StrategyNode`, `validate_strategy_tree` from `backend/engine/ast.py`.
- Produces in `backend/engine/indicators.py`:
  - `build_cash_adj_close(dates: pd.DatetimeIndex, cash_yield_mode: Literal["zero", "tbill"], tbill_annual_rates: pd.Series | None) -> pd.Series`
  - `compute_indicator(adj_close: pd.Series, indicator: str, window: int | None, effective_start_idx: int = 0) -> pd.Series`
  - `IndicatorCache` (memoizes `(symbol, indicator, window)` over a single backtest run)
- Produces in `backend/engine/evaluator.py`:
  - `evaluate_tree_with_trace(node: StrategyNode, idx: int, adj_close_map: dict[str, pd.Series], indicator_cache: IndicatorCache) -> tuple[dict[str, float], list[str]]` (returns normalized weights + ordered list of active node IDs visited during evaluation)
  - `evaluate_tree(node: StrategyNode, idx: int, adj_close_map: dict[str, pd.Series], indicator_cache: IndicatorCache) -> dict[str, float]` (delegates to `evaluate_tree_with_trace`)

- [ ] **Step 1: Write failing tests in `tests/test_indicators_and_evaluator.py`**

```python
import numpy as np
import pandas as pd
import pytest
from backend.engine.ast import validate_strategy_tree
from backend.engine.indicators import build_cash_adj_close, compute_indicator, IndicatorCache
from backend.engine.evaluator import evaluate_tree

def test_rsi_flat_and_gain_only_edge_cases():
    dates = pd.bdate_range("2020-01-01", periods=30)
    flat = pd.Series(1.0, index=dates)
    rising = pd.Series(np.linspace(100.0, 130.0, 30), index=dates)
    assert compute_indicator(flat, "rsi", 14).iloc[-1] == pytest.approx(50.0)
    assert compute_indicator(rising, "rsi", 14).iloc[-1] == pytest.approx(100.0)

def test_drawdown_null_starts_at_effective_start_idx():
    dates = pd.bdate_range("2020-01-01", periods=10)
    # Warmup peak 200 at idx 1, effective_start_idx=5 has price 100 then drops to 90 at idx 6
    s = pd.Series([150, 200, 120, 110, 105, 100, 90, 95, 100, 110], index=dates, dtype=float)
    dd = compute_indicator(s, "drawdown", None, effective_start_idx=5)
    assert dd.iloc[5] == pytest.approx(0.0)
    assert dd.iloc[6] == pytest.approx(-0.10)

def test_cash_synthetic_tbill_and_if_else_filter_rank_and_inverse_vol():
    dates = pd.bdate_range("2020-01-01", periods=100)
    tbill = pd.Series(0.05, index=dates)
    cash_s = build_cash_adj_close(dates, "tbill", tbill)
    assert cash_s.iloc[-1] > 1.0
    spy = pd.Series(np.linspace(100, 150, 100), index=dates)
    shy = pd.Series(np.linspace(100, 102, 100), index=dates)
    tree = validate_strategy_tree({
        "type": "if_else",
        "combinator": "AND",
        "conditions": [{"left": {"kind": "indicator", "symbol": "SPY", "indicator": "price"}, "operator": ">", "right": {"kind": "indicator", "symbol": "SPY", "indicator": "sma", "window": 20}}],
        "then_branch": {"type": "weight", "method": "inverse_vol", "lookback_days": 20, "children": [{"type": "asset", "symbol": "SPY"}, {"type": "asset", "symbol": "CASH"}]},
        "else_branch": {"type": "asset", "symbol": "SHY"},
    }).tree
    adj_map = {"SPY": spy, "SHY": shy, "CASH": cash_s}
    cache = IndicatorCache(adj_map, effective_start_idx=50)
    weights, active_ids = evaluate_tree_with_trace(tree, 99, adj_map, cache)
    assert sum(weights.values()) == pytest.approx(1.0)
    assert weights["CASH"] > weights["SPY"]
    assert tree.id in active_ids and tree.then_branch.id in active_ids and tree.else_branch.id not in active_ids
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_indicators_and_evaluator.py -v`
Expected: FAIL (`ModuleNotFoundError`).

- [ ] **Step 3: Implement `backend/engine/indicators.py` and `backend/engine/evaluator.py`**

Implement `sma`, `ema` (`ewm(span=n, adjust=False)`), `cum_return`, Wilder's `rsi` (`avg_loss == 0 & avg_gain > 0 -> 100.0`, both `0 -> 50.0`), `drawdown` (rolling `n` or expanding from `effective_start_idx`), and annualized `volatility(n)` (`ddof=1 * sqrt(252)`). In `evaluator.py`, implement `evaluate_tree_with_trace` (and `evaluate_tree` wrapper) supporting `AssetNode`, `WeightNode` (`equal`, `specified` with implicit `"CASH"` remainder, `inverse_vol` evaluating each child's current `idx` weights over `[idx - lookback_days + 1 : idx + 1]` with `epsilon = 1e-4` floor), `IfElseNode` (`AND`/`OR`, recording taken branch IDs), and `FilterRankNode` (stable sort on tie, recording selected candidate node IDs). Merge duplicate ticker keys by addition and normalize to sum `1.0`.

- [ ] **Step 4: Run tests to verify pass**

Run: `uv run pytest tests/test_indicators_and_evaluator.py -v`
Expected: PASS.

---

### Task 3: Core Portfolio Simulator — Execution Timing, Rebalance/Signal State Machine, Dividends & Friction

**Owner:** OpenCode (`worker-backend` — 2 files)

**Files:**
- Create: `backend/engine/simulator.py`
- Test: `tests/test_simulator_core.py`

**Interfaces:**
- Consumes: `StrategyNode` (`ast.py`), `BacktestConfig` (`config.py`), `IndicatorCache` / `build_cash_adj_close` (`indicators.py`), `evaluate_tree_with_trace` (`evaluator.py`).
- Produces in `backend/engine/simulator.py`:
  - `MarketFrame` dataclass (aligned DataFrames per symbol: `open`, `close`, `adj_close`, `dividend`, plus `cpi_index`, `tbill_rate`, `dates`, `effective_start_idx`)
  - `LedgerEntry`, `ActiveNodeInterval` (`start_date`, `end_date`, `active_node_ids`, `summary_label`), `ChartEventMarker` (`date`, `event_type`, `label`), `SimulationResult` (`dates`, `nav_nominal`, `nav_real`, `twr_daily_returns`, `twr_index`, `external_cashflows`, `weights_history`, `ledger`, `active_node_intervals`, `event_markers`, `total_contributed`, `total_withdrawn`, `gross_dividends`, `dividend_tax_paid`, `net_dividends`, `total_fees_slippage`, `annualized_turnover`, `depleted_date`, `shortfall_total`, `active_until`)
  - `run_simulation(tree: StrategyNode, config: BacktestConfig, market: MarketFrame) -> SimulationResult`

- [ ] **Step 1: Write failing tests in `tests/test_simulator_core.py`**

Write deterministic synthetic-series tests covering:
1. `test_buy_and_hold_drip_parity_with_adj_close`: zero tax, zero friction, `same_close`, free DRIP matches `adj_close` cumulative return within `< 0.01%`.
2. `test_dividend_withholding_tax_and_cash_pool_tbill_interest`: 30% withholding tax on ex-date, `cash_pool` goes to `unallocated_cash_pool` and accrues daily `tbill` interest until next rebalance.
3. `test_anti_lookahead_next_open_mutation`: mutate `T+1` `close` & `adj_close` (keeping `T+1` `open` & `0..T` fixed); assert target weights and `T+1` open fill shares are bit-identical.
4. `test_ex_dividend_on_next_open_rebalance_day_follows_single_day_ordering`: rebalance queued at `T` close fills at `T+1` open (Step 2) before `T+1` ex-dividend accrual (Step 3), and `integer` granularity leaves remainder in `unallocated_cash_pool`.
5. `test_signal_min_trade_threshold_and_daily_drift_band`: `inverse_vol` small daily shifts below `0.005` one-way turnover vs `last_executed_target_weights` do NOT trigger `SIGNAL_SWITCH`, while mid-month `drift_threshold = 0.05` breach triggers `REBALANCE`.
6. `test_active_node_intervals_run_length_compressed_and_event_markers`: regime switch between `THEN` and `ELSE` produces contiguous run-length-compressed `active_node_intervals` matching every simulated date and emits a `SIGNAL_SWITCH` `ChartEventMarker`.

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_simulator_core.py -v`
Expected: FAIL (`ModuleNotFoundError`).

- [ ] **Step 3: Implement core daily state machine in `backend/engine/simulator.py`**

Implement `MarketFrame`, `LedgerEntry`, `SimulationResult`, and `run_simulation` strictly following Spec §5.2 Single-day Ordering (`1. CASH overnight interest -> 2. Pending next_open fills -> 3. Ex-dividend tax + DRIP/cash_pool -> 4. Close NAV & weights -> 5. same_close execution or next_open decision scheduling`), dual cash ledgers (`strategic_cash`, `unallocated_cash_pool`), slippage (`raw * (1 +/- slippage_bps/10000)`), flat+bps fees with cash-non-negative scaling, and turnover tracking.

- [ ] **Step 4: Run tests to verify pass**

Run: `uv run pytest tests/test_simulator_core.py -v`
Expected: PASS (5 passed).

---

### Task 4: Simulator Cashflows — Step-up DCA, Drawdown-Boost DCA & FIRE Withdrawals

**Owner:** OpenCode (`worker-backend` — 2 files)

**Files:**
- Modify: `backend/engine/simulator.py`
- Test: `tests/test_simulator_cashflows.py`

**Interfaces:**
- Consumes & extends: `run_simulation` in `backend/engine/simulator.py` and `DcaConfig` / `WithdrawalConfig` in `backend/engine/config.py`.
- Produces: full DCA + FIRE lifecycle cashflow support inside `run_simulation` and `SimulationResult`.

- [ ] **Step 1: Write failing tests in `tests/test_simulator_cashflows.py`**

Write deterministic tests covering:
1. `test_step_up_dca_fixed_pct_and_drawdown_boost_tiers`: monthly DCA `$1,000`, `+5%` annual step-up at 12-month anniversaries, `-10% -> +25%` and `-20% -> +50%` non-stacking tiers on `portfolio` TWR drawdown (with `initial_capital = 0`, verifying TWR drawdown triggers even while NAV grows from DCA) and on `reference_symbol`.
2. `test_dca_preserves_strategic_cash_and_sweeps_unallocated_pool`: `Weight(specified, [0.8], [VTI])` (20% `strategic_cash`) + `$1,000` DCA + `$100` `unallocated_cash_pool` allocates 80% (`$880`) to `VTI` and 20% (`$220`) to `strategic_cash`, keeping prior `strategic_cash` intact.
3. `test_fire_cpi_adjusted_withdrawal_pro_rata_and_depletion`: Preset-6 style annualized `4%` / `$40,000/yr` divided `/12` for monthly payout, CPI-escalated, drains `unallocated_cash_pool` -> `strategic_cash` -> pro-rata asset sales with friction, and records exact `depleted_date`, `shortfall_total`, and non-negative `NAV = 0.0` afterward.
4. `test_lifecycle_dca_then_withdrawal_dates`: `dca.end_date` followed by `withdrawal.start_date` transitions cleanly without overlap.

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_simulator_cashflows.py -v`
Expected: FAIL.

- [ ] **Step 3: Implement DCA & FIRE withdrawal mechanics in `backend/engine/simulator.py`**

Implement period-start trading-day scheduling (`monthly`/`quarterly`/`annual`/`weekly`/`biweekly` + `dca_on_start_date`), anniversary step-up (`fixed_pct` / `cpi`), drawdown-boost matching deepest tier via `portfolio` TWR index or `reference_symbol`, annualized FIRE withdrawal `/ periods_per_year` with CPI adjustment, pro-rata liquidation solving gross sale for net target + fees, and depletion clamping.

- [ ] **Step 4: Run tests to verify pass**

Run: `uv run pytest tests/test_simulator_core.py tests/test_simulator_cashflows.py -v`
Expected: PASS.

---

### Task 5: Performance Metrics, XIRR, Rolling Returns & Crisis Breakdown

**Owner:** OpenCode (`worker-backend` — 3 files)

**Files:**
- Create: `backend/engine/metrics.py`
- Create: `backend/engine/analytics.py`
- Test: `tests/test_metrics_and_analytics.py`

**Interfaces:**
- Consumes: `SimulationResult`, `MarketFrame` (`backend/engine/simulator.py`).
- Produces in `backend/engine/metrics.py`:
  - `MetricsSummary` Pydantic model (Nominal & Real Ending Value, Contributed, Withdrawn, Dividends Gross/Tax/Net, Fees/Slippage, Turnover, TWR Total & CAGR Nominal/Real, XIRR Nominal/Real, Annualized Vol, MDD, Peak/Trough/Recovery dates, Max Underwater Days, Sharpe, Sortino, Calmar, Ulcer Index, Best/Worst Year, % Positive Months, `active_until`)
  - `compute_metrics(result: SimulationResult, market: MarketFrame) -> MetricsSummary`
  - `compute_xirr(cashflows: list[tuple[pd.Timestamp, float]]) -> float | None`
- Produces in `backend/engine/analytics.py`:
  - `CRISIS_WINDOWS` (the 4 windows from Spec §5.4.3)
  - `compute_rolling_returns(twr_daily: pd.Series, dates: pd.DatetimeIndex, benchmark_twr_daily: pd.Series | None) -> dict[str, RollingWindowStats | str]`
  - `compute_calendar_matrix(twr_daily: pd.Series, dates: pd.DatetimeIndex) -> list[CalendarYearRow]`
  - `compute_crisis_breakdown(twr_daily: pd.Series, dates: pd.DatetimeIndex, benchmark_twr_daily: pd.Series | None) -> list[CrisisStats]`

- [ ] **Step 1: Write failing tests in `tests/test_metrics_and_analytics.py`**

Write tests verifying:
1. `test_twr_vs_xirr_separation_and_brent_fallback`: constant `+10%/yr` synthetic price with lumpy buy-low vs buy-high cashflows yields `TWR CAGR ≈ 10%` while `XIRR` diverges cleanly; invalid all-positive cashflows return `None`.
2. `test_fisher_equation_real_cagr_under_fixed_inflation`: fixed `2.5%/yr` inflation satisfies `(1 + cagr_nom) / (1 + 0.025) - 1 == cagr_real`.
3. `test_depleted_and_zero_initial_capital_truncation`: `initial_capital = 0` delayed DCA + mid-run `depleted_date` truncates `Volatility`/`Sharpe`/`Rolling` to active non-zero period and sets `active_until`.
4. `test_rolling_windows_calendar_matrix_and_crisis_filter`: short 2Y series returns `"insufficient_history"` for `3Y`/`5Y`/`10Y`; series spanning 2007–2023 reports GFC, COVID, and 2022 crises while excluding 2000 Dot-Com.

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_metrics_and_analytics.py -v`
Expected: FAIL.

- [ ] **Step 3: Implement `backend/engine/metrics.py` and `backend/engine/analytics.py`**

Use `scipy.optimize.brentq` on `[-0.9999, 100.0]` with fallback sign-check for XIRR; compute excess returns over `market.tbill_rate` daily risk-free rate for Sharpe & Sortino; slice active period `[first_invested_idx : depleted_idx + 1]` for risk & rolling stats.

- [ ] **Step 4: Run tests to verify pass**

Run: `uv run pytest tests/test_metrics_and_analytics.py -v`
Expected: PASS.

---

### Task 6: Block Bootstrap Monte Carlo & Parameter Sensitivity Sweep

**Owner:** OpenCode (`worker-backend` — 3 files)

**Files:**
- Create: `backend/engine/montecarlo.py`
- Create: `backend/engine/sweep.py`
- Test: `tests/test_montecarlo_and_sweep.py`

**Interfaces:**
- Consumes: `SimulationResult`, `MarketFrame`, `run_simulation` (`simulator.py`), `compute_metrics` (`metrics.py`), `validate_strategy_tree` (`ast.py`).
- Produces in `backend/engine/montecarlo.py`:
  - `MonteCarloRequest`, `MonteCarloResult` (`years`, `percentiles_nominal`, `percentiles_real` for P10/P25/P50/P75/P90, `fire_survival_rate`, `depletion_years_summary`, `terminal_histogram`)
  - `run_monte_carlo(result: SimulationResult, market: MarketFrame, req: MonteCarloRequest) -> MonteCarloResult`
- Produces in `backend/engine/sweep.py`:
  - `SweepAxis`, `SweepRequest`, `SweepResult`
  - `run_parameter_sweep(tree: StrategyNode, config: BacktestConfig, market_loader: Callable[[list[str], int], MarketFrame], req: SweepRequest) -> SweepResult`

- [ ] **Step 1: Write failing tests in `tests/test_montecarlo_and_sweep.py`**

```python
def test_monte_carlo_seeded_reproducibility_and_paired_ref_drawdown():
    # Two identical runs with random_seed=42 return bit-identical survival rate & P50 curves;
    # paired (twr, cpi, ref_ret) preserves correlation and supports Drawdown-Boost DCA.
    ...

def test_sweep_max_100_combos_rejected_and_unified_warmup_aligned():
    # 11 x 10 = 101 combos raises ValueError("100");
    # 1D SMA [20, 50] x Rebalance ["monthly", "quarterly"] aligns all 4 runs to warmup=50 start date.
    ...
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_montecarlo_and_sweep.py -v`
Expected: FAIL.

- [ ] **Step 3: Implement `backend/engine/montecarlo.py` and `backend/engine/sweep.py`**

In `montecarlo.py`, vectorize `num_simulations` paths (`1..5000`) using `np.random.default_rng(seed)` circular block indices of `block_size` (default `21`) over `(strategy_twr, cpi_daily_factor, ref_symbol_return)` so CPI & external drawdown boost correlate accurately. In `sweep.py`, validate `len(grid) <= 100`, support AST `node_id` numeric/enum mutations and `BacktestConfig` field mutations, compute `max_warmup` across all grid configs, load one unified `MarketFrame`, and return grid matrices for `cagr_twr`, `sharpe`, `mdd`, `calmar`, `xirr`.

- [ ] **Step 4: Run tests to verify pass**

Run: `uv run pytest tests/test_montecarlo_and_sweep.py -v`
Expected: PASS.

---

### Task 7: Data Providers (`yfinance`, FRED, CSV), Parquet Cache & Date Aligner

**Owner:** OpenCode (`worker-backend` — 3 files)

**Files:**
- Create: `backend/data/provider.py`
- Create: `backend/data/cache.py`
- Test: `tests/test_data_and_storage.py`

**Interfaces:**
- Consumes: `MarketFrame` (`backend/engine/simulator.py`).
- Produces in `backend/data/provider.py`:
  - `DataProvider` ABC, `YFinanceProvider`, `FredProvider` (with `data_cache/bundled/` fallback), `CsvImportProvider` (`Date, Close` required; auto-computes `Adj Close` from dividends if missing).
- Produces in `backend/data/cache.py`:
  - `ParquetCacheManager(cache_dir: Path, provider: DataProvider, fred: FredProvider, db_meta_callbacks...)`
  - `align_market_frame(symbols: list[str], start_date: str, end_date: str, warmup_days: int, inflation_mode: str, fixed_inflation_rate: float, cash_yield_mode: str, cache_mgr: ParquetCacheManager, offline_only: bool = False) -> tuple[MarketFrame, AlignmentNotice]`

- [ ] **Step 1: Write failing tests in `tests/test_data_and_storage.py` (data/cache section)**

Test with mocked `yfinance`/HTTP (zero real network):
1. `test_incremental_cache_detects_new_split_and_triggers_full_refetch`: mock tail update returning `Stock Splits = 2.0`; assert full-history refetch called and Parquet updated consistently.
2. `test_csv_override_locked_against_force_refresh_until_reset`: importing CSV sets `source='csv'`; `refresh_ticker(..., force=True)` skips overwrite until `reset_csv_override(symbol)` is called.
3. `test_alignment_notice_trims_to_latest_ipo_after_warmup_and_fred_fallback`: ticker `QQQM` (late start) trims `effective_start_date` and emits explicit `alignment_notice`; unreachable FRED falls back to `data_cache/bundled/`; uncached ticker in `offline_only=True` raises an explicit error naming the missing ticker.

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_data_and_storage.py -v`
Expected: FAIL.

- [ ] **Step 3: Implement `backend/data/provider.py` and `backend/data/cache.py`**

Implement `YFinanceProvider(auto_adjust=False, actions=True)`, `FredProvider` (`CPIAUCSL`, `DTB3`/`TB3MS` + bundled fallback + linear daily CPI interpolation), `CsvImportProvider`, `ParquetCacheManager` (1-trading-day freshness window, offline mode, split detection full refetch, CSV lock), and `align_market_frame`.

- [ ] **Step 4: Run tests to verify pass**

Run: `uv run pytest tests/test_data_and_storage.py -v`
Expected: PASS.

---

### Task 8a: SQLite Persistence DAO

**Owner:** OpenCode (`worker-backend` — 2 files)

**Files:**
- Create: `backend/storage/db.py`
- Test: `tests/test_storage.py`

**Interfaces:**
- Consumes: `ast.py` (`get_builtin_presets`), `config.py`.
- Produces in `backend/storage/db.py`:
  - `Database(db_path: Path, runs_dir: Path)` initializing tables `strategies`, `comparison_sets`, `backtest_runs`, `market_cache_meta` (Spec §5.5), seeding the 6 built-in presets idempotently, CRUD methods, and `.json.gz` blob read/write for large run payloads.

- [ ] **Step 1: Write failing tests in `tests/test_storage.py`**

Test preset idempotent seeding (`len == 6` after repeated init), strategy & comparison_set CRUD, `backtest_runs` `.json.gz` save/load/delete file cleanup, and `market_cache_meta` upserts.

- [ ] **Step 2: Run test to verify failure**

Run: `uv run pytest tests/test_storage.py -v`
Expected: FAIL.

- [ ] **Step 3: Implement `backend/storage/db.py`**

Implement parameterized `sqlite3` DAO with WAL mode and gzip JSON blob persistence in `data_cache/runs/{id}.json.gz`.

- [ ] **Step 4: Run storage tests to verify pass**

Run: `uv run pytest tests/test_storage.py -v`
Expected: PASS.

---

### Task 8b: Data & Strategy / Comparison-Set FastAPI Routers

**Owner:** OpenCode (`worker-backend` — 3 files)

**Files:**
- Create: `backend/api/routes_data.py`
- Create: `backend/api/routes_strategies.py`
- Test: `tests/test_routes_data_strategies.py`

**Interfaces:**
- Consumes: `ast.py`, `config.py`, `cache.py`, `provider.py`, `db.py`.
- Produces in `backend/api/routes_data.py`:
  - `router` mounted at `/api/v1/data`: `GET /tickers/{symbol}/meta`, `POST /refresh`, `POST /import-csv`, `DELETE /tickers/{symbol}/csv`.
- Produces in `backend/api/routes_strategies.py`:
  - `router` mounted at `/api/v1`: `/strategies` CRUD + `/strategies/presets` + `/strategies/validate` + `/comparison-sets` CRUD.

- [ ] **Step 1: Write failing router tests in `tests/test_routes_data_strategies.py`**

Test `/strategies/presets`, `/strategies/validate` (valid + 422 invalid AST with node `id`), `/comparison-sets` CRUD, and `/data/import-csv` -> `/data/refresh` (CSV lock preserved) -> `DELETE /data/tickers/{symbol}/csv`.

- [ ] **Step 2: Run test to verify failure**

Run: `uv run pytest tests/test_routes_data_strategies.py -v`
Expected: FAIL.

- [ ] **Step 3: Implement `backend/api/routes_data.py` and `backend/api/routes_strategies.py`**

Implement FastAPI routers validating AST nodes, comparison sets, and CSV uploads with clean 400/404/422 error responses.

- [ ] **Step 4: Run router tests to verify pass**

Run: `uv run pytest tests/test_routes_data_strategies.py -v`
Expected: PASS.

---

### Task 9: Backtest/Analysis FastAPI Router, App Factory & End-to-End Backend API Tests

**Owner:** OpenCode (`worker-backend` — 3 files)

**Files:**
- Create: `backend/api/routes_backtest.py`
- Create: `backend/api/app.py`
- Test: `tests/test_api.py`

**Interfaces:**
- Consumes: all `backend/engine/*`, `backend/data/*`, `backend/storage/db.py`, `routes_data.py`, `routes_strategies.py`.
- Produces in `backend/api/routes_backtest.py`:
  - `POST /api/v1/backtest/run` (1–4 strategies + 0–2 benchmarks, preset benchmarks keep own rebalance frequency, optional `comparison_set_id` & `save_snapshot`)
  - `POST /api/v1/backtest/monte-carlo`
  - `POST /api/v1/backtest/sweep`
  - `GET /api/v1/runs`, `GET /api/v1/runs/{id}`, `DELETE /api/v1/runs/{id}`, `GET /api/v1/runs/{id}/export?format=csv|json`
- Produces in `backend/api/app.py`:
  - `create_app(data_dir: Path | None = None, offline_only: bool = False) -> FastAPI` (including `GET /api/v1/health` and optional static SPA mount when `frontend/dist` exists).

- [ ] **Step 1: Write failing API integration tests in `tests/test_api.py`**

Use FastAPI `TestClient` with seeded synthetic Parquet fixtures in `tmp_path`:
1. `test_health_presets_and_validate_ast`: verifies 6 presets seeded and `/strategies/validate` returns node IDs & warmup.
2. `test_comparison_backtest_aligned_dates_and_snapshot_export`: runs 2 strategies + 1 preset benchmark (`Classic 60/40` keeping quarterly rebalance while strategy uses `none`), verifies identical `effective_start_date`/`effective_end_date`, saves snapshot, fetches `/runs/{id}`, and exports CSV ledger.
3. `test_monte_carlo_and_sweep_endpoints`: runs seeded Monte Carlo + 2D Sweep (`<= 100` ok, `101` returns 422).
4. `test_csv_upload_lock_refresh_and_reset_flow`: uploads CSV, verifies `/data/refresh` preserves CSV source, then `DELETE /data/tickers/{symbol}/csv` unlocks.

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_api.py -v`
Expected: FAIL.

- [ ] **Step 3: Implement `backend/api/routes_backtest.py` and `backend/api/app.py`**

Wire alignment across all compared strategies + benchmarks + drawdown reference tickers, compute metrics/rolling/calendar/crises per item, and serve `frontend/dist` with SPA fallback when present.

- [ ] **Step 4: Run full backend test suite**

Run: `uv run pytest -v`
Expected: ALL backend tests PASS.

---

### Task 10: Frontend Scaffold, Craft Dual-Theme Tokens, AppShell & Animated KpiRibbon

**Owner:** Antigravity

**Files:**
- Create: `frontend/package.json`, `frontend/index.html`, `frontend/tsconfig.json`, `frontend/vite.config.ts`
- Create: `frontend/src/styles/tokens.css`
- Create: `frontend/src/api/types.ts`, `frontend/src/api/client.ts`
- Create: `frontend/src/components/AppShell.tsx`, `frontend/src/components/KpiRibbon.tsx`

**Interfaces:**
- Consumes: `/api/v1/*` JSON contracts from Tasks 8b–9.
- Produces: Vite + React + TS project (`echarts`, `echarts-gl`, `framer-motion`, `lucide-react`), Light-default Concept A / Dark Concept B CSS tokens (`[data-theme="light" | "dark"]`) with paper/carbon micro-grain, frosted glass & restrained dark top ambient aura, typography (`Newsreader`, `IBM Plex Sans`, `JetBrains Mono` with `tabular-nums`), typed API client, `AppShell`, and `KpiRibbon`.

- [ ] **Step 1: Scaffold Vite React TS project and install `echarts`, `echarts-gl`, `framer-motion`, and `lucide-react`**

Configure Vite `/api` proxy to `http://127.0.0.1:8000` and Google Fonts / local font fallbacks in `index.html`.

- [ ] **Step 2: Implement `tokens.css` (Spec §5.8 exact hex tokens + craft utilities), `api/types.ts`, and `api/client.ts`**

Include subtle SVG noise grain data-URI overlay for archival paper (Light) & matte carbon (Dark), frosted-glass utility (`backdrop-filter: blur(10px)`), restrained dark top radial aura, `>= 4.5:1` contrast, `2px–4px` radii, 1px specular hairlines, zero violet/purple, and `prefers-reduced-motion` support.

- [ ] **Step 3: Implement `AppShell.tsx` and `KpiRibbon.tsx`**

52px frosted-glass top bar (`FOLIO // BACKTESTER`, 4 tabs with `framer-motion` `layoutId` spring underline, strategy preset/saved selector, date inputs, Light/Dark toggle defaulting to Light, single primary `Run Backtest` CTA) + bottom `Local Cache · Offline Ready` & `alignment_notice` status bar + open hairline KPI strip with animated rolling number counters and inline SVG micro-sparklines.

- [ ] **Step 4: Verify TypeScript compilation**

Run: `cd frontend; npx tsc --noEmit`
Expected: Exit code 0.

---

### Task 11: Living Indented Block Strategy Tree Editor & Hairline Config Panel

**Owner:** Antigravity

**Files:**
- Create: `frontend/src/components/StrategyTreeEditor.tsx`
- Create: `frontend/src/components/ConfigPanel.tsx`

**Interfaces:**
- Consumes: `StrategyNode`, `BacktestConfig` (`api/types.ts`), `validateStrategy()` (`api/client.ts`), optional `hoveredDate: string | null` and `activeNodeIds: string[] | null`.
- Produces: recursive living indented block AST editor + compact hairline execution/cashflow/tax/inflation parameter editor.

- [ ] **Step 1: Implement `StrategyTreeEditor.tsx`**

Render recursive indented blocks with vertical 1px guide lines (`Asset`, `Weight` [equal/specified/inverse_vol], `If/Else` [AND/OR multi-condition], `Filter/Rank` [Top/Bottom K]). Support click-to-edit inline, add/wrap/delete child nodes, HTML5/pointer drag-and-drop sibling reordering, smooth `framer-motion` expand/collapse, inline AST validation messages keyed by node `id`, `Visual | JSON` toggle with JSON copy/paste/download/upload, AND **cross-linked highlighting** when `hoveredDate` is active (illuminating nodes in `activeNodeIds` with a luminous accent left bar + `"ACTIVE ON YYYY-MM-DD"` badge while smoothly dimming inactive branches).

- [ ] **Step 2: Implement `ConfigPanel.tsx`**

Organize compact hairline sections (no nested rounded boxes): Execution & Alignment (`next_open` vs `same_close`, `fractional` vs `integer`), Rebalance & Signal (`daily/weekly/monthly`, `min_trade_threshold`, calendar + drift band), Cashflows (`initial_capital`, Step-up DCA + multi-tier Drawdown Boost, annualized FIRE Withdrawals + CPI toggle), Dividends & Friction (0%/15%/30% tax, DRIP vs Cash Pool, slippage/commission bps), Inflation & Cash Yield (`historical_cpi` / `fixed_rate` / `none`, `zero` / `tbill`).

- [ ] **Step 3: Verify TypeScript compilation**

Run: `cd frontend; npx tsc --noEmit`
Expected: Exit code 0.

---

### Task 12: Unified Living Apache ECharts Visualizations, Audit Ledger & WorkbenchPage

**Owner:** Antigravity

**Files:**
- Create: `frontend/src/components/charts/EChartBox.tsx`
- Create: `frontend/src/components/charts/EquityDrawdownChart.tsx`
- Create: `frontend/src/components/charts/AllocationChart.tsx`
- Create: `frontend/src/components/charts/RollingCrisisView.tsx`
- Create: `frontend/src/components/LedgerTable.tsx`
- Create: `frontend/src/pages/WorkbenchPage.tsx`

**Interfaces:**
- Consumes: `BacktestRunResponse` (`api/types.ts`), theme token hook, `onHoverDate(date: string | null)`.
- Produces: theme-reactive living ECharts Canvas charts and complete `WorkbenchPage` (32% / 68% hairline split).

- [ ] **Step 1: Implement `EChartBox.tsx` and `EquityDrawdownChart.tsx`**

Use `echarts.connect` (or linked `axisPointer` grid) so Equity Curve and Underwater Drawdown share a synchronized frosted-glass crosshair tooltip (`onHoverDate` callback fired on mouseover/updateAxisPointer and cleared on globalout). Include smooth curve draw-in animation, translucent crimson historical crisis shaded bands (`markArea`: `2008 GFC`, `2020 COVID`, `2022 Bear` — click band to zoom), brass diamond `markPoint` markers (`SIGNAL_SWITCH`, `DCA_BOOST`), interactive drag-to-scrub `brush` / range selector showing a floating `"Selected Range: +X.X% CAGR"` pill, `Nominal | Real` and `Log | Linear` toggles, and benchmark dashed overlay.

- [ ] **Step 2: Implement `AllocationChart.tsx`, `RollingCrisisView.tsx`, and `LedgerTable.tsx`**

Stacked area allocation chart over time; Rolling 1Y/3Y/5Y/10Y distribution summary + Year × Month ECharts calendar heatmap + 4 Crisis Breakdown table; filterable `LedgerTable` with direct CSV/JSON export links.

- [ ] **Step 3: Assemble `WorkbenchPage.tsx` and verify TypeScript compilation**

Wire `hoveredDate` state between `EquityDrawdownChart` and `StrategyTreeEditor` (binary-searching `active_node_intervals` for O(log N) lookup). Run: `cd frontend; npx tsc --noEmit`
Expected: Exit code 0.

---

### Task 13: ComparePage, StressTestPage (Monte Carlo Fan & 3D Sweep Surface) & LibraryDataPage

**Owner:** Antigravity

**Files:**
- Create: `frontend/src/components/charts/MonteCarloChart.tsx`
- Create: `frontend/src/components/charts/SweepHeatmap.tsx`
- Create: `frontend/src/pages/ComparePage.tsx`
- Create: `frontend/src/pages/StressTestPage.tsx`
- Create: `frontend/src/pages/LibraryDataPage.tsx`
- Modify: `frontend/src/App.tsx`

**Interfaces:**
- Consumes: `api/client.ts` (`/comparison-sets`, `/backtest/run`, `/backtest/monte-carlo`, `/backtest/sweep`, `/strategies`, `/runs`, `/data/*`).
- Produces: full 4-tab application wired in `App.tsx`.

- [ ] **Step 1: Implement `ComparePage.tsx`**

Select 1–4 strategies + 1–2 benchmarks (ticker or preset), configure shared cashflow/date/tax settings, save/load `comparison_sets`, and display overlaid normalized/equity curves + side-by-side metrics table.

- [ ] **Step 2: Implement `MonteCarloChart.tsx`, `SweepHeatmap.tsx`, and `StressTestPage.tsx`**

Interactive Monte Carlo panel (simulations `100–5000`, horizon `5–40y`, block size, seed, FIRE override) rendering a layered translucent gradient P10–P90 confidence fan band with frosted-glass hover tooltip + **animated radial arc progress ring** for `FIRE Survival Rate`. Interactive 1D/2D Sweep panel inspecting AST node `id` / config parameters (`<= 100` combos check) featuring a **`2D Heatmap | 3D Surface`** toggle powered by `echarts-gl` (`surface` series with institutional slate → teal → emerald → warm gold elevation gradient and floating glass plateau optimum callout).

- [ ] **Step 3: Implement `LibraryDataPage.tsx` and wire all 4 pages in `App.tsx`**

Saved strategies (clone/rename/delete/load into Workbench), historical run snapshots (`backtest_runs`), Parquet cache inspector with `Force Refresh` & `Offline Cache Mode` toggle, and Custom CSV upload + `Reset to Yahoo Finance` (`DELETE /data/tickers/{symbol}/csv`).

- [ ] **Step 4: Verify TypeScript + Vite production build**

Run: `cd frontend; npx tsc --noEmit; npm run build`
Expected: Both exit with code 0 and produce `frontend/dist/`.

---

### Task 14: End-to-End Integration & Live Visual Verification

**Owner:** Antigravity

**Files:**
- Verify existing files (no hardcoded test shortcuts)

- [ ] **Step 1: Run complete backend pytest suite**

Run: `uv run pytest -v`
Expected: 100% PASS across all 9 test modules.

- [ ] **Step 2: Start FastAPI single-process server serving `frontend/dist` and verify in live browser**

Start `uv run uvicorn backend.api.app:create_app --factory --host 127.0.0.1 --port 8000` (with `BypassSandbox: true` if user opens browser, or verify via `browser` subagent / `curl` health check). Verify:
1. Default Light theme renders `Concept A` Editorial Paper Elevated (`#F7F5F0`, subtle paper grain, frosted-glass nav/tooltip, forest green CTA), and 1-click toggle switches cleanly to Dark `Concept B` (`#0B0D10`, brass CTA).
2. Load `SPY 200MA Trend Filter`, run backtest, verify Equity + Drawdown ECharts canvas renders crisis bands & brass event diamonds, **hover over a 2008/2020 date to confirm the left Strategy Tree dynamically highlights the active `ELSE` branch**, and verify drag-range CAGR pill.
3. Open `Compare`, `Stress Test` (verify Monte Carlo fan band + FIRE survival ring and toggle `2D Heatmap | 3D Surface` ECharts GL terrain), and `Library & Data` tabs with zero console/network errors.
4. Verify `GET /api/v1/runs/{id}/export?format=csv` downloads valid ledger CSV.
