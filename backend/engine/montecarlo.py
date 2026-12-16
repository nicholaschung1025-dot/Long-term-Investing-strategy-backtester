"""Paired circular block bootstrap Monte Carlo for FIRE forward projection.

The strategy's realised daily TWR returns, historical CPI drift and the optional
drawdown-boost reference symbol are resampled *together* in 21-day blocks so the
inflation and boost correlations of the original history survive resampling.
"""

from __future__ import annotations

import math
import threading
from typing import Callable, Literal

import numpy as np
from pydantic import BaseModel, ConfigDict, Field

from .config import BacktestConfig, DcaConfig, WithdrawalConfig
from .simulator import MarketFrame, SimulationResult

TRADING_DAYS = 252
DAYS_PER_MONTH = 21
PERCENTILES = {"p10": 10.0, "p25": 25.0, "p50": 50.0, "p75": 75.0, "p90": 90.0}
HISTOGRAM_BINS = 12


class MonteCarloCancelledError(Exception):
    pass


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class MonteCarloRequest(_Model):
    num_simulations: int = Field(default=1000, ge=1, le=5000)
    horizon_years: int = Field(default=30, ge=1, le=50)
    block_size: int = Field(default=21, ge=1, le=252)
    random_seed: int | None = 42
    initial_capital: float | None = Field(default=None, ge=0.0)
    dca: DcaConfig | None = None
    withdrawal: WithdrawalConfig | None = None
    inflation_mode: Literal["historical_cpi", "fixed_rate", "none"] | None = None
    fixed_inflation_rate: float | None = None


class MonteCarloResult(_Model):
    years: list[int]
    percentiles_nominal: dict[str, list[float]]
    percentiles_real: dict[str, list[float]]
    fire_survival_rate: float
    median_terminal_nominal: float
    median_terminal_real: float
    p10_terminal_real: float
    p10_depletion_year: float | None
    median_depletion_year: float | None
    terminal_histogram: list[dict[str, float]]


def _strength(value: float) -> float:
    """Collapse a percentage-like boost to a multiplier (0.25 -> 1.25)."""
    if not math.isfinite(value) or value <= 0.0:
        return 0.0
    return value / 100.0 if value > 1.0 else value


def _monthly_factors(daily: np.ndarray, steps: int) -> np.ndarray:
    """Product of ``DAYS_PER_MONTH`` daily growth factors per month."""
    usable = steps * DAYS_PER_MONTH
    clipped = daily[:, :usable].reshape(daily.shape[0], steps, DAYS_PER_MONTH)
    return np.prod(clipped, axis=2)


def _bootstrap_indices(rng: np.random.Generator, n_obs: int, blocks: int, size: int, block: int) -> np.ndarray:
    # 以相同的 block indices 同步抽樣每日策略報酬、CPI 通膨與參考標的報酬，保留三者同期相關性
    starts = rng.integers(0, n_obs, size=(size, blocks))
    offsets = np.arange(block)
    return (starts[:, :, None] + offsets) % n_obs


def _empty_result(req: MonteCarloRequest, initial: float) -> MonteCarloResult:
    return MonteCarloResult(
        years=list(range(req.horizon_years + 1)),
        percentiles_nominal={key: [initial] * (req.horizon_years + 1) for key in PERCENTILES},
        percentiles_real={key: [initial] * (req.horizon_years + 1) for key in PERCENTILES},
        fire_survival_rate=100.0,
        median_terminal_nominal=initial,
        median_terminal_real=initial,
        p10_terminal_real=initial,
        p10_depletion_year=None,
        median_depletion_year=None,
        terminal_histogram=[
            {"bin_start": initial, "bin_end": initial, "count": 0},
        ],
    )


def _cpi_factors(
    market: MarketFrame, config: BacktestConfig, req: MonteCarloRequest, length: int
) -> np.ndarray:
    mode = req.inflation_mode or config.inflation_mode
    if mode == "none":
        return np.ones(length, dtype=float)
    if mode == "fixed_rate":
        rate = req.fixed_inflation_rate
        if rate is None:
            rate = config.fixed_inflation_rate
        return np.full(length, (1.0 + rate) ** (1.0 / TRADING_DAYS), dtype=float)

    start = market.effective_start_idx
    cpi = market.cpi_index.iloc[start : start + length].astype(float).to_numpy()
    factors = np.ones(length, dtype=float)
    if length > 1:
        previous = np.where(cpi[:-1] > 0.0, cpi[:-1], 1.0)
        factors[1:] = np.where(cpi[1:] > 0.0, cpi[1:] / previous, 1.0)
    return factors


