from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from backend.engine.ast import (
    AssetNode,
    Condition,
    IfElseNode,
    IndicatorOperand,
)
from backend.engine.config import BacktestConfig, FrictionConfig
from backend.engine.evaluator import evaluate_tree_with_trace
from backend.engine.indicators import (
    IndicatorCache,
    compute_adjusted_ohlc,
    compute_indicator,
)
from backend.engine.metrics import (
    MonthlyReturnEntry,
    compute_metrics,
    compute_monthly_returns,
)
from backend.engine.simulator import MarketFrame, SymbolFrame, run_simulation


def _series(values: object, dates: pd.DatetimeIndex) -> pd.Series:
    if np.isscalar(values):
        values = [float(values)] * len(dates)
    return pd.Series([float(value) for value in values], index=dates, dtype=float)


def _market(
    dates: pd.DatetimeIndex,
    closes: dict[str, object],
    *,
    opens: dict[str, object] | None = None,
    effective_start_idx: int = 0,
) -> MarketFrame:
    dates = pd.DatetimeIndex(dates)
    opens = opens or {}
    frames: dict[str, SymbolFrame] = {}
    for symbol, values in closes.items():
        close = _series(values, dates)
        open_ = _series(opens.get(symbol, values), dates)
        frames[symbol.upper()] = SymbolFrame(
            open=open_,
            close=close,
            adj_close=close.copy(),
            dividend=_series(0.0, dates),
        )
    return MarketFrame(
        dates=dates,
        effective_start_idx=effective_start_idx,
        symbols=frames,
        cpi_index=_series(1.0, dates),
        tbill_rate=_series(0.0, dates),
        macro_series={},
    )


def _config(dates: pd.DatetimeIndex, **overrides: object) -> BacktestConfig:
    dates = pd.DatetimeIndex(dates)
    params: dict[str, object] = {
        "start_date": dates[0].strftime("%Y-%m-%d"),
        "end_date": dates[-1].strftime("%Y-%m-%d"),
        "initial_capital": 10000.0,
        "cash_yield_mode": "zero",
        "inflation_mode": "none",
        "friction": FrictionConfig(slippage_bps=0.0),
    }
    params.update(overrides)
    return BacktestConfig(**params)


def test_golden_two_asset_sma_crossover_if_else_regression() -> None:
    dates = pd.bdate_range("2024-01-02", periods=90)
    i = np.arange(len(dates), dtype=float)
    aaa = 100.0 + 0.20 * i + 4.0 * np.sin(i / 4.0)
    bbb = 95.0 + 0.15 * i + 3.0 * np.cos(i / 5.0)
    market = _market(
        dates,
        {"AAA": aaa, "BBB": bbb},
        effective_start_idx=10,
    )
    config = _config(dates, initial_capital=10000.0)
    tree = IfElseNode(
        id="sma_crossover",
        conditions=[
            Condition(
                left=IndicatorOperand(symbol="AAA", indicator="sma", window=3),
                operator=">",
                right=IndicatorOperand(symbol="AAA", indicator="sma", window=5),
            )
        ],
        then_branch=AssetNode(symbol="AAA"),
        else_branch=AssetNode(symbol="BBB"),
    )

    sim = run_simulation(tree, config, market)
    metrics = compute_metrics(sim, market, initial_capital=10000.0)

    assert len(sim.ledger) == 3
    assert metrics.twr_total_nominal == pytest.approx(
        0.10836694481339593, rel=1e-6, abs=1e-6
    )
    assert metrics.ending_value_nominal == pytest.approx(
        11083.669448133945, rel=1e-6, abs=1e-6
    )
    assert metrics.max_drawdown == pytest.approx(
        -0.05526762315959022, rel=1e-6, abs=1e-6
    )


def _synthetic_prices_and_ohlcv() -> tuple[pd.Series, pd.DataFrame]:
    dates = pd.bdate_range("2024-01-02", periods=100)
    i = np.arange(len(dates), dtype=float)
    close = 100.0 + 0.25 * i + 5.0 * np.sin(i / 7.0) + 1.5 * np.sin(i / 3.0)
    open_ = close - 0.5 * np.cos(i / 5.0)
    high = np.maximum(open_, close) + 1.0 + 0.2 * np.abs(np.sin(i / 4.0))
    low = np.minimum(open_, close) - 1.0 - 0.2 * np.abs(np.cos(i / 4.0))
    volume = 1_000_000.0 + 50_000.0 * np.sin(i / 6.0) + 5_000.0 * i

    prices = pd.Series(close, index=dates, dtype=float)
    ohlcv = pd.DataFrame(
        {
            "Open": open_,
            "High": high,
            "Low": low,
            "Close": close,
            "Adj Close": close,
            "Volume": volume,
        },
        index=dates,
    )
    return prices, ohlcv


