"""Indicator computation and caching for the strategy engine."""

from __future__ import annotations

import math
import threading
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
    daily_rates = rates.shift(1).fillna(0.0)
    factors = (1.0 + daily_rates.clip(lower=0.0)) ** (1.0 / TRADING_DAYS)
    factors.iloc[0] = 1.0
    return factors.cumprod().rename(CASH_SYMBOL)


def compute_adjusted_ohlc(frame: pd.DataFrame) -> pd.DataFrame:
    """Scale OHLC by Adj Close / Close without mutating the caller's frame."""
    result = frame.copy()
    if "Adj Close" not in result.columns or "Close" not in result.columns:
        return result

    close = pd.to_numeric(result["Close"], errors="coerce").astype(float)
    adj_close = pd.to_numeric(result["Adj Close"], errors="coerce").astype(float)
    valid = np.isfinite(close) & np.isfinite(adj_close) & (close > 0.0)
    ratio = pd.Series(1.0, index=result.index, dtype=float)
    ratio.loc[valid] = adj_close.loc[valid] / close.loc[valid]
    for column in ("Open", "High", "Low", "Close"):
        if column in result.columns:
            result[column] = (
                pd.to_numeric(result[column], errors="coerce").astype(float) * ratio
            )
    return result


def _safe_div(numerator: pd.Series, denominator: pd.Series, fill: float) -> pd.Series:
    """Divide where denominator is non-zero; keep NaNs for warmup rows."""
    result = numerator / denominator.replace(0.0, np.nan)
    return result.mask(denominator == 0.0, fill)


def _wilder(series: pd.Series, n: int) -> pd.Series:
    return series.ewm(alpha=1.0 / n, adjust=False, min_periods=n).mean()


def _prepare_ohlcv(
    prices: pd.Series, ohlcv: pd.DataFrame | None
) -> tuple[pd.Series, pd.Series, pd.Series, pd.Series]:
    index = prices.index
    if ohlcv is None:
        return prices, prices, prices, pd.Series(0.0, index=index, dtype=float)

    frame = ohlcv.copy()
    if not frame.index.equals(index):
        frame = frame.reindex(index)
    if "Adj Close" in frame.columns and "Close" in frame.columns:
        frame = compute_adjusted_ohlc(frame)

    def column(name: str, fallback: pd.Series) -> pd.Series:
        if name in frame.columns:
            return pd.to_numeric(frame[name], errors="coerce").astype(float).fillna(
                fallback
            )
        return fallback.astype(float)

    close = column("Close", prices)
    high = column("High", close)
    low = column("Low", close)
    volume = column("Volume", pd.Series(0.0, index=index, dtype=float)).fillna(0.0)
    return close, high, low, volume


def _true_range(high: pd.Series, low: pd.Series, close: pd.Series) -> pd.Series:
    prev_close = close.shift(1)
    return pd.concat(
        [
            (high - low).abs(),
            (high - prev_close).abs(),
            (low - prev_close).abs(),
        ],
        axis=1,
    ).max(axis=1)


def _macd_parts(prices: pd.Series) -> tuple[pd.Series, pd.Series, pd.Series]:
    fast = prices.ewm(span=12, adjust=False).mean()
    slow = prices.ewm(span=26, adjust=False).mean()
    macd = fast - slow
    signal = macd.ewm(span=9, adjust=False).mean()
    return macd, signal, macd - signal


