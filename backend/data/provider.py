"""Data providers for equity history, FRED macro series and CSV imports.

Every equity provider normalizes into the same DataFrame contract used by the
simulator: a tz-naive ``DatetimeIndex`` named ``"Date"`` (ascending, unique)
with float columns ``Open, High, Low, Close, Adj Close, Volume, Dividends,
Stock Splits``.
"""

from __future__ import annotations

import io
from abc import ABC, abstractmethod
from pathlib import Path

import httpx
import numpy as np
import pandas as pd
import yfinance as yf

EQUITY_COLUMNS: list[str] = [
    "Open",
    "High",
    "Low",
    "Close",
    "Adj Close",
    "Volume",
    "Dividends",
    "Stock Splits",
]

_FRED_CSV_URL = "https://fred.stlouisfed.org/graph/fredgraph.csv?id={series_id}"


def _empty_equity_frame() -> pd.DataFrame:
    return pd.DataFrame(
        {col: pd.Series(dtype=float) for col in EQUITY_COLUMNS},
        index=pd.DatetimeIndex([], name="Date"),
    )


def _to_naive_datetime_index(index) -> pd.DatetimeIndex:
    idx = pd.DatetimeIndex(pd.to_datetime(list(index)))
    if idx.tz is not None:
        idx = idx.tz_localize(None)
    idx.name = "Date"
    return idx


def normalize_equity_frame(frame: pd.DataFrame | None) -> pd.DataFrame:
    """Coerce a raw equity frame into the normalized contract."""
    if frame is None or len(frame) == 0:
        return _empty_equity_frame()

    df = frame.copy()
    if "Close" not in df.columns:
        raise ValueError("Equity frame is missing a 'Close' column")

    # 確保所有股價欄位為升冪、去重、無時區 (tz-naive) 的標準契約，缺失價格補 Close、缺股利補 0
    df.index = _to_naive_datetime_index(df.index)
    df["Close"] = pd.to_numeric(df["Close"], errors="coerce")
    df = df[df["Close"].notna()]

    for col in ("Open", "High", "Low"):
        if col not in df.columns:
            df[col] = df["Close"]
        else:
            df[col] = pd.to_numeric(df[col], errors="coerce").fillna(df["Close"])

    if "Adj Close" not in df.columns:
        df["Adj Close"] = df["Close"]
    else:
        df["Adj Close"] = pd.to_numeric(df["Adj Close"], errors="coerce").fillna(df["Close"])

    for col in ("Volume", "Dividends", "Stock Splits"):
        if col not in df.columns:
            df[col] = 0.0
        else:
            df[col] = pd.to_numeric(df[col], errors="coerce").fillna(0.0)

    df = df[EQUITY_COLUMNS].astype(float)
    df = df[~df.index.duplicated(keep="last")].sort_index()
    df.index.name = "Date"
    return df


class DataProvider(ABC):
    """Abstract source of normalized equity price history."""

    @abstractmethod
    def fetch_equity_history(
        self,
        symbol: str,
        start: str | None = None,
        end: str | None = None,
    ) -> pd.DataFrame:
        """Return normalized daily history for ``symbol``."""


class YFinanceProvider(DataProvider):
    """Yahoo Finance backed provider (network)."""

    def fetch_equity_history(
        self,
        symbol: str,
        start: str | None = None,
        end: str | None = None,
    ) -> pd.DataFrame:
        ticker = yf.Ticker(symbol)
        raw = ticker.history(
            start=start or "1970-01-01",
            end=(pd.Timestamp(end) + pd.Timedelta(days=1)).strftime("%Y-%m-%d")
            if end
            else None,
            auto_adjust=False,
            actions=True,
        )
        return normalize_equity_frame(raw)


