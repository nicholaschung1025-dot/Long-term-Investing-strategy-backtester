# FOLIO // Long-Term Strategy Backtester

Local-first US equity & ETF long-term strategy backtester (10–30+ year horizons) with a compositional strategy AST, dual-ledger accounting, DCA & FIRE simulations, block-bootstrap Monte Carlo, 2D/3D parameter sweeps, and offline Parquet + SQLite persistence.

## Features

- **23 technical indicators** (SMA/EMA, RSI, Bollinger, ATR/ADX/DI, Stochastic, Williams %R, CCI, VWAP, OBV, MACD family, drawdown, volatility, cumulative return) with **weekly MTF** (multi-timeframe) evaluation and zero-lookahead weekly bar alignment.
- **Compositional strategy AST** — Asset / Weight / If-Else / Filter-Rank nodes with macro (FRED) & indicator operands, JSON import/export, and built-in presets.
- **Monthly return heatmap** and rich analytics (CAGR, TWR vs XIRR, CVaR, drawdown, rolling windows).
- **Parallel parameter Sweep + async Monte Carlo jobs** with SQLite persistence, server-side cancel, and progress polling.
- **Workspace auto-save** in the browser plus strategy library CRUD.
- **Data provenance fingerprint** — every backtest snapshots the exact market data hash used.
- **Offline-first caching**: Parquet price cache + bundled FRED macro fallback.

## Prerequisites

- Python `>= 3.12` + [`uv`](https://docs.astral.sh/uv/)
- Node.js `>= 20` (for building or developing the frontend)

## Quick Start

1. Install Python dependencies:
   ```powershell
   uv sync
   ```
2. Build the frontend static bundle (served automatically by FastAPI):
   ```powershell
   cd frontend
   npm install
   npm run build
   cd ..
   ```
3. Launch the app from any directory:
   ```powershell
   uv run --directory "d:\Long term backtester" python -m backend
   ```
   Pass `--no-browser`, `--host`, or `--port` if needed.

## Verification & Development

- **Backend tests (offline, including OpenAPI ↔ TypeScript contract check)** — 126 tests:
  ```powershell
  uv run pytest -v
  ```
- **Backend lint:**
  ```powershell
  uv run ruff check backend tests
  ```
- **Frontend unit tests (Vitest)** — 25 tests across 3 files, typecheck & production build:
  ```powershell
  cd frontend
  npm test
  npx tsc --noEmit
  npm run build
  ```
- **Frontend lint (ESLint + react-hooks):**
  ```powershell
  cd frontend
  npx eslint .
  ```
- **Playwright E2E smoke test** (via `@playwright/test`):
  ```powershell
  cd frontend
  npx playwright test
  ```
- **Frontend dev server (with `/api` proxy to `127.0.0.1:8000`):**
  ```powershell
  uv run python -m backend --no-browser
  cd frontend
  npm run dev
  ```