def _compute_indicator_daily(
    adj_close: pd.Series,
    indicator: str,
    window: int | None,
    effective_start_idx: int = 0,
    ohlcv: pd.DataFrame | None = None,
    annualization_periods: int = TRADING_DAYS,
) -> pd.Series:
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
            annualization_periods
        )

    if indicator in ("bb_mid", "bb_upper", "bb_lower"):
        n = window or 20
        mid = prices.rolling(n, min_periods=n).mean()
        if indicator == "bb_mid":
            return mid
        std = prices.rolling(n, min_periods=n).std(ddof=0)
        return mid + 2.0 * std if indicator == "bb_upper" else mid - 2.0 * std

    if indicator in ("macd", "macd_signal", "macd_hist"):
        macd, signal, hist = _macd_parts(prices)
        if indicator == "macd":
            return macd
        if indicator == "macd_signal":
            return signal
        return hist

    close, high, low, volume = _prepare_ohlcv(prices, ohlcv)

    if indicator == "atr":
        n = window or 14
        return _wilder(_true_range(high, low, close), n)

    if indicator in ("adx", "plus_di", "minus_di"):
        n = window or 14
        tr = _true_range(high, low, close)
        avg_tr = _wilder(tr, n)
        up_move = high.diff()
        down_move = -low.diff()
        plus_dm = up_move.where((up_move > down_move) & (up_move > 0.0), 0.0)
        minus_dm = down_move.where((down_move > up_move) & (down_move > 0.0), 0.0)
        plus_di = _safe_div(100.0 * _wilder(plus_dm, n), avg_tr, 0.0)
        minus_di = _safe_div(100.0 * _wilder(minus_dm, n), avg_tr, 0.0)
        if indicator == "plus_di":
            return plus_di
        if indicator == "minus_di":
            return minus_di
        di_sum = plus_di + minus_di
        dx = _safe_div(100.0 * (plus_di - minus_di).abs(), di_sum, 0.0)
        return _wilder(dx, n)

    if indicator in ("stoch_k", "stoch_d"):
        n = window or 14
        low_n = low.rolling(n, min_periods=n).min()
        high_n = high.rolling(n, min_periods=n).max()
        k = _safe_div(100.0 * (close - low_n), high_n - low_n, 50.0)
        if indicator == "stoch_k":
            return k
        return k.rolling(3, min_periods=3).mean()

    if indicator == "willr":
        n = window or 14
        low_n = low.rolling(n, min_periods=n).min()
        high_n = high.rolling(n, min_periods=n).max()
        return _safe_div(-100.0 * (high_n - close), high_n - low_n, -50.0)

    if indicator == "cci":
        n = window or 20
        typical = (high + low + close) / 3.0
        mean = typical.rolling(n, min_periods=n).mean()
        mad = typical.rolling(n, min_periods=n).apply(
            lambda values: np.mean(np.abs(values - values.mean())), raw=True
        )
        return _safe_div(typical - mean, 0.015 * mad, 0.0)

    if indicator == "vwap":
        typical = (high + low + close) / 3.0
        vol = volume.fillna(0.0)
        if window is not None:
            pv_sum = (typical * vol).rolling(window, min_periods=window).sum()
            v_sum = vol.rolling(window, min_periods=window).sum()
            result = _safe_div(pv_sum, v_sum, 0.0)
            return result.where(v_sum != 0.0, typical)

        result = pd.Series(np.nan, index=prices.index, dtype=float)
        start = min(max(effective_start_idx, 0), len(prices.index))
        if start < len(prices.index):
            sub_pv = (typical.iloc[start:] * vol.iloc[start:]).cumsum()
            sub_vol = vol.iloc[start:].cumsum()
            sub_vwap = _safe_div(sub_pv, sub_vol, 0.0)
            result.iloc[start:] = sub_vwap.where(sub_vol > 0.0, typical.iloc[start:])
        return result

    if indicator == "obv":
        direction = pd.Series(
            np.sign(close.diff().to_numpy(dtype=float)), index=prices.index, dtype=float
        ).fillna(0.0)
        return (direction * volume.fillna(0.0)).cumsum()

    raise ValueError(f"Unknown indicator: {indicator}")


def _weekly_ohlcv(
    frame: pd.DataFrame, periods: pd.PeriodIndex, last_dates: pd.Series
) -> pd.DataFrame:
    aggregations: dict[str, str] = {}
    for column in frame.columns:
        name = str(column).lower()
        if name == "open":
            aggregations[column] = "first"
        elif name == "high":
            aggregations[column] = "max"
        elif name == "low":
            aggregations[column] = "min"
        elif name == "volume":
            aggregations[column] = "sum"
        else:
            aggregations[column] = "last"
    weekly = frame.groupby(periods).agg(aggregations)
    weekly.index = pd.DatetimeIndex(last_dates.reindex(weekly.index).to_numpy())
    return weekly