class FredProvider:
    """FRED series provider with a bundled CSV fallback.

    ``fetch_series`` returns ``(series, source_note)`` where the note starts
    with ``"fredgraph:"`` for live downloads and ``"bundled:"`` for the local
    fallback.
    """

    def __init__(
        self,
        bundled_dir: Path = Path("data_cache/bundled"),
        timeout: float = 10.0,
    ) -> None:
        self.bundled_dir = Path(bundled_dir)
        self.timeout = timeout

    def fetch_series(self, series_id: str) -> tuple[pd.Series, str]:
        # 優先向 FRED 下載最新總經 CSV；遇網路異常或離線環境自動退回 data_cache/bundled 本機備援檔
        url = _FRED_CSV_URL.format(series_id=series_id)
        try:
            response = httpx.get(url, timeout=self.timeout)
            response.raise_for_status()
            series = self._parse_csv(series_id, response.text)
            if series.empty:
                raise ValueError(f"FRED returned an empty series for {series_id}")
            return series, f"fredgraph:{series_id}"
        except (httpx.HTTPError, httpx.InvalidURL, ValueError, KeyError, OSError):
            return self._fetch_bundled(series_id)

    def _fetch_bundled(self, series_id: str) -> tuple[pd.Series, str]:
        path = self.bundled_dir / f"{series_id}.csv"
        if not path.exists():
            raise FileNotFoundError(
                f"FRED series {series_id} is unavailable online and no bundled CSV was found at {path}"
            )
        series = self._parse_csv(series_id, path.read_text(encoding="utf-8-sig"))
        if series.empty:
            raise ValueError(f"Bundled FRED series {series_id} at {path} is empty")
        return series, f"bundled:{path}"

    @staticmethod
    def _parse_csv(series_id: str, text: str) -> pd.Series:
        text = text.lstrip("\ufeff")
        try:
            df = pd.read_csv(io.StringIO(text))
        except pd.errors.EmptyDataError as exc:
            raise ValueError(f"FRED CSV for {series_id} is empty") from exc
        if df.empty or len(df.columns) < 2:
            raise ValueError(f"FRED CSV for {series_id} has no usable columns")

        lower = {str(col).strip().lower(): col for col in df.columns}
        date_col = lower.get("observation_date") or lower.get("date") or df.columns[0]

        value_col = lower.get(str(series_id).strip().lower())
        if value_col is None:
            value_col = lower.get("value")
        if value_col is None:
            candidates = [col for col in df.columns if col != date_col]
            if not candidates:
                raise ValueError(f"FRED CSV for {series_id} has no value column")
            value_col = candidates[0]

        dates = pd.to_datetime(df[date_col], errors="coerce")
        values = pd.to_numeric(df[value_col], errors="coerce")
        series = pd.Series(
            values.to_numpy(dtype=float),
            index=pd.DatetimeIndex(dates),
            name=series_id,
        )
        series = series[series.index.notna()]
        series = series.dropna().astype(float).sort_index()
        return series[~series.index.duplicated(keep="last")]


