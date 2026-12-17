# FOLIO — Long-Term Strategy Backtester

FOLIO is a local-first US equity and ETF backtesting workbench for long-horizon investors (10–30+ years). It combines a compositional strategy builder, dual-ledger portfolio accounting, DCA and FIRE simulations, block-bootstrap Monte Carlo, 2D/3D parameter sweeps, and offline Parquet + SQLite persistence behind a FastAPI API and a React dashboard.

Everything runs on your own machine: no cloud account, no external database, and no telemetry. Market data is cached locally (with a bundled FRED macro fallback), so the same strategy can be inspected, compared, stress-tested, and reproduced offline.

> Educational and research tool only. Nothing here is financial advice.

## Features

- **Compositional strategy AST** — build strategies from `Asset`, `Weight`, `If-Else`, and `Filter-Rank` nodes; combine indicator and macro operands; import/export strategy JSON; start from 7 built-in presets.
- **23 technical indicators** — SMA, EMA, RSI, Bollinger Bands, ATR, ADX/DI, Stochastic, Williams %R, CCI, VWAP, OBV, MACD family, drawdown, volatility, cumulative return, and more, with optional weekly multi-timeframe evaluation and no-lookahead weekly alignment.
- **Dual-ledger simulator** — nominal and inflation-adjusted ledgers, dividends and withholding tax, commissions/slippage/FX spread, rebalancing, DCA step-ups and drawdown boosts, withdrawals/FIRE income, and configurable execution timing.
- **Analytics** — CAGR, TWR vs XIRR, CVaR/VaR, drawdown and rolling windows, crisis breakdowns, monthly return heatmap, allocation views, and per-symbol data provenance fingerprints.
- **Compare and stress test** — multi-strategy head-to-head comparisons, Monte Carlo (paired block bootstrap), and 2D/3D parameter sweeps with async jobs, progress polling, and cancellation.
- **Workspace and library** — auto-saved browser workspace, saved custom strategies, comparison sets, run snapshots (gzipped JSON), and versioned CSV/JSON run exports.
- **Local data cache** — Parquet price history with incremental refresh and split detection, FRED macro series with bundled CSV fallback, manual CSV overrides locked against auto-refresh, and SQLite metadata.

## Quick Start

Requirements:

- Python `>= 3.12` with [`uv`](https://docs.astral.sh/uv/)
- Node.js 22+ with npm (for building or developing the frontend)

1. Install Python dependencies:
   ```powershell
   uv sync
   ```
2. Build the frontend static bundle (FastAPI serves it automatically):
   ```powershell
   cd frontend
   npm install
   npm run build
   cd ..
   ```
3. Start the app:
   ```powershell
   uv run python -m backend
   ```
   The launcher opens `http://127.0.0.1:8000` in your browser. Useful flags: `--no-browser`, `--host`, `--port`.

The first run creates `data_cache/backtester.db` and cache directories automatically. On first fetch, equities come from Yahoo Finance and macro series from FRED; if a macro fetch fails, the bundled FRED snapshot in `data_cache/bundled/` is used offline.

## How to Use FOLIO

| Tab | What it does |
| --- | --- |
| **Workbench** | Edit the strategy tree, choose benchmarks and date range, run a backtest, inspect KPIs/charts/ledger, export or import strategy JSON, save a strategy, or load a saved run snapshot. |
| **Compare** | Run up to 4 strategies and 2 benchmarks together on a shared calendar; save selected custom strategies as a comparison set. |
| **Stress Test** | Run Monte Carlo simulations and parameter sweeps, with progress polling and cancellation. |
| **Library & Data** | Browse bundled datasets, refresh market/macro data, import a CSV override for a ticker, load presets/saved strategies, and manage saved run snapshots. |

Use the **Offline / Live** button in the header to choose between cached-only runs and auto-fetching missing data. If live data is rate-limited or unavailable, switch to **Offline** and use the cached symbols.

## Project Layout

```text
backend/
  api/          FastAPI app factory, routes for data, strategies, and backtests
  data/         Yahoo/FRED/CSV providers, Parquet cache, calendar alignment
  engine/       Strategy AST, indicators, simulator, metrics, analytics,
                Monte Carlo, sweeps, risk reports
  storage/      SQLite metadata, saved runs, strategies, jobs
frontend/
  src/          React 19 + TypeScript + Vite UI
  e2e/          Playwright smoke tests
tests/          Offline backend test suite (pytest)
docs/           Data format contracts and design/plan docs
data_cache/     Runtime cache, bundled macro CSVs, SQLite DB (gitignored except bundled/)
```

## Data and Persistence

- **Runtime data is local and gitignored:** `data_cache/backtester.db`, `data_cache/meta.json`, `data_cache/runs/`, `data_cache/market/`, and `data_cache/macro/` are created on your machine. Only `data_cache/bundled/*.csv` is tracked.
- **Saved runs** store metadata in SQLite and the full result payload as a gzipped JSON file under `data_cache/runs/`; up to 50 snapshots are kept by default.
- **Data provenance:** every run records the aligned date span, macro fallback usage, and a deterministic data fingerprint so results can be checked for cache drift.
- **CSV contracts:** see [`docs/DATA_FORMATS.md`](docs/DATA_FORMATS.md) for the OHLCV CSV import format, versioned ledger CSV export, and API payload schemas.

### Resetting Local Data

To start from a clean slate, stop the server and remove the generated data (back up anything you want to keep first):

```powershell
Remove-Item data_cache\backtester.db, data_cache\meta.json -ErrorAction SilentlyContinue
Remove-Item data_cache\runs, data_cache\market, data_cache\macro -Recurse -Force -ErrorAction SilentlyContinue
```

`data_cache/bundled/` is tracked and can be kept.

## API Overview

The FastAPI backend exposes versioned JSON endpoints under `/api/v1`:

- `GET /api/v1/health` — service, cache, and preset status
- `/api/v1/data/*` — cached tickers, metadata, refresh, CSV import/reset
- `/api/v1/strategies/*` — presets, validation, custom strategy CRUD, comparison sets
- `/api/v1/backtest/run`, `/monte-carlo`, `/sweep` and async job endpoints
- `/api/v1/runs/*` — saved run snapshots and CSV/JSON exports

When `frontend/dist` exists, the server also serves the SPA and falls back to `index.html` for client-side routes. Interactive API docs are available at `/docs` when running locally.

## Verification and Development

Backend tests (offline, including OpenAPI ↔ TypeScript contract checks):

```powershell
uv run pytest -v
```

Backend lint:

```powershell
uv run ruff check backend tests
```

Frontend tests, typecheck, build, and lint:

```powershell
cd frontend
npm test
npx tsc --noEmit
npm run build
npm run lint
```

Playwright end-to-end smoke test:

```powershell
cd frontend
npx playwright test
```

Frontend dev server (Vite proxies `/api` to `127.0.0.1:8000`):

```powershell
uv run python -m backend --no-browser
# in another terminal:
cd frontend
npm run dev
```

Current local verification baseline: **240 backend tests** and **68 frontend tests** pass.

## Notes and Limitations

- This is a single-user local application: there is no login, multi-user isolation, or cloud sync. Data lives in `data_cache/` on this machine.
- Live data depends on Yahoo Finance and FRED availability; offline runs require the requested symbols to be cached or bundled. Use CSV import for custom data.
- Backtest results are deterministic for a given dataset/config; Monte Carlo and sweeps accept fixed random seeds for reproducibility.
- This project is for research and education; validate data and assumptions before making investment decisions.