def _ref_factors(
    market: MarketFrame, dca: DcaConfig, length: int
) -> np.ndarray:
    if dca.drawdown_boost_target != "symbol":
        return np.ones(length, dtype=float)
    symbol = dca.drawdown_boost_symbol or ""
    frame = market.symbols.get(symbol)
    if frame is None:
        return np.ones(length, dtype=float)
    start = market.effective_start_idx
    prices = frame.adj_close.iloc[start : start + length].astype(float).to_numpy()
    factors = np.ones(length, dtype=float)
    if length > 1:
        previous = np.where(prices[:-1] > 0.0, prices[:-1], 1.0)
        factors[1:] = np.where(prices[1:] > 0.0, prices[1:] / previous, 1.0)
    return factors


def _withdrawal_rate(withdrawal: WithdrawalConfig) -> float:
    periods = {"monthly": 12.0, "quarterly": 4.0, "annual": 1.0}.get(withdrawal.frequency)
    return 0.0 if periods is None else 1.0 / periods


def _dca_boost(dca: DcaConfig, portfolio_dd: np.ndarray, ref_dd: np.ndarray) -> np.ndarray:
    if not dca.drawdown_boost_tiers:
        return np.zeros_like(portfolio_dd)
    dd = portfolio_dd if dca.drawdown_boost_target == "portfolio" else ref_dd
    boost = np.zeros_like(dd)
    for tier in sorted(dca.drawdown_boost_tiers, key=lambda item: item.threshold):
        boost = np.where(dd <= tier.threshold, _strength(tier.boost_pct), boost)
    return boost