def _resample_weekly_to_daily(
    adj_close: pd.Series,
    indicator: str,
    window: int | None,
    effective_start_idx: int = 0,
    ohlcv: pd.DataFrame | None = None,
) -> pd.Series:
    """Compute an indicator on completed weekly bars, exposed without lookahead.

    Each weekly bar is timestamped at the week's last actual trading date, so
    Mon-Thu only see the prior completed week while Friday (or a holiday week's
    last session) sees the newly completed week.
    """
    prices = adj_close.astype(float)
    daily_index = pd.DatetimeIndex(prices.index)
    if daily_index.empty:
        return pd.Series(dtype=float, index=prices.index)

    periods = daily_index.to_period("W-FRI")
    daily_dates = pd.Series(daily_index, index=daily_index)
    last_dates = daily_dates.groupby(periods).max()
    weekly_prices = prices.groupby(periods).last()
    weekly_prices.index = pd.DatetimeIndex(
        last_dates.reindex(weekly_prices.index).to_numpy()
    )

    weekly_ohlcv: pd.DataFrame | None = None
    if ohlcv is not None:
        frame = ohlcv.copy()
        if not frame.index.equals(daily_index):
            frame = frame.reindex(daily_index)
        if "Adj Close" in frame.columns and "Close" in frame.columns:
            frame = compute_adjusted_ohlc(frame)
        weekly_ohlcv = _weekly_ohlcv(frame, periods, last_dates)

    weekly_start = 0
    if effective_start_idx > 0 and len(weekly_prices) > 0:
        start_date = daily_index[min(effective_start_idx, len(daily_index) - 1)]
        weekly_start = int((weekly_prices.index < start_date).sum())

    weekly_result = _compute_indicator_daily(
        weekly_prices, indicator, window, weekly_start, weekly_ohlcv, annualization_periods=52
    )
    result = weekly_result.reindex(daily_index, method="ffill")
    if indicator in ("drawdown", "vwap") and window is None:
        first_valid = weekly_result.first_valid_index()
        start_date = daily_index[min(max(effective_start_idx, 0), len(daily_index) - 1)]
        if first_valid is None:
            end_date = daily_index[-1]
        else:
            end_date = pd.Timestamp(first_valid) - pd.Timedelta(days=1)
        mask = (daily_index >= start_date) & (daily_index <= end_date)
        if mask.any():
            if indicator == "drawdown":
                result.loc[mask] = 0.0
            else:
                result.loc[mask] = prices.reindex(daily_index).loc[mask]
    return result


def compute_indicator(
    adj_close: pd.Series,
    indicator: str,
    window: int | None,
    effective_start_idx: int = 0,
    ohlcv: pd.DataFrame | None = None,
    timeframe: str = "daily",
) -> pd.Series:
    """Compute a single indicator series over an adjusted close series."""
    if timeframe == "weekly":
        return _resample_weekly_to_daily(
            adj_close, indicator, window, effective_start_idx, ohlcv
        )
    return _compute_indicator_daily(
        adj_close, indicator, window, effective_start_idx, ohlcv
    )


class IndicatorCache:
    """Memoizes indicator series per ``(symbol, indicator, window, timeframe)``."""

    def __init__(
        self,
        adj_close_map: dict[str, pd.Series],
        effective_start_idx: int = 0,
        ohlcv_map: dict[str, pd.DataFrame] | None = None,
    ) -> None:
        self._adj_close_map = adj_close_map
        self._effective_start_idx = effective_start_idx
        self._ohlcv_map = ohlcv_map or {}
        self._series_cache: dict[tuple[str, str, int | None, str], pd.Series] = {}
        self._array_cache: dict[tuple[str, str, int | None, str], np.ndarray] = {}
        self._adj_close_arrays: dict[str, np.ndarray] = {
            sym: s.to_numpy(dtype=float) for sym, s in adj_close_map.items()
        }
        self._returns_cache: dict[str, np.ndarray] = {}
        self._lock = threading.RLock()

    def get(
        self,
        symbol: str,
        indicator: str,
        window: int | None,
        timeframe: str = "daily",
    ) -> pd.Series:
        key = (symbol, indicator, window, timeframe)
        with self._lock:
            cached = self._series_cache.get(key)
            if cached is None:
                cached = compute_indicator(
                    self._adj_close_map[symbol],
                    indicator,
                    window,
                    self._effective_start_idx,
                    ohlcv=self._ohlcv_map.get(symbol),
                    timeframe=timeframe,
                )
                self._series_cache[key] = cached
                self._array_cache[key] = cached.to_numpy(dtype=float)
            return cached

    def get_value(
        self,
        symbol: str,
        indicator: str,
        window: int | None,
        idx: int,
        timeframe: str = "daily",
    ) -> float:
        # 嚴格拒絕 NaN 指標值，避免 warmup 不足時無聲退化
        key = (symbol, indicator, window, timeframe)
        with self._lock:
            arr = self._array_cache.get(key)
            if arr is None:
                self.get(symbol, indicator, window, timeframe)
                arr = self._array_cache[key]
            value = float(arr[idx])
            if not math.isfinite(value):
                if (
                    math.isnan(value)
                    and window is None
                    and self._effective_start_idx > 0
                    and idx == self._effective_start_idx - 1
                ):
                    if indicator == "drawdown":
                        return 0.0
                    if indicator == "vwap":
                        prior = float(self._adj_close_arrays[symbol][idx])
                        if math.isfinite(prior):
                            return prior
                raise ValueError(
                    f"{indicator}(window={window}) for {symbol} is NaN at index {idx} "
                    "(insufficient warmup)"
                )
            return value
