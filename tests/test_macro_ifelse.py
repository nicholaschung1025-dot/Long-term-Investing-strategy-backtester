"""Offline coverage for macro IF/ELSE operands, CPI lag alignment, and API wiring."""

from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from backend.api.app import create_app
from backend.data.cache import ParquetCacheManager, align_market_frame
from backend.data.provider import DataProvider, FredProvider
from backend.engine.ast import MacroOperand, validate_strategy_tree


class _SyntheticProvider(DataProvider):
    def __init__(self, frames: dict[str, pd.DataFrame]) -> None:
        self.frames = frames

    def fetch_equity_history(
        self, symbol: str, start: str | None = None, end: str | None = None
    ) -> pd.DataFrame:
        return self.frames[symbol].copy()


class _StubFredProvider(FredProvider):
    def __init__(self, series: dict[str, pd.Series]) -> None:
        super().__init__(bundled_dir=Path("data_cache/bundled"))
        self.series = series

    def fetch_series(self, series_id: str) -> tuple[pd.Series, str]:
        return self.series[series_id].copy(), f"stub:{series_id}"


def _flat_frame(dates: pd.DatetimeIndex, price: float = 100.0) -> pd.DataFrame:
    return pd.DataFrame(
        {
            "Open": price,
            "High": price,
            "Low": price,
            "Close": price,
            "Adj Close": price,
            "Volume": 1_000.0,
            "Dividends": 0.0,
            "Stock Splits": 0.0,
        },
        index=dates,
    )


def _operand_tree(left: dict) -> dict:
    return {
        "type": "if_else",
        "conditions": [
            {
                "left": left,
                "operator": ">",
                "right": {"kind": "constant", "value": 3.0},
            }
        ],
        "then_branch": {"type": "asset", "symbol": "SPY"},
        "else_branch": {"type": "asset", "symbol": "SHY"},
    }


def _macro_tree() -> dict:
    return {
        "type": "if_else",
        "combinator": "AND",
        "conditions": [
            {
                "left": {"kind": "macro", "series": "DTB3", "window": None},
                "operator": ">",
                "right": {"kind": "constant", "value": 4.0},
            },
            {
                "left": {"kind": "macro", "series": "CPI_YOY", "window": 5},
                "operator": ">",
                "right": {"kind": "constant", "value": 0.0},
            },
        ],
        "then_branch": {"type": "asset", "symbol": "SHY"},
        "else_branch": {"type": "asset", "symbol": "SPY"},
    }


def test_validate_macro_operand_warmup_and_rejections() -> None:
    operand = MacroOperand(kind="macro", series="CPI_YOY", window=20)
    val = validate_strategy_tree(_operand_tree(operand.model_dump()))

    assert isinstance(val.tree.conditions[0].left, MacroOperand)
    assert val.macro_series == ["CPI_YOY"]
    assert val.max_warmup_days >= 20

    with pytest.raises(ValidationError):
        validate_strategy_tree(
            _operand_tree({"kind": "macro", "series": "GDP", "window": 20})
        )

    with pytest.raises(ValidationError):
        validate_strategy_tree(
            _operand_tree({"kind": "macro", "series": "CPI_YOY", "window": 0})
        )


def test_cpi_yoy_one_month_publication_lag_prevents_lookahead(tmp_path: Path) -> None:
    trading_dates = pd.bdate_range("2020-01-02", "2020-03-31", name="Date")
    provider = _SyntheticProvider({"SPY": _flat_frame(trading_dates)})

    monthly = pd.date_range("2019-01-01", "2020-03-01", freq="MS")
    cpi_values = [100.0] * 12 + [102.0, 110.0, 110.0]
    fred = _StubFredProvider(
        {
            "CPIAUCSL": pd.Series(cpi_values, index=monthly),
            "DTB3": pd.Series(1.0, index=monthly),
        }
    )
    manager = ParquetCacheManager(tmp_path, provider, fred)

    market, _ = align_market_frame(
        symbols=["SPY"],
        start_date="2020-01-01",
        end_date="2020-03-31",
        warmup_days=0,
        inflation_mode="none",
        fixed_inflation_rate=0.0,
        cash_yield_mode="zero",
        cache_mgr=manager,
        offline_only=False,
        macro_series=["CPI_YOY"],
    )

    cpi_yoy = market.macro_series["CPI_YOY"]
    months = pd.DatetimeIndex(market.dates).month
    feb = cpi_yoy[months == 2]
    mar = cpi_yoy[months == 3]

    assert not feb.empty and not mar.empty
    assert (feb < 5.0).all()
    for value in feb:
        assert value == pytest.approx(2.0, abs=1e-6)
    for value in mar:
        assert value == pytest.approx(10.0, abs=1e-6)


def test_backtest_endpoint_macro_ifelse_switches_weights(tmp_path: Path) -> None:
    trading_dates = pd.bdate_range("2018-01-01", "2020-12-31", name="Date")
    provider = _SyntheticProvider(
        {
            "SPY": _flat_frame(trading_dates, 100.0),
            "SHY": _flat_frame(trading_dates, 85.0),
        }
    )

    cpi_dates = pd.date_range("2017-01-01", "2020-12-01", freq="MS")
    cpi_values = [100.0 * (1.02 ** (dt.year - 2017 + (dt.month - 1) / 12.0)) for dt in cpi_dates]
    dtb3_dates = pd.date_range("2018-01-01", "2020-12-01", freq="MS")
    dtb3_values = [2.0 if dt < pd.Timestamp("2020-07-01") else 5.0 for dt in dtb3_dates]

    fred = _StubFredProvider(
        {
            "CPIAUCSL": pd.Series(cpi_values, index=cpi_dates),
            "DTB3": pd.Series(dtb3_values, index=dtb3_dates),
        }
    )
    client = TestClient(create_app(data_dir=tmp_path, provider=provider, fred=fred))

    payload = {
        "strategies": [{"name": "Macro Switch", "tree": _macro_tree()}],
        "config": {
            "start_date": "2019-01-01",
            "end_date": "2020-12-31",
            "initial_capital": 100000.0,
            "execution_timing": "same_close",
            "cash_yield_mode": "zero",
            "inflation_mode": "none",
            "friction": {
                "commission_flat": 0.0,
                "commission_bps": 0.0,
                "slippage_bps": 0.0,
            },
            "rebalance": {
                "calendar": "none",
                "signal_eval_frequency": "daily",
                "min_trade_threshold": 0.0,
            },
        },
    }
    res = client.post("/api/v1/backtest/run", json=payload)
    assert res.status_code == 200, res.text

    sim = res.json()["strategies"][0]["simulation"]
    dates = sim["dates"]
    weights = sim["weights_history"]

    for date, spy, shy in zip(dates, weights["SPY"], weights["SHY"]):
        if date <= "2020-06-30":
            assert spy > 0.99 and shy < 0.01, date
        else:
            assert shy > 0.99 and spy < 0.01, date