def run_monte_carlo(
    result: SimulationResult,
    market: MarketFrame,
    config: BacktestConfig,
    req: MonteCarloRequest,
    *,
    on_progress: Callable[[int, int], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> MonteCarloResult:
    def _check_cancelled() -> None:
        if cancel_event is not None and cancel_event.is_set():
            raise MonteCarloCancelledError()

    _check_cancelled()
    returns = np.asarray(result.twr_daily_returns, dtype=float)
    length = len(returns)
    navs = np.asarray(result.nav_nominal, dtype=float) if result.nav_nominal else np.zeros(1)
    if req.initial_capital is not None:
        initial = float(req.initial_capital)
    elif navs[-1] > 0.0:
        initial = float(navs[-1])
    else:
        initial = float(config.initial_capital)
    if length == 0:
        if on_progress is not None:
            on_progress(1, 1)
        return _empty_result(req, initial)

    dca = req.dca or config.dca
    withdrawal = req.withdrawal or config.withdrawal
    cpi_daily = _cpi_factors(market, config, req, length)
    ref_daily = _ref_factors(market, dca, length)

    steps = req.horizon_years * 12
    days = steps * DAYS_PER_MONTH
    blocks = math.ceil(days / req.block_size)
    rng = np.random.default_rng(req.random_seed)
    indices = _bootstrap_indices(
        rng, length, blocks, req.num_simulations, req.block_size
    )[:, :days]

    _check_cancelled()
    sim_ret = returns[indices]
    sim_cpi = cpi_daily[indices]
    sim_ref = ref_daily[indices]

    monthly_growth = _monthly_factors(1.0 + sim_ret, steps)
    monthly_cpi = _monthly_factors(sim_cpi, steps)
    monthly_ref = _monthly_factors(sim_ref, steps)
    _check_cancelled()

    sims = req.num_simulations
    nav = np.full(sims, initial, dtype=float)
    nominal_years = np.zeros((sims, req.horizon_years + 1), dtype=float)
    real_years = np.zeros((sims, req.horizon_years + 1), dtype=float)
    nominal_years[:, 0] = initial
    real_years[:, 0] = initial
    cpi_level = np.ones(sims, dtype=float)
    ref_level = np.ones(sims, dtype=float)
    ref_peak = np.ones(sims, dtype=float)
    twr_level = np.ones(sims, dtype=float)
    twr_peak = np.ones(sims, dtype=float)
    depletion_year = np.full(sims, np.inf, dtype=float)

    withdraw_period = _withdrawal_rate(withdrawal) if withdrawal.frequency != "none" else 0.0
    dca_active = dca.frequency != "none" and dca.base_amount > 0.0

    for month in range(steps):
        _check_cancelled()
        year_index = month // 12

        if withdraw_period > 0.0:
            if withdrawal.mode == "percent_of_portfolio":
                payout = nav * (withdrawal.annual_rate * withdraw_period)
            else:
                base = withdrawal.annual_amount * withdraw_period
                payout = base * cpi_level if withdrawal.cpi_adjusted else np.full(sims, base)
            nav = np.maximum(nav - payout, 0.0)

        if dca_active:
            if dca.step_up_mode == "fixed_pct":
                base = dca.base_amount * (1.0 + dca.step_up_rate) ** year_index
                amount = np.full(sims, base, dtype=float)
            elif dca.step_up_mode == "cpi":
                amount = dca.base_amount * cpi_level
            else:
                amount = np.full(sims, dca.base_amount, dtype=float)
            portfolio_dd = twr_level / twr_peak - 1.0
            ref_dd = ref_level / ref_peak - 1.0
            nav = nav + amount * (1.0 + _dca_boost(dca, portfolio_dd, ref_dd))

        fresh = nav <= 0.0
        nav = np.where(fresh, 0.0, nav)
        newly_depleted = fresh & ~np.isfinite(depletion_year)
        depletion_year = np.where(newly_depleted, month / 12.0, depletion_year)

        nav = nav * monthly_growth[:, month]
        cpi_level = cpi_level * monthly_cpi[:, month]
        ref_level = ref_level * monthly_ref[:, month]
        ref_peak = np.maximum(ref_peak, ref_level)
        twr_level = twr_level * monthly_growth[:, month]
        twr_peak = np.maximum(twr_peak, twr_level)

        if (month + 1) % 12 == 0:
            slot = (month + 1) // 12
            nominal_years[:, slot] = nav
            real_years[:, slot] = nav / cpi_level
        if on_progress is not None:
            on_progress(month + 1, steps)
        _check_cancelled()

    # 逐月累積資產路徑並追蹤破產年份與每年期末名目／實質百分位數
    _check_cancelled()
    years = list(range(req.horizon_years + 1))
    percentile_nominal = {
        key: np.percentile(nominal_years, q, axis=0).tolist()
        for key, q in PERCENTILES.items()
    }
    percentile_real = {
        key: np.percentile(real_years, q, axis=0).tolist()
        for key, q in PERCENTILES.items()
    }

    terminal_nominal = nominal_years[:, -1]
    terminal_real = real_years[:, -1]
    survival = float((terminal_nominal > 0.0).mean() * 100.0)
    depleted = depletion_year[np.isfinite(depletion_year)]

    # Depletion quantiles are only meaningful once enough paths actually die.
    p10_depletion = (
        float(np.percentile(depleted, 10.0)) if survival < 90.0 and depleted.size else None
    )
    median_depletion = (
        float(np.percentile(depleted, 50.0)) if survival < 50.0 and depleted.size else None
    )

    counts, edges = np.histogram(terminal_nominal, bins=HISTOGRAM_BINS)
    histogram = [
        {
            "bin_start": float(edges[index]),
            "bin_end": float(edges[index + 1]),
            "count": int(counts[index]),
        }
        for index in range(len(counts))
    ]

    return MonteCarloResult(
        years=years,
        percentiles_nominal=percentile_nominal,
        percentiles_real=percentile_real,
        fire_survival_rate=survival,
        median_terminal_nominal=float(np.median(terminal_nominal)),
        median_terminal_real=float(np.median(terminal_real)),
        p10_terminal_real=float(np.percentile(terminal_real, 10.0)),
        p10_depletion_year=p10_depletion,
        median_depletion_year=median_depletion,
        terminal_histogram=histogram,
    )