_INDICATOR_SPECS: tuple[tuple[str, int | None], ...] = (
    ("bb_upper", 20),
    ("bb_mid", 20),
    ("bb_lower", 20),
    ("atr", 14),
    ("adx", 14),
    ("plus_di", 14),
    ("minus_di", 14),
    ("stoch_k", 14),
    ("stoch_d", 14),
    ("willr", 14),
    ("cci", 20),
    ("vwap", 20),
    ("obv", None),
    ("macd", None),
    ("macd_signal", None),
    ("macd_hist", None),
)


def test_extended_indicators_ordering_finite_tails_and_edge_cases() -> None:
    prices, ohlcv = _synthetic_prices_and_ohlcv()
    series = {
        name: compute_indicator(prices, name, window, ohlcv=ohlcv)
        for name, window in _INDICATOR_SPECS
    }

    tail = slice(-10, None)
    for name, values in series.items():
        assert np.all(np.isfinite(values.iloc[tail].to_numpy())), name

    upper = series["bb_upper"].iloc[tail]
    mid = series["bb_mid"].iloc[tail]
    lower = series["bb_lower"].iloc[tail]
    assert (upper >= mid).all()
    assert (mid >= lower).all()

    stoch_k = series["stoch_k"].iloc[tail]
    assert ((stoch_k >= 0.0) & (stoch_k <= 100.0)).all()
    willr = series["willr"].iloc[tail]
    assert ((willr >= -100.0) & (willr <= 0.0)).all()

    flat_prices = pd.Series(123.45, index=prices.index, dtype=float)
    flat_ohlcv = pd.DataFrame(
        {
            "Open": flat_prices,
            "High": flat_prices,
            "Low": flat_prices,
            "Close": flat_prices,
            "Adj Close": flat_prices,
            "Volume": 0.0,
        },
        index=prices.index,
    )
    zero_volume_ohlcv = ohlcv.copy()
    zero_volume_ohlcv["Volume"] = 0.0

    for edge_prices, edge_ohlcv in (
        (flat_prices, flat_ohlcv),
        (prices, zero_volume_ohlcv),
    ):
        for name, window in _INDICATOR_SPECS:
            values = compute_indicator(
                edge_prices, name, window, ohlcv=edge_ohlcv
            )
            assert np.isfinite(values.iloc[-1]), name


def test_weekly_mtf_zero_lookahead_and_prior_completed_bar_ffill() -> None:
    dates = pd.bdate_range("2024-01-01", periods=20)
    prices = pd.Series(np.arange(1, 21, dtype=float) * 2.0 + 100.0, index=dates)
    base = compute_indicator(prices, "sma", 2, timeframe="weekly")

    modified = prices.copy()
    modified.iloc[-1] += 250.0
    changed = compute_indicator(modified, "sma", 2, timeframe="weekly")

    latest_week_before_friday = dates[15:19]
    assert len(latest_week_before_friday) == 4
    pd.testing.assert_series_equal(
        base.loc[latest_week_before_friday],
        changed.loc[latest_week_before_friday],
    )

    weekly_closes = prices.groupby(dates.to_period("W-FRI")).last()
    expected_prior_sma = float(weekly_closes.iloc[-3:-1].mean())
    assert np.allclose(
        changed.loc[latest_week_before_friday].to_numpy(),
        expected_prior_sma,
    )
    expected_friday_sma = (float(weekly_closes.iloc[-2]) + float(modified.iloc[-1])) / 2.0
    assert changed.iloc[-1] == pytest.approx(expected_friday_sma)


def _crosses(
    operator: str,
    left: list[float],
    right: list[float],
    idx: int,
) -> bool:
    dates = pd.bdate_range("2024-01-02", periods=len(left))
    adj_close = {
        "AAA": pd.Series(left, index=dates, dtype=float),
        "BBB": pd.Series(right, index=dates, dtype=float),
    }
    tree = IfElseNode(
        conditions=[
            Condition(
                left=IndicatorOperand(symbol="AAA", indicator="price"),
                operator=operator,
                right=IndicatorOperand(symbol="BBB", indicator="price"),
            )
        ],
        then_branch=AssetNode(symbol="SPY"),
        else_branch=AssetNode(symbol="BND"),
    )
    weights, _ = evaluate_tree_with_trace(
        tree, idx, adj_close, IndicatorCache(adj_close)
    )
    return "SPY" in weights


