"""Indicator computation and caching for the strategy engine."""

from __future__ import annotations

import math
from typing import Literal

import numpy as np
import pandas as pd

CASH_SYMBOL = "CASH"
TRADING_DAYS = 252.0


def build_cash_adj_close(
    dates: pd.DatetimeIndex,
    cash_yield_mode: Literal["zero", "tbill"],
    tbill_annual_rates: pd.Series | None,
) -> pd.Series:
    """Synthetic CASH price series: flat 1.0 or a daily-compounded T-bill index."""
    index = pd.DatetimeIndex(dates)
    if cash_yield_mode == "zero" or tbill_annual_rates is None or index.empty:
        return pd.Series(1.0, index=index, dtype=float, name=CASH_SYMBOL)

    rates = tbill_annual_rates.reindex(index).ffill().bfill().fillna(0.0)
    factors = (1.0 + rates.clip(lower=0.0)) ** (1.0 / TRADING_DAYS)
    factors.iloc[0] = 1.0
    return factors.cumprod().rename(CASH_SYMBOL)


def compute_indicator(
    adj_close: pd.Series,
    indicator: str,
    window: int | None,
    effective_start_idx: int = 0,
) -> pd.Series:
    """Compute a single indicator series over an adjusted close series."""
    prices = adj_close.astype(float)

    if indicator == "price":
        return prices

    if indicator == "sma":
        return prices.rolling(window=window, min_periods=window).mean()

    if indicator == "ema":
        return prices.ewm(span=window, adjust=False, min_periods=window).mean()

    if indicator == "cum_return":
        return prices / prices.shift(window) - 1.0

    # 依 Wilder 指數平滑法（alpha = 1/n）計算 RSI，並處理漲跌為零的極端邊界
    if indicator == "rsi":
        n = window or 14
        delta = prices.diff()
        gain = delta.clip(lower=0.0)
        loss = (-delta).clip(lower=0.0)
        avg_gain = gain.iloc[1:].ewm(alpha=1.0 / n, adjust=False, min_periods=n).mean()
        avg_loss = loss.iloc[1:].ewm(alpha=1.0 / n, adjust=False, min_periods=n).mean()
        avg_gain = avg_gain.reindex(prices.index)
        avg_loss = avg_loss.reindex(prices.index)

        rsi = 100.0 - 100.0 / (1.0 + avg_gain / avg_loss)
        rsi = rsi.mask((avg_loss == 0.0) & (avg_gain > 0.0), 100.0)
        return rsi.mask((avg_loss == 0.0) & (avg_gain == 0.0), 50.0)

    # 未指定 rolling window 時，固定以 effective_start_idx 之後的區間峰值起算（不跨 warmup 期偷看高點）
    if indicator == "drawdown":
        if window is not None:
            peak = prices.rolling(window=window, min_periods=1).max()
            return prices / peak - 1.0

        result = pd.Series(np.nan, index=prices.index, dtype=float)
        sub = prices.iloc[effective_start_idx:]
        result.iloc[effective_start_idx:] = sub / sub.expanding(min_periods=1).max() - 1.0
        return result

    if indicator == "volatility":
        returns = prices.pct_change()
        return returns.rolling(window=window, min_periods=window).std(ddof=1) * math.sqrt(
            TRADING_DAYS
        )

    raise ValueError(f"Unknown indicator: {indicator}")


class IndicatorCache:
    """Memoizes indicator series per ``(symbol, indicator, window)``."""

    def __init__(self, adj_close_map: dict[str, pd.Series], effective_start_idx: int = 0) -> None:
        self._adj_close_map = adj_close_map
        self._effective_start_idx = effective_start_idx
        self._series_cache: dict[tuple[str, str, int | None], pd.Series] = {}

    def get(self, symbol: str, indicator: str, window: int | None) -> pd.Series:
        key = (symbol, indicator, window)
        cached = self._series_cache.get(key)
        if cached is None:
            cached = compute_indicator(
                self._adj_close_map[symbol], indicator, window, self._effective_start_idx
            )
            self._series_cache[key] = cached
        return cached

    def get_value(
        self, symbol: str, indicator: str, window: int | None, idx: int
    ) -> float:
        # 嚴格拒絕 NaN 指標值，避免 warmup 不足時無聲退化
        value = float(self.get(symbol, indicator, window).iloc[idx])
        if math.isnan(value):
            raise ValueError(
                f"{indicator}(window={window}) for {symbol} is NaN at index {idx} "
                "(insufficient warmup)"
            )
        return value
