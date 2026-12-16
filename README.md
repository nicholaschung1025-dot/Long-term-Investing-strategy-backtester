# FOLIO // Long-Term Strategy Backtester

Local-first US equity & ETF long-term strategy backtester (10–30+ year horizons) with a compositional strategy AST, dual-ledger accounting, DCA & FIRE simulations, block-bootstrap Monte Carlo, 2D/3D parameter sweeps, and offline Parquet + SQLite persistence.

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

- **Backend tests (offline, including OpenAPI ↔ TypeScript contract check):**
  ```powershell
  uv run pytest -v
  ```
- **Frontend unit tests, typecheck & production build:**
  ```powershell
  cd frontend
  npm test
  npx tsc --noEmit
  npm run build
  ```
- **Frontend dev server (with `/api` proxy to `127.0.0.1:8000`):**
  ```powershell
  uv run python -m backend --no-browser
  cd frontend
  npm run dev
  ```
