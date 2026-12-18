"""Regression tests for batch 8: subagent review high/medium follow-ups."""

from __future__ import annotations

import gzip
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

import backend.storage.db as db_module
from backend.engine.config import BacktestConfig, DcaConfig, WithdrawalConfig
from backend.engine.montecarlo import MonteCarloRequest, run_monte_carlo
from backend.engine.simulator import MarketFrame, SimulationResult, SymbolFrame
from backend.storage.db import Database


def _flat_result(
    dates: pd.DatetimeIndex, initial: float = 100000.0
) -> tuple[SimulationResult, MarketFrame]:
    nav = np.full(len(dates), initial, dtype=float)
    result = SimulationResult(
        dates=[day.strftime("%Y-%m-%d") for day in dates],
        nav_nominal=[float(v) for v in nav],
        nav_real=[float(v) for v in nav],
        twr_daily_returns=[0.0] * len(dates),
        twr_index=[1.0] * len(dates),
        external_cashflows=[0.0] * len(dates),
        weights_history={},
        ledger=[],
        active_node_intervals=[],
        event_markers=[],
        total_contributed=initial,
        total_withdrawn=0.0,
        gross_dividends=0.0,
        dividend_tax_paid=0.0,
        net_dividends=0.0,
        total_fees_slippage=0.0,
        annualized_turnover=0.0,
        depleted_date=None,
        shortfall_total=0.0,
        active_until=dates[-1].strftime("%Y-%m-%d"),
    )
    close = pd.Series(100.0, index=dates, dtype=float)
    market = MarketFrame(
        dates=dates,
        effective_start_idx=0,
        symbols={
            "SPY": SymbolFrame(
                open=close,
                close=close,
                adj_close=close,
                dividend=pd.Series(0.0, index=dates, dtype=float),
            )
        },
        cpi_index=pd.Series(1.0, index=dates, dtype=float),
        tbill_rate=pd.Series(0.0, index=dates, dtype=float),
    )
    return result, market


def _config(
    dca: DcaConfig | None = None, withdrawal: WithdrawalConfig | None = None
) -> BacktestConfig:
    return BacktestConfig(
        start_date="2020-01-02",
        end_date="2020-12-31",
        dca=dca or DcaConfig(),
        withdrawal=withdrawal or WithdrawalConfig(),
    )


@pytest.mark.parametrize(
    ("frequency", "expected"),
    [("weekly", 153000.0), ("biweekly", 127000.0)],
)
def test_mc_weekly_biweekly_window_matches_no_window(
    frequency: str, expected: float
) -> None:
    dates = pd.bdate_range("2020-01-02", periods=252)
    result, market = _flat_result(dates)
    req = MonteCarloRequest(num_simulations=4, horizon_years=1, random_seed=1)

    no_window = run_monte_carlo(
        result,
        market,
        _config(DcaConfig(frequency=frequency, base_amount=1000.0)),  # type: ignore[arg-type]
        req,
    )
    full_window = run_monte_carlo(
        result,
        market,
        _config(
            DcaConfig(
                frequency=frequency,  # type: ignore[arg-type]
                base_amount=1000.0,
                start_date="2019-01-01",
                end_date="2099-12-31",
            )
        ),
        req,
    )
    beyond_horizon_end = run_monte_carlo(
        result,
        market,
        _config(
            DcaConfig(
                frequency=frequency,  # type: ignore[arg-type]
                base_amount=1000.0,
                end_date="2099-12-31",
            )
        ),
        req,
    )
    for result_mc in (no_window, full_window, beyond_horizon_end):
        assert result_mc.median_terminal_nominal == pytest.approx(expected)

    weekly_no_start = DcaConfig(
        frequency="weekly",
        base_amount=1000.0,
        dca_on_start_date=False,
    )
    no_window_no_start = run_monte_carlo(
        result, market, _config(weekly_no_start), req
    )
    windowed_no_start = run_monte_carlo(
        result,
        market,
        _config(
            weekly_no_start.model_copy(
                update={"start_date": "2019-01-01", "end_date": "2099-12-31"}
            )
        ),
        req,
    )
    assert no_window_no_start.median_terminal_nominal == pytest.approx(152000.0)
    assert windowed_no_start.median_terminal_nominal == pytest.approx(152000.0)


