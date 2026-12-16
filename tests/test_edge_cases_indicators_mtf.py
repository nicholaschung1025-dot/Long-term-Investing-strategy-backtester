from __future__ import annotations

import math

import numpy as np
import pandas as pd
import pytest
from pydantic import ValidationError

from backend.engine.ast import (
    Condition,
    ConstantOperand,
    IndicatorOperand,
    validate_strategy_tree,
)
from backend.engine.indicators import (
    IndicatorCache,
    compute_adjusted_ohlc,
    compute_indicator,
)

NEW_INDICATORS = [
    "bb_upper",
    "bb_mid",
    "bb_lower",
    "atr",
    "adx",
    "plus_di",
    "minus_di",
    "stoch_k",
    "stoch_d",
    "willr",
    "cci",
    "vwap",
    "obv",
    "macd",
    "macd_signal",
    "macd_hist",
]

OHLCV_INDICATORS = [
    "atr",
    "adx",
    "plus_di",
    "minus_di",
    "stoch_k",
    "stoch_d",
    "willr",
    "cci",
    "vwap",
    "obv",
]

WEEKLY_SHORT_INDICATORS = [
    "sma",
    "ema",
    "rsi",
    "drawdown",
    "bb_upper",
    "atr",
    "macd",
]

WEEKLY_DATES = pd.DatetimeIndex(
    [
        "2024-01-02",
        "2024-01-03",
        "2024-01-04",
        "2024-01-05",
        "2024-01-08",
        "2024-01-09",
        "2024-01-10",
        "2024-01-11",
        "2024-01-16",
        "2024-01-22",
        "2024-01-23",
        "2024-01-24",
        "2024-01-25",
        "2024-01-26",
    ]
)


def _frame_from_close(dates: pd.DatetimeIndex, close: object) -> pd.DataFrame:
    close_values = np.asarray(close, dtype=float)
    return pd.DataFrame(
        {
            "Open": close_values - 0.5,
            "High": close_values + 1.0,
            "Low": close_values - 1.0,
            "Close": close_values,
            "Volume": np.full(len(close_values), 1000.0),
        },
        index=dates,
    )


def _ohlcv_frame(dates: pd.DatetimeIndex, mode: str) -> pd.DataFrame:
    if mode == "flat":
        values = np.full(len(dates), 100.0)
        return pd.DataFrame(
            {
                "Open": values,
                "High": values,
                "Low": values,
                "Close": values,
                "Volume": np.zeros(len(dates)),
            },
            index=dates,
        )

    direction = 1.0 if mode == "rising" else -1.0
    close = 100.0 + direction * np.arange(1, len(dates) + 1, dtype=float)
    return pd.DataFrame(
        {
            "Open": close - direction * 0.5,
            "High": close + 1.0,
            "Low": close - 1.0,
            "Close": close,
            "Volume": np.full(len(dates), 1000.0),
        },
        index=dates,
    )


@pytest.mark.parametrize("n_bars", [1, 2])
@pytest.mark.parametrize("indicator", NEW_INDICATORS)
def test_new_indicators_short_histories_no_exception_or_inf(
    indicator: str, n_bars: int
) -> None:
    dates = pd.bdate_range("2024-01-02", periods=n_bars)
    frame = _ohlcv_frame(dates, "rising")

    result = compute_indicator(frame["Close"], indicator, None, ohlcv=frame)

    values = result.to_numpy(dtype=float)
    assert len(result) == n_bars
    assert not np.isinf(values).any()


@pytest.mark.parametrize("indicator", NEW_INDICATORS)
def test_new_indicators_window_one_no_zero_division_or_inf(indicator: str) -> None:
    dates = pd.bdate_range("2024-01-02", periods=30)
    frame = _ohlcv_frame(dates, "rising")

    result = compute_indicator(frame["Close"], indicator, 1, ohlcv=frame)

    values = result.to_numpy(dtype=float)
    assert len(result) == len(dates)
    assert not np.isinf(values).any()


