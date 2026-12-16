"""One-command launcher: ``uv run python -m backend``."""
# 一鍵啟動入口：可從任意目錄以 `uv run python -m backend` 啟動 FastAPI 與前端 SPA

from __future__ import annotations

import argparse
import threading
import webbrowser

import uvicorn


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Run FOLIO Long-Term Strategy Backtester server")
    parser.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8000, help="Bind port (default: 8000)")
    parser.add_argument(
        "--no-browser",
        action="store_true",
        help="Do not automatically open the browser tab",
    )
    args = parser.parse_args(argv)

    # 若未指定 --no-browser，延遲 1.2 秒自動開啟瀏覽器避免 server 尚未就緒
    url = f"http://{args.host}:{args.port}"
    if not args.no_browser:
        threading.Timer(1.2, lambda: webbrowser.open(url)).start()

    # 使用 factory 模式啟動 Uvicorn，確保 app 正確初始化 SQLite 與快取目錄
    uvicorn.run(
        "backend.api.app:create_app",
        factory=True,
        host=args.host,
        port=args.port,
    )


if __name__ == "__main__":
    main()