class CsvImportProvider:
    """Parse user supplied CSV files into the normalized equity contract."""

    def parse_csv(self, content: bytes | str) -> pd.DataFrame:
        if isinstance(content, (bytes, bytearray)):
            text = bytes(content).decode("utf-8-sig")
        else:
            text = str(content)
        text = text.lstrip("\ufeff")

        try:
            raw = pd.read_csv(io.StringIO(text), keep_default_na=False)
        except pd.errors.EmptyDataError as exc:
            raise ValueError("CSV content is empty") from exc
        if raw.empty:
            raise ValueError("CSV content is empty")

        lower = {str(col).strip().lower(): col for col in raw.columns}
        if "date" not in lower:
            raise ValueError("CSV is missing the required 'Date' column")
        if "close" not in lower:
            raise ValueError("CSV is missing the required 'Close' column")

        def numeric(
            names: tuple[str, ...], *, reject_invalid: bool = False
        ) -> pd.Series | None:
            for name in names:
                if name in lower:
                    column = raw[lower[name]]
                    converted = pd.to_numeric(column, errors="coerce")
                    if reject_invalid:
                        text = column.astype(str).str.strip()
                        invalid = (text != "") & ~np.isfinite(converted.astype(float))
                        if invalid.any():
                            raise ValueError(
                                f"CSV column '{name}' contains non-numeric values"
                            )
                    return converted
            return None

        close = numeric(("close",))
        assert close is not None
        dates = pd.to_datetime(raw[lower["date"]], errors="coerce")
        open_ = numeric(("open",), reject_invalid=True)
        high = numeric(("high",), reject_invalid=True)
        low = numeric(("low",), reject_invalid=True)
        adj = numeric(
            ("adj close", "adj_close", "adjusted close"), reject_invalid=True
        )
        volume = numeric(("volume",), reject_invalid=True)
        dividends = numeric(("dividends", "dividend"), reject_invalid=True)
        splits = numeric(
            ("stock splits", "splits", "split"), reject_invalid=True
        )

        length = len(raw)
        nan = pd.Series(np.full(length, np.nan), dtype=float)
        frame = pd.DataFrame(
            {
                "Date": dates,
                "Open": open_ if open_ is not None else close,
                "High": high if high is not None else close,
                "Low": low if low is not None else close,
                "Close": close,
                "Adj Close": adj if adj is not None else nan,
                "Volume": volume if volume is not None else nan,
                "Dividends": dividends if dividends is not None else nan,
                "Stock Splits": splits if splits is not None else nan,
            }
        )
        frame = frame.dropna(subset=["Date", "Close"])
        if frame.empty:
            raise ValueError("CSV contains no usable Date/Close rows")
        close_values = frame["Close"].to_numpy(dtype=float)
        if not np.isfinite(close_values).all() or (close_values <= 0.0).any():
            raise ValueError("CSV Close prices must be finite and positive")

        frame = frame.set_index("Date")
        frame.index = _to_naive_datetime_index(frame.index)
        frame = frame[~frame.index.duplicated(keep="last")].sort_index()

        for col in ("Open", "High", "Low"):
            frame[col] = frame[col].fillna(frame["Close"])
        for col in ("Volume", "Dividends", "Stock Splits"):
            frame[col] = frame[col].fillna(0.0)

        # 若匯入 CSV 未提供 Adj Close，以收盤價、現金股利與拆股比例由後往前反推總報酬還原價
        if frame["Adj Close"].isna().all():
            frame["Adj Close"] = self._reconstruct_adj_close(frame)
        else:
            frame["Adj Close"] = frame["Adj Close"].fillna(frame["Close"])

        frame = frame[EQUITY_COLUMNS].astype(float)
        frame.index.name = "Date"
        return frame

    @staticmethod
    def _reconstruct_adj_close(frame: pd.DataFrame) -> pd.Series:
        """Backward total-return ``Adj Close`` from Close / Dividends / Splits."""
        if frame.empty:
            return pd.Series(dtype=float, index=frame.index)

        close = frame["Close"].to_numpy(dtype=float)
        dividends = frame["Dividends"].fillna(0.0).to_numpy(dtype=float)
        splits = frame["Stock Splits"].fillna(0.0).to_numpy(dtype=float)

        adj = np.empty(len(close), dtype=float)
        adj[-1] = close[-1]
        for i in range(len(close) - 2, -1, -1):
            prev_close = close[i]
            if prev_close <= 0 or not np.isfinite(prev_close):
                adj[i] = adj[i + 1]
                continue
            dividend_at = dividends[i + 1]
            if not np.isfinite(dividend_at):
                dividend_at = 0.0
            split_at = splits[i + 1]
            split_factor = split_at if np.isfinite(split_at) and split_at > 0 else 1.0
            next_close = close[i + 1]
            denominator = next_close + dividend_at
            if (
                next_close <= 0
                or not np.isfinite(next_close)
                or denominator <= 0
                or not np.isfinite(denominator)
            ):
                adj[i] = adj[i + 1]
                continue
            # total-return ratio for the i-to-i+1 holding period, then undo any split at i+1.
            adj[i] = adj[i + 1] * (prev_close / denominator) / split_factor
        return pd.Series(adj, index=frame.index, name="Adj Close")
