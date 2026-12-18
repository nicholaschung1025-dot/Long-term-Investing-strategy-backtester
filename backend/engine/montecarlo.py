"""Paired circular block bootstrap Monte Carlo for FIRE forward projection.

The strategy's realised daily TWR returns, historical CPI drift and the optional
drawdown-boost reference symbol are resampled *together* in 21-day blocks so the
inflation and boost correlations of the original history survive resampling.
"""

from __future__ import annotations

import calendar
import math
import threading
from datetime import date, timedelta
from typing import Callable, Literal

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, field_validator

from .config import BacktestConfig, DcaConfig, DrawdownBoostTier, WithdrawalConfig
from .metrics import active_window_bounds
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

    @field_validator("fixed_inflation_rate")
    @classmethod
    def _validate_fixed_inflation_rate(cls, value: float | None) -> float | None:
        if value is None:
            return None
        if not math.isfinite(value) or value <= -1.0:
            raise ValueError("fixed_inflation_rate must be finite and greater than -1")
        return value

    @field_validator("initial_capital")
    @classmethod
    def _finite_initial_capital(cls, value: float | None) -> float | None:
        if value is not None and not math.isfinite(value):
            raise ValueError("initial_capital must be finite")
        return value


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
    """Return the fractional DCA boost matching the simulator's 1 + boost_pct semantics."""
    if not math.isfinite(value) or value <= 0.0:
        return 0.0
    return value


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


def _first_weekday(year: int, month: int) -> date:
    # MC projections have no exchange holiday calendar; first weekday is the closest proxy.
    day = date(year, month, 1)
    if day.weekday() == 5:
        day += timedelta(days=2)
    elif day.weekday() == 6:
        day += timedelta(days=1)
    return day


def _add_calendar_months(anchor: date, months: int) -> date:
    total = anchor.year * 12 + (anchor.month - 1) + months
    year, month_index = divmod(total, 12)
    month = month_index + 1
    last_day = calendar.monthrange(year, month)[1]
    return date(year, month, min(anchor.day, last_day))


def _horizon_cutoff(anchor: date, steps: int) -> date:
    return _add_calendar_months(anchor, steps) - timedelta(days=1)


def _calendar_month_starts(anchor: date, cutoff: date) -> list[date]:
    starts: list[date] = []
    month_offset = 1
    while True:
        total = anchor.year * 12 + (anchor.month - 1) + month_offset
        year, month_index = divmod(total, 12)
        day = _first_weekday(year, month_index + 1)
        if day >= cutoff:
            break
        starts.append(day)
        month_offset += 1
    return starts


def _add_weekdays(day: date, count: int) -> date:
    current = day
    remaining = count
    while remaining > 0:
        current += timedelta(days=1)
        if current.weekday() < 5:
            remaining -= 1
    return current


def _weekly_dca_events(anchor: date, dca: DcaConfig, cutoff: date) -> list[date]:
    events = [anchor] if dca.dca_on_start_date else []
    if dca.frequency == "weekly":
        days_to_monday = (7 - anchor.weekday()) % 7 or 7
        current = anchor + timedelta(days=days_to_monday)
        while current < cutoff:
            events.append(current)
            current += timedelta(days=7)
    elif dca.frequency == "biweekly":
        current = _add_weekdays(anchor, 10)
        while current < cutoff:
            events.append(current)
            current = _add_weekdays(current, 10)
    events.sort()
    return events


def _window_start_end(
    start_date: str | None, end_date: str | None
) -> tuple[date | None, date | None]:
    return (
        date.fromisoformat(start_date) if start_date is not None else None,
        date.fromisoformat(end_date) if end_date is not None else None,
    )


def _filter_window(
    events: list[date], start_date: str | None, end_date: str | None
) -> list[date]:
    window_start, window_end = _window_start_end(start_date, end_date)
    return [
        day
        for day in events
        if (window_start is None or day >= window_start)
        and (window_end is None or day <= window_end)
    ]


def _recurring_month_events(
    frequency: str, month_starts: list[date]
) -> list[date]:
    if frequency == "monthly":
        return list(month_starts)
    if frequency == "quarterly":
        return [day for day in month_starts if day.month in (1, 4, 7, 10)]
    if frequency == "annual":
        return [day for day in month_starts if day.month == 1]
    return []


def _dca_event_dates(
    anchor: date, dca: DcaConfig, cutoff: date
) -> list[date]:
    if dca.frequency == "none":
        return []
    if dca.frequency in ("weekly", "biweekly"):
        events = _weekly_dca_events(anchor, dca, cutoff)
    else:
        month_starts = _calendar_month_starts(anchor, cutoff)
        events = (
            [anchor] if dca.dca_on_start_date else []
        ) + _recurring_month_events(dca.frequency, month_starts)
    return _filter_window(events, dca.start_date, dca.end_date)