@pytest.mark.parametrize("mode", ["flat", "rising", "falling"])
def test_new_indicators_flat_and_monotonic_bounds(mode: str) -> None:
    dates = pd.bdate_range("2024-01-02", periods=60)
    frame = _ohlcv_frame(dates, mode)
    prices = frame["Close"]

    results = {
        indicator: compute_indicator(prices, indicator, None, ohlcv=frame)
        for indicator in NEW_INDICATORS
    }

    for indicator, series in results.items():
        values = series.to_numpy(dtype=float)
        assert len(series) == len(dates)
        assert not np.isinf(values).any(), indicator
        assert math.isfinite(float(series.iloc[-1])), indicator

    for indicator in ("stoch_k", "stoch_d"):
        finite = results[indicator].dropna()
        assert ((finite >= 0.0) & (finite <= 100.0)).all(), indicator

    willr = results["willr"].dropna()
    assert ((willr >= -100.0) & (willr <= 0.0)).all()

    upper = results["bb_upper"]
    mid = results["bb_mid"]
    lower = results["bb_lower"]
    valid = upper.notna() & mid.notna() & lower.notna()
    assert (upper[valid] >= mid[valid]).all()
    assert (mid[valid] >= lower[valid]).all()

    atr = results["atr"].dropna()
    assert (atr >= 0.0).all()


@pytest.mark.parametrize("indicator", OHLCV_INDICATORS)
def test_ohlcv_none_fallback_is_finite(indicator: str) -> None:
    dates = pd.bdate_range("2024-01-02", periods=40)
    prices = pd.Series(np.linspace(100.0, 140.0, len(dates)), index=dates, dtype=float)

    result = compute_indicator(prices, indicator, None, ohlcv=None)

    values = result.to_numpy(dtype=float)
    assert len(result) == len(dates)
    assert not np.isinf(values).any()
    assert math.isfinite(float(result.iloc[-1]))


@pytest.mark.parametrize("last_day", ["2024-01-11", "2024-01-16"])
@pytest.mark.parametrize(
    ("indicator", "window"),
    [("price", None), ("sma", 1), ("macd", None), ("atr", 1)],
)
def test_weekly_holiday_weeks_no_lookahead(
    last_day: str, indicator: str, window: int | None
) -> None:
    close = 100.0 + np.arange(len(WEEKLY_DATES), dtype=float)
    frame = _frame_from_close(WEEKLY_DATES, close)
    mutated = frame.copy()
    mutated.loc[last_day, ["Open", "High", "Low", "Close"]] = [
        1000.0,
        1500.0,
        500.0,
        1200.0,
    ]
    mutated.loc[last_day, "Volume"] = 999_999.0

    base = compute_indicator(
        frame["Close"], indicator, window, ohlcv=frame, timeframe="weekly"
    )
    changed = compute_indicator(
        mutated["Close"], indicator, window, ohlcv=mutated, timeframe="weekly"
    )

    assert len(base) == len(WEEKLY_DATES)
    assert not np.isinf(base.to_numpy(dtype=float)).any()
    assert not np.isinf(changed.to_numpy(dtype=float)).any()

    cutoff = pd.Timestamp(last_day)
    np.testing.assert_allclose(
        base.loc[base.index < cutoff].to_numpy(dtype=float),
        changed.loc[changed.index < cutoff].to_numpy(dtype=float),
        rtol=1e-12,
        atol=1e-12,
        equal_nan=True,
    )
    assert base.loc[cutoff] != changed.loc[cutoff]


@pytest.mark.parametrize("n_bars", [1, 2])
@pytest.mark.parametrize("indicator", WEEKLY_SHORT_INDICATORS)
def test_weekly_short_histories_do_not_crash(indicator: str, n_bars: int) -> None:
    dates = pd.DatetimeIndex(["2024-01-04", "2024-01-09"][:n_bars])
    prices = pd.Series([100.0, 105.0][:n_bars], index=dates, dtype=float)
    frame = _frame_from_close(dates, prices)

    result = compute_indicator(
        prices, indicator, window=1, ohlcv=frame, timeframe="weekly"
    )

    values = result.to_numpy(dtype=float)
    assert len(result) == n_bars
    assert result.index.equals(dates)
    assert not np.isinf(values).any()
    if n_bars == 2 or indicator != "rsi":
        assert math.isfinite(float(result.iloc[-1]))