def test_mc_late_month_anchor_keeps_full_horizon() -> None:
    dates = pd.bdate_range("2020-01-31", periods=252)
    result, market = _flat_result(dates)
    req = MonteCarloRequest(num_simulations=4, horizon_years=1, random_seed=1)

    weekly = run_monte_carlo(
        result,
        market,
        _config(DcaConfig(frequency="weekly", base_amount=1000.0)),
        req,
    )
    assert weekly.median_terminal_nominal == pytest.approx(153000.0)

    monthly = run_monte_carlo(
        result,
        market,
        _config(DcaConfig(frequency="monthly", base_amount=1000.0)),
        req,
    )
    assert monthly.median_terminal_nominal == pytest.approx(113000.0)


def test_mc_withdrawal_schedule_skips_anchor_day() -> None:
    dates = pd.bdate_range("2020-01-02", periods=252)
    result, market = _flat_result(dates)
    req = MonteCarloRequest(num_simulations=4, horizon_years=1, random_seed=1)
    for frequency, expected in (("monthly", 89000.0), ("annual", 100000.0)):
        mc = run_monte_carlo(
            result,
            market,
            _config(
                withdrawal=WithdrawalConfig(
                    frequency=frequency,  # type: ignore[arg-type]
                    mode="fixed_amount",
                    annual_amount=12000.0,
                    cpi_adjusted=False,
                )
            ),
            req,
        )
        assert mc.median_terminal_nominal == pytest.approx(expected)


def test_save_run_rejects_oversized_snapshot_before_pruning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = Database(tmp_path / "backtester.db", tmp_path / "runs")
    old = db.save_run(
        run_type="single",
        title="Old Valid",
        request_dict={},
        summary_dict={},
        full_result_dict={"dates": ["2024-01-02"]},
        max_snapshots=1,
    )
    monkeypatch.setattr(db_module, "MAX_RUN_BLOB_BYTES", 128)
    with pytest.raises(ValueError, match="exceeds"):
        db.save_run(
            run_type="single",
            title="Too Big",
            request_dict={},
            summary_dict={},
            full_result_dict={"payload": "x" * 200},
            max_snapshots=1,
        )

    assert [row.id for row in db.list_runs()] == [old.id]
    assert sorted(path.name for path in db.runs_dir.glob("*.json.gz")) == [
        f"{old.id}.json.gz"
    ]
    assert db.get_run(old.id) is not None

    small = db.save_run(
        run_type="single",
        title="Small Valid",
        request_dict={},
        summary_dict={},
        full_result_dict={"ok": True},
    )
    loaded = db.get_run(small.id)
    assert loaded is not None
    assert loaded["result"] == {"ok": True}


def test_config_date_windows_validate_and_normalize() -> None:
    dca = DcaConfig(start_date="", end_date="   ")
    assert dca.start_date is None
    assert dca.end_date is None
    withdrawal = WithdrawalConfig(start_date="", end_date=" ")
    assert withdrawal.start_date is None
    assert withdrawal.end_date is None

    valid = DcaConfig(start_date="2020-01-02", end_date="2020-12-31")
    assert valid.start_date == "2020-01-02"
    assert valid.end_date == "2020-12-31"

    for invalid in (
        "2020-1-2",
        "2020-02-30",
        "garbage",
        "20200102",
        "2020-01-02T00:00:00",
    ):
        with pytest.raises(ValueError):
            DcaConfig(start_date=invalid)
        with pytest.raises(ValueError):
            WithdrawalConfig(end_date=invalid)


def test_list_runs_uses_blob_cache_for_unchanged_saved_snapshot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = Database(tmp_path / "backtester.db", tmp_path / "runs")
    rec = db.save_run(
        run_type="single",
        title="Cached",
        request_dict={},
        summary_dict={},
        full_result_dict={"dates": []},
    )

    def fail_read(path: Path) -> None:
        raise AssertionError(f"unexpected blob read: {path}")

    monkeypatch.setattr(db_module, "_read_run_blob", fail_read)
    assert [row.id for row in db.list_runs(limit=1)] == [rec.id]


def test_read_run_blob_rejects_oversized_and_deep_json(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    big = tmp_path / "big.json.gz"
    with gzip.open(big, "wb") as handle:
        handle.write(b'{"x":"' + b"a" * 1024 + b'"}')
    monkeypatch.setattr(db_module, "MAX_RUN_BLOB_BYTES", 64)
    assert db_module._read_run_blob(big) is None
    monkeypatch.setattr(db_module, "MAX_RUN_BLOB_BYTES", 64 * 1024 * 1024)
    assert db_module._read_run_blob(big) == {"x": "a" * 1024}

    deep = tmp_path / "deep.json.gz"
    with gzip.open(deep, "wb") as handle:
        handle.write(("[" * 2000 + "]" * 2000).encode("utf-8"))
    assert db_module._read_run_blob(deep) is None