def _withdrawal_event_dates(
    anchor: date, withdrawal: WithdrawalConfig, cutoff: date
) -> list[date]:
    if withdrawal.frequency == "none":
        return []
    month_starts = _calendar_month_starts(anchor, cutoff)
    events = _recurring_month_events(withdrawal.frequency, month_starts)
    return _filter_window(events, withdrawal.start_date, withdrawal.end_date)


def _bucket_events(
    events: list[date], anchor: date, steps: int
) -> list[int]:
    buckets = [0] * steps
    for day in events:
        month_index = (day.year - anchor.year) * 12 + (day.month - anchor.month)
        buckets[min(max(month_index, 0), steps - 1)] += 1
    return buckets


def _dca_boost(dca: DcaConfig, portfolio_dd: np.ndarray, ref_dd: np.ndarray) -> np.ndarray:
    if not dca.drawdown_boost_tiers:
        return np.zeros_like(portfolio_dd)
    dd = portfolio_dd if dca.drawdown_boost_target == "portfolio" else ref_dd
    boost = np.zeros_like(dd)
    seen_thresholds: set[float] = set()
    unique_tiers: list[DrawdownBoostTier] = []
    for tier in dca.drawdown_boost_tiers:
        if tier.threshold in seen_thresholds:
            continue
        seen_thresholds.add(tier.threshold)
        unique_tiers.append(tier)
    for tier in sorted(unique_tiers, key=lambda item: item.threshold, reverse=True):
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
    all_returns = np.asarray(result.twr_daily_returns, dtype=float)
    source_length = len(all_returns)
    navs = np.asarray(result.nav_nominal, dtype=float) if result.nav_nominal else np.zeros(1)
    if req.initial_capital is not None:
        initial = float(req.initial_capital)
    elif navs[-1] > 0.0:
        initial = float(navs[-1])
    else:
        initial = float(config.initial_capital)
    active_start, active_last = active_window_bounds(result)
    active_end = min(active_last + 1, source_length)
    returns = (
        all_returns[active_start:active_end]
        if active_end > active_start
        else np.array([], dtype=float)
    )
    length = len(returns)
    if length == 0:
        if on_progress is not None:
            on_progress(1, 1)
        return _empty_result(req, initial)

    dca = req.dca or config.dca
    withdrawal = req.withdrawal or config.withdrawal
    cpi_all = _cpi_factors(market, config, req, source_length)
    ref_all = _ref_factors(market, dca, source_length)
    cpi_daily = cpi_all[active_start : active_start + length]
    ref_daily = ref_all[active_start : active_start + length]

    steps = req.horizon_years * 12
    days = steps * DAYS_PER_MONTH
    blocks = math.ceil(days / req.block_size)
    rng = np.random.default_rng(req.random_seed)
    indices = _bootstrap_indices(
        rng, length, blocks, req.num_simulations, req.block_size
    ).reshape(req.num_simulations, blocks * req.block_size)[:, :days]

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
    anchor_raw = (
        result.dates[active_start]
        if result.dates and active_start < len(result.dates)
        else config.start_date
    )
    try:
        anchor_date = date.fromisoformat(anchor_raw)
    except ValueError:
        anchor_date = date(1970, 1, 1)
    cutoff = _horizon_cutoff(anchor_date, steps)
    dca_units = (
        _bucket_events(_dca_event_dates(anchor_date, dca, cutoff), anchor_date, steps)
        if dca_active
        else [0] * steps
    )
    withdrawal_units = (
        _bucket_events(
            _withdrawal_event_dates(anchor_date, withdrawal, cutoff),
            anchor_date,
            steps,
        )
        if withdraw_period > 0.0
        else [0] * steps
    )

    for month in range(steps):
        _check_cancelled()
        year_index = month // 12

        if dca_active and dca_units[month] > 0:
            units = float(dca_units[month])
            if dca.step_up_mode == "fixed_pct":
                base = dca.base_amount * (1.0 + dca.step_up_rate) ** year_index
                amount = np.full(sims, base * units, dtype=float)
            elif dca.step_up_mode == "cpi":
                amount = dca.base_amount * units * cpi_level
            else:
                amount = np.full(sims, dca.base_amount * units, dtype=float)
            portfolio_dd = twr_level / twr_peak - 1.0
            ref_dd = ref_level / ref_peak - 1.0
            nav = nav + amount * (1.0 + _dca_boost(dca, portfolio_dd, ref_dd))

        if withdraw_period > 0.0:
            for _ in range(withdrawal_units[month]):
                if withdrawal.mode == "percent_of_portfolio":
                    payout = nav * (withdrawal.annual_rate * withdraw_period)
                else:
                    base = withdrawal.annual_amount * withdraw_period
                    payout = (
                        base * cpi_level
                        if withdrawal.cpi_adjusted
                        else np.full(sims, base)
                    )
                nav = np.maximum(nav - payout, 0.0)

        depletion_year = np.where(nav > 0.0, np.inf, depletion_year)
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