def test_indicator_cache_separates_daily_and_weekly_keys() -> None:
    dates = pd.bdate_range("2024-01-02", periods=40)
    prices = pd.Series(np.linspace(100.0, 160.0, len(dates)), index=dates, dtype=float)
    cache = IndicatorCache({"SPY": prices})

    daily = cache.get("SPY", "sma", 5, "daily")
    weekly = cache.get("SPY", "sma", 5, "weekly")

    assert daily is not weekly
    assert not daily.equals(weekly)
    assert ("SPY", "sma", 5, "daily") in cache._series_cache
    assert ("SPY", "sma", 5, "weekly") in cache._series_cache
    assert len(cache._series_cache) == 2
    assert math.isfinite(float(daily.iloc[-1]))
    assert math.isfinite(float(weekly.iloc[-1]))
    assert not math.isclose(
        float(daily.iloc[-1]), float(weekly.iloc[-1]), rel_tol=1e-9, abs_tol=1e-9
    )


def test_compute_adjusted_ohlc_handles_empty_frames() -> None:
    empty = pd.DataFrame()
    result = compute_adjusted_ohlc(empty)
    assert result.empty

    columns = [
        "Open",
        "High",
        "Low",
        "Close",
        "Adj Close",
        "Volume",
        "Dividends",
    ]
    typed_empty = pd.DataFrame(columns=columns)
    typed_result = compute_adjusted_ohlc(typed_empty)
    assert typed_result.empty
    assert list(typed_result.columns) == columns


def test_compute_adjusted_ohlc_handles_zero_and_nan_close() -> None:
    index = pd.date_range("2024-01-02", periods=3)
    frame = pd.DataFrame(
        {
            "Open": [10.0, 20.0, 30.0],
            "High": [11.0, 21.0, 31.0],
            "Low": [9.0, 19.0, 29.0],
            "Close": [0.0, np.nan, 100.0],
            "Adj Close": [5.0, 50.0, 50.0],
            "Volume": [100.0, 200.0, 300.0],
            "Dividends": [0.0, 0.0, 0.5],
        },
        index=index,
    )
    original = frame.copy(deep=True)

    result = compute_adjusted_ohlc(frame)

    assert result.loc[index[0], "Close"] == 0.0
    assert result.loc[index[0], "Open"] == 10.0
    assert pd.isna(result.loc[index[1], "Close"])
    assert result.loc[index[1], "Open"] == 20.0
    assert result.loc[index[2], "Close"] == 50.0
    assert result.loc[index[2], "Open"] == 15.0
    assert result.loc[index[2], "High"] == 15.5
    assert result.loc[index[2], "Low"] == 14.5
    assert not np.isinf(
        result[["Open", "High", "Low", "Close"]].to_numpy(dtype=float)
    ).any()
    pd.testing.assert_series_equal(result["Volume"], original["Volume"])
    pd.testing.assert_series_equal(result["Dividends"], original["Dividends"])
    pd.testing.assert_frame_equal(frame, original)


def test_compute_adjusted_ohlc_scales_ohlc_by_half_without_mutation() -> None:
    frame = pd.DataFrame(
        {
            "Open": [100.0, 110.0],
            "High": [105.0, 115.0],
            "Low": [95.0, 105.0],
            "Close": [102.0, 112.0],
            "Adj Close": [51.0, 56.0],
            "Volume": [1000.0, 2000.0],
            "Dividends": [0.0, 0.25],
        }
    )
    original = frame.copy(deep=True)
    expected = frame.copy(deep=True)
    expected[["Open", "High", "Low", "Close"]] *= 0.5

    result = compute_adjusted_ohlc(frame)

    pd.testing.assert_frame_equal(result, expected)
    pd.testing.assert_frame_equal(frame, original)


@pytest.mark.parametrize("operator", ["crosses_above", "crosses_below"])
def test_condition_rejects_removed_crossover_operators(operator: str) -> None:
    with pytest.raises(ValidationError):
        Condition(
            left=IndicatorOperand(symbol="SPY", indicator="price"),
            operator=operator,
            right=ConstantOperand(value=100.0),
        )


@pytest.mark.parametrize("operator", ["crosses_above", "crosses_below"])
def test_validate_strategy_tree_rejects_removed_crossover_operators(
    operator: str,
) -> None:
    tree = {
        "type": "if_else",
        "conditions": [
            {
                "left": {
                    "kind": "indicator",
                    "symbol": "SPY",
                    "indicator": "price",
                },
                "operator": operator,
                "right": {"kind": "constant", "value": 100.0},
            }
        ],
        "then_branch": {"type": "asset", "symbol": "SPY"},
        "else_branch": {"type": "asset", "symbol": "BND"},
    }

    with pytest.raises(ValidationError):
        validate_strategy_tree(tree)