@pytest.mark.parametrize(
    (
        "operator",
        "transition_left",
        "transition_right",
        "steady_left",
        "steady_right",
    ),
    [
        (
            "crosses_above",
            [1.0, 3.0],
            [2.0, 2.0],
            [3.0, 3.0, 4.0],
            [2.0, 2.0, 2.0],
        ),
        (
            "crosses_below",
            [3.0, 1.0],
            [2.0, 2.0],
            [1.0, 1.0, 0.5],
            [2.0, 2.0, 2.0],
        ),
    ],
)
def test_crossover_operators_edge_cases(
    operator: str,
    transition_left: list[float],
    transition_right: list[float],
    steady_left: list[float],
    steady_right: list[float],
) -> None:
    assert _crosses(operator, transition_left, transition_right, 0) is False
    assert _crosses(operator, transition_left, transition_right, 1) is True
    assert _crosses(operator, steady_left, steady_right, 2) is False

    nan_curr_left = [transition_left[0], float("nan")]
    assert _crosses(operator, nan_curr_left, transition_right, 1) is False
    nan_prev_left = [float("nan"), transition_left[1]]
    assert _crosses(operator, nan_prev_left, transition_right, 1) is False
    nan_prev_right = [float("nan"), transition_right[1]]
    assert _crosses(operator, transition_left, nan_prev_right, 1) is False


def test_integer_share_granularity_insufficient_cash_diagnostics() -> None:
    dates = pd.bdate_range("2024-01-02", periods=5)
    market = _market(dates, {"SPY": 500.0})
    config = _config(
        dates,
        initial_capital=400.0,
        share_granularity="integer",
        friction=FrictionConfig(commission_flat=10.0, slippage_bps=50.0),
    )

    result = run_simulation(AssetNode(symbol="SPY"), config, market)

    assert result.diagnostics.blocked_entries > 0
    assert result.diagnostics.min_required_capital > 0.0
    assert "SPY" in result.diagnostics.blocked_symbols


def test_compute_adjusted_ohlc_scales_without_mutating_input() -> None:
    dates = pd.bdate_range("2024-01-02", periods=3)
    frame = pd.DataFrame(
        {
            "Open": [10.0, 20.0, 30.0],
            "High": [12.0, 24.0, 36.0],
            "Low": [8.0, 16.0, 24.0],
            "Close": [10.0, 20.0, 30.0],
            "Adj Close": [5.0, 10.0, 15.0],
            "Volume": [100.0, 200.0, 300.0],
        },
        index=dates,
    )
    original = frame.copy(deep=True)

    adjusted = compute_adjusted_ohlc(frame)

    pd.testing.assert_frame_equal(frame, original)
    assert adjusted.index.equals(frame.index)
    ratio = frame["Adj Close"] / frame["Close"]
    for column in ("Open", "High", "Low", "Close"):
        np.testing.assert_allclose(
            adjusted[column].to_numpy(),
            (frame[column] * ratio).to_numpy(),
        )
    np.testing.assert_allclose(
        adjusted["Adj Close"].to_numpy(),
        frame["Adj Close"].to_numpy(),
    )
    np.testing.assert_allclose(
        adjusted["Volume"].to_numpy(),
        frame["Volume"].to_numpy(),
    )


def test_compute_monthly_returns_compounds_to_total_return() -> None:
    dates = pd.DatetimeIndex(
        [
            "2024-01-31",
            "2024-02-29",
            "2024-03-29",
            "2024-04-30",
            "2024-05-31",
            "2024-06-28",
        ]
    )
    nav = pd.Series(
        [100.0, 110.0, 99.0, 108.9, 120.0, 130.0],
        index=dates,
        dtype=float,
    )

    entries = compute_monthly_returns(dates, nav)

    assert entries
    assert all(isinstance(entry, MonthlyReturnEntry) for entry in entries)
    compounded = float(
        np.prod([1.0 + entry.return_pct / 100.0 for entry in entries]) - 1.0
    )
    expected_total_return = float(nav.iloc[-1] / nav.iloc[0] - 1.0)
    assert compounded == pytest.approx(
        expected_total_return, rel=1e-12, abs=1e-12
    )
