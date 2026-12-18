"""Portfolio performance metrics: TWR, Nominal/Real XIRR, MDD, Sharpe, Sortino, Ulcer."""

from __future__ import annotations

import math
from typing import TYPE_CHECKING

import numpy as np
import pandas as pd
from pydantic import BaseModel
from scipy.optimize import brentq

from .indicators import TRADING_DAYS

if TYPE_CHECKING:
    from .simulator import MarketFrame, SimulationResult


class MetricsSummary(BaseModel):
    ending_value_nominal: float
    ending_value_real: float
    total_contributed: float
    total_withdrawn: float
    net_profit_nominal: float
    gross_dividends: float
    dividend_tax_paid: float
    net_dividends: float
    total_fees_slippage: float
    annualized_turnover: float
    twr_total_nominal: float
    twr_cagr_nominal: float
    twr_total_real: float
    twr_cagr_real: float
    xirr_nominal: float | None
    xirr_real: float | None
    annualized_volatility: float
    max_drawdown: float
    mdd_peak_date: str | None
    mdd_trough_date: str | None
    mdd_recovery_date: str | None
    max_underwater_days: int
    sharpe_ratio: float | None
    sortino_ratio: float | None
    calmar_ratio: float | None
    ulcer_index: float
    best_year: tuple[int, float] | None
    worst_year: tuple[int, float] | None
    positive_months_pct: float
    daily_pnl_variance: float = 0.0
    daily_pnl_std: float = 0.0
    daily_return_variance: float = 0.0
    cvar_95: float = 0.0
    return_skewness: float | None = None
    active_until: str | None
    depleted_date: str | None


class MonthlyReturnEntry(BaseModel):
    year: int
    month: int
    return_pct: float


def active_window_bounds(result: SimulationResult) -> tuple[int, int]:
    """Return inclusive ``(first_active, last_active)`` index pair for a result."""
    if not result.dates:
        return 0, -1
    first_active = 0
    for i, nav in enumerate(result.nav_nominal):
        cashflow = result.external_cashflows[i] if i < len(result.external_cashflows) else 0.0
        if nav > 0.0 or abs(cashflow) > 0.0:
            first_active = i
            break
    last_active = len(result.dates) - 1
    if result.depleted_date is not None and result.depleted_date in result.dates:
        last_active = result.dates.index(result.depleted_date)
    return first_active, last_active


def compute_monthly_returns(
    dates: pd.DatetimeIndex,
    nav_series: pd.Series,
    *,
    twr_returns: pd.Series | None = None,
) -> list[MonthlyReturnEntry]:
    """Calendar-month returns, in percent, using TWR when supplied."""
    date_idx = pd.DatetimeIndex(dates)
    if len(date_idx) == 0 or nav_series is None or len(nav_series) == 0:
        return []
    if twr_returns is not None and len(twr_returns) == len(date_idx):
        returns = pd.to_numeric(pd.Series(twr_returns), errors="coerce").astype(float)
        returns.index = date_idx
        frame = pd.DataFrame(
            {
                "ret": returns.to_numpy(dtype=float),
                "year": date_idx.year,
                "month": date_idx.month,
            },
            index=date_idx,
        ).sort_index()
        entries: list[MonthlyReturnEntry] = []
        for (year, month), group in frame.groupby(["year", "month"], sort=True):
            values = group["ret"].to_numpy(dtype=float)
            if values.size == 0 or not np.isfinite(values).all():
                continue
            return_pct = (float(np.prod(1.0 + values)) - 1.0) * 100.0
            if math.isfinite(return_pct):
                entries.append(
                    MonthlyReturnEntry(
                        year=int(year),
                        month=int(month),
                        return_pct=float(return_pct),
                    )
                )
        return entries
    nav = pd.to_numeric(pd.Series(nav_series), errors="coerce").astype(float)
    if len(nav) == len(date_idx):
        nav.index = date_idx
    else:
        nav = nav.reindex(date_idx)
    frame = pd.DataFrame(
        {
            "nav": nav.to_numpy(dtype=float),
            "year": date_idx.year,
            "month": date_idx.month,
        },
        index=date_idx,
    ).sort_index()

    entries: list[MonthlyReturnEntry] = []
    previous_month_end: float | None = None
    for (year, month), group in frame.groupby(["year", "month"], sort=True):
        values = group["nav"]
        month_end = float(values.iloc[-1])
        if previous_month_end is None:
            base = float(values.iloc[0])
        else:
            base = previous_month_end
        previous_month_end = month_end

        if not math.isfinite(base) or base <= 0.0 or not math.isfinite(month_end):
            continue
        return_pct = (month_end / base - 1.0) * 100.0
        if not math.isfinite(return_pct):
            continue
        entries.append(
            MonthlyReturnEntry(
                year=int(year),
                month=int(month),
                return_pct=float(return_pct),
            )
        )
    return entries


def compute_xirr(cashflows: list[tuple[pd.Timestamp, float]]) -> float | None:
    """Solve IRR via Brent's method; contributions negative, payouts/terminal positive."""
    filtered = [(ts, float(cf)) for ts, cf in cashflows if abs(cf) > 1e-12]
    if len(filtered) < 2:
        return None
    has_pos = any(cf > 0.0 for _, cf in filtered)
    has_neg = any(cf < 0.0 for _, cf in filtered)
    if not (has_pos and has_neg):
        return None

    filtered.sort(key=lambda item: item[0])
    d0 = filtered[0][0]
    years = np.array([(ts - d0).days / 365.25 for ts, _ in filtered], dtype=float)
    amounts = np.array([cf for _, cf in filtered], dtype=float)

    def npv(rate: float) -> float:
        return float(np.sum(amounts / np.power(1.0 + rate, years)))

    lo, hi = -0.9999, 100.0
    try:
        f_lo = npv(lo)
        f_hi = npv(hi)
    except (OverflowError, ZeroDivisionError, FloatingPointError):
        return None

    if not (math.isfinite(f_lo) and math.isfinite(f_hi)) or f_lo * f_hi > 0.0:
        return None
    try:
        root = float(brentq(npv, lo, hi, maxiter=200, xtol=1e-9))
    except ValueError:
        return None
    return root if math.isfinite(root) else None


def _drawdown_stats(
    twr_series: pd.Series, dates: list[str]
) -> tuple[float, str | None, str | None, str | None, int, float]:
    if twr_series.empty:
        return 0.0, None, None, None, 0, 0.0
    cum = (1.0 + twr_series).cumprod()
    peaks = cum.cummax().clip(lower=1.0)
    dd = cum / peaks - 1.0
    ulcer = float(np.sqrt(np.mean(np.square(dd.to_numpy(dtype=float)))))

    trough_pos = int(np.argmin(dd.to_numpy(dtype=float)))
    mdd = float(dd.iloc[trough_pos])
    if mdd >= -1e-12:
        return 0.0, dates[0], dates[0], dates[0], 0, ulcer

    peak_val = float(peaks.iloc[trough_pos])
    peak_candidates = np.where(cum.iloc[: trough_pos + 1].to_numpy(dtype=float) >= peak_val - 1e-12)[0]
    peak_pos = int(peak_candidates[-1]) if len(peak_candidates) else 0

    recovery_date: str | None = None
    for pos in range(trough_pos + 1, len(cum)):
        if float(cum.iloc[pos]) >= peak_val - 1e-12:
            recovery_date = dates[pos]
            break

    max_uw = 0
    current_uw = 0
    for val in dd.to_numpy(dtype=float):
        if val < -1e-12:
            current_uw += 1
            if current_uw > max_uw:
                max_uw = current_uw
        else:
            current_uw = 0

    return mdd, dates[peak_pos], dates[trough_pos], recovery_date, max_uw, ulcer


def compute_metrics(
    result: SimulationResult,
    market: MarketFrame,
    *,
    initial_capital: float = 0.0,
) -> MetricsSummary:
    if not result.dates:
        return MetricsSummary(
            ending_value_nominal=0.0,
            ending_value_real=0.0,
            total_contributed=result.total_contributed,
            total_withdrawn=result.total_withdrawn,
            net_profit_nominal=0.0,
            gross_dividends=result.gross_dividends,
            dividend_tax_paid=result.dividend_tax_paid,
            net_dividends=result.net_dividends,
            total_fees_slippage=result.total_fees_slippage,
            annualized_turnover=result.annualized_turnover,
            twr_total_nominal=0.0,
            twr_cagr_nominal=0.0,
            twr_total_real=0.0,
            twr_cagr_real=0.0,
            xirr_nominal=None,
            xirr_real=None,
            annualized_volatility=0.0,
            max_drawdown=0.0,
            mdd_peak_date=None,
            mdd_trough_date=None,
            mdd_recovery_date=None,
            max_underwater_days=0,
            sharpe_ratio=None,
            sortino_ratio=None,
            calmar_ratio=None,
            ulcer_index=0.0,
            best_year=None,
            worst_year=None,
            positive_months_pct=0.0,
            daily_pnl_variance=0.0,
            daily_pnl_std=0.0,
            daily_return_variance=0.0,
            cvar_95=0.0,
            return_skewness=None,
            active_until=result.active_until,
            depleted_date=result.depleted_date,
        )

    dates_idx = pd.DatetimeIndex(result.dates)
    start = market.effective_start_idx
    cpi_slice = market.cpi_index.iloc[start : start + len(result.dates)].astype(float).to_numpy()
    rf_slice = market.tbill_rate.iloc[start : start + len(result.dates)].astype(float).to_numpy()

    # Active slice: from first positive-invested day through depleted_date (if depleted)
    first_active, last_active = active_window_bounds(result)

    act_dates = result.dates[first_active : last_active + 1]
    act_dates_idx = dates_idx[first_active : last_active + 1]
    act_twr = np.array(result.twr_daily_returns[first_active : last_active + 1], dtype=float)
    act_cpi = cpi_slice[first_active : last_active + 1]
    act_rf_annual = rf_slice[first_active : last_active + 1]

    # Real daily TWR returns so (1 + twr_real) == (1 + twr_nom) / (cpi_end / cpi_start)
    cpi_factors = np.ones_like(act_cpi)
    if len(act_cpi) > 1:
        prev_cpi = np.where(act_cpi[:-1] > 0.0, act_cpi[:-1], 1.0)
        cpi_factors[1:] = np.where(act_cpi[1:] > 0.0, act_cpi[1:] / prev_cpi, 1.0)
    # 計算時間加權報酬（TWR）：依 CPI 平減得到實質日報酬，並推算總報酬與年化 CAGR
    act_twr_real = (1.0 + act_twr) / cpi_factors - 1.0

    twr_total_nom = float(np.prod(1.0 + act_twr) - 1.0) if len(act_twr) else 0.0
    twr_total_real = float(np.prod(1.0 + act_twr_real) - 1.0) if len(act_twr_real) else 0.0

    cal_days = max((act_dates_idx[-1] - act_dates_idx[0]).days, 1) if len(act_dates_idx) >= 2 else 1
    years_cal = cal_days / 365.25
    twr_cagr_nom = (
        float((1.0 + twr_total_nom) ** (1.0 / years_cal) - 1.0)
        if 1.0 + twr_total_nom > 0.0
        else -1.0
    )
    twr_cagr_real = (
        float((1.0 + twr_total_real) ** (1.0 / years_cal) - 1.0)
        if 1.0 + twr_total_real > 0.0
        else -1.0
    )

    # Volatility, Sharpe, Sortino
    vol = float(np.std(act_twr, ddof=1) * math.sqrt(TRADING_DAYS)) if len(act_twr) >= 2 else 0.0
    rf_daily = (1.0 + np.clip(act_rf_annual, 0.0, None)) ** (1.0 / TRADING_DAYS) - 1.0
    excess = act_twr - rf_daily
    excess_std = float(np.std(excess, ddof=1)) if len(excess) >= 2 else 0.0
    sharpe = (
        float(np.mean(excess) / excess_std * math.sqrt(TRADING_DAYS))
        if excess_std > 1e-12
        else None
    )
    downside = np.minimum(excess, 0.0)
    downside_dev = float(np.sqrt(np.mean(np.square(downside)))) if len(downside) else 0.0
    sortino = (
        float(np.mean(excess) / downside_dev * math.sqrt(TRADING_DAYS))
        if downside_dev > 1e-12
        else None
    )

    act_twr_series = pd.Series(act_twr, index=act_dates_idx, dtype=float)
    mdd, peak_d, trough_d, rec_d, max_uw, ulcer = _drawdown_stats(act_twr_series, act_dates)
    calmar = float(twr_cagr_nom / abs(mdd)) if abs(mdd) > 1e-12 else None

    # Calendar year & monthly summaries
    yearly_returns = (1.0 + act_twr_series).groupby(act_dates_idx.year).prod() - 1.0
    best_year = None
    worst_year = None
    if not yearly_returns.empty:
        best_yr = int(yearly_returns.idxmax())
        worst_yr = int(yearly_returns.idxmin())
        best_year = (best_yr, float(yearly_returns.loc[best_yr]))
        worst_year = (worst_yr, float(yearly_returns.loc[worst_yr]))

    monthly_returns = (1.0 + act_twr_series).groupby(act_dates_idx.to_period("M")).prod() - 1.0
    pos_months_pct = (
        float((monthly_returns > 0.0).mean() * 100.0) if not monthly_returns.empty else 0.0
    )

    # Infer initial_capital if omitted by caller: total_contributed - sum(positive external_cashflows)
    inferred_init = (
        initial_capital
        if initial_capital > 0.0
        else max(0.0, result.total_contributed - sum(max(0.0, cf) for cf in result.external_cashflows))
    )

    # Dollar P/L variance over active window excluding external DCA/withdrawal cashflows
    daily_pnl = np.empty(last_active - first_active + 1, dtype=float)
    for offset, idx in enumerate(range(first_active, last_active + 1)):
        prev_nav = inferred_init if idx == 0 else result.nav_nominal[idx - 1]
        daily_pnl[offset] = result.nav_nominal[idx] - prev_nav - result.external_cashflows[idx]
    daily_pnl_var = float(np.var(daily_pnl, ddof=1)) if len(daily_pnl) >= 2 else 0.0
    daily_pnl_std = math.sqrt(max(daily_pnl_var, 0.0))

    # Return-space variance, 95% Historical CVaR (Expected Shortfall), and unbiased skewness
    n_ret = len(act_twr)
    daily_ret_var = float(np.var(act_twr, ddof=1)) if n_ret >= 2 else 0.0
    if n_ret >= 1:
        sorted_twr = np.sort(act_twr)
        tail_k = max(1, int(math.floor(n_ret * 0.05)))
        cvar_95 = float(np.mean(sorted_twr[:tail_k]))
    else:
        cvar_95 = 0.0
    return_skew: float | None = None
    if n_ret >= 3:
        ret_std = float(np.std(act_twr, ddof=1))
        if ret_std > 1e-12:
            return_skew = float(
                (n_ret / ((n_ret - 1) * (n_ret - 2)))
                * np.sum(np.power((act_twr - float(np.mean(act_twr))) / ret_std, 3))
            )

    # XIRR (Nominal & Real)
    # 計算金額加權報酬（XIRR）：由投資人視角列出所有外部流入（負號）與流出／期末淨值（正號）
    cf_nom: list[tuple[pd.Timestamp, float]] = []
    cf_real: list[tuple[pd.Timestamp, float]] = []
    cpi0 = float(cpi_slice[0]) if cpi_slice[0] > 0.0 else 1.0

    for i, ts in enumerate(dates_idx):
        day_cf = result.external_cashflows[i]
        if i == 0:
            day_cf += inferred_init
        if abs(day_cf) > 1e-12:
            # Investor perspective: inflow to portfolio is negative, withdrawal is positive
            cf_nom.append((ts, -day_cf))
            cpi_rel = (float(cpi_slice[i]) / cpi0) if cpi_slice[i] > 0.0 else 1.0
            cf_real.append((ts, -day_cf / cpi_rel))

    end_ts = dates_idx[-1]
    end_nom = result.nav_nominal[-1]
    end_real = result.nav_real[-1]
    if end_nom > 0.0 or result.depleted_date is not None:
        cf_nom.append((end_ts, end_nom))
        cf_real.append((end_ts, end_real))

    xirr_nom = compute_xirr(cf_nom)
    xirr_real = compute_xirr(cf_real)

    return MetricsSummary(
        ending_value_nominal=end_nom,
        ending_value_real=end_real,
        total_contributed=result.total_contributed,
        total_withdrawn=result.total_withdrawn,
        net_profit_nominal=end_nom + result.total_withdrawn - result.total_contributed,
        gross_dividends=result.gross_dividends,
        dividend_tax_paid=result.dividend_tax_paid,
        net_dividends=result.net_dividends,
        total_fees_slippage=result.total_fees_slippage,
        annualized_turnover=result.annualized_turnover,
        twr_total_nominal=twr_total_nom,
        twr_cagr_nominal=twr_cagr_nom,
        twr_total_real=twr_total_real,
        twr_cagr_real=twr_cagr_real,
        xirr_nominal=xirr_nom,
        xirr_real=xirr_real,
        annualized_volatility=vol,
        max_drawdown=mdd,
        mdd_peak_date=peak_d,
        mdd_trough_date=trough_d,
        mdd_recovery_date=rec_d,
        max_underwater_days=max_uw,
        sharpe_ratio=sharpe,
        sortino_ratio=sortino,
        calmar_ratio=calmar,
        ulcer_index=ulcer,
        best_year=best_year,
        worst_year=worst_year,
        positive_months_pct=pos_months_pct,
        daily_pnl_variance=daily_pnl_var,
        daily_pnl_std=daily_pnl_std,
        daily_return_variance=daily_ret_var,
        cvar_95=cvar_95,
        return_skewness=return_skew,
        active_until=result.active_until,
        depleted_date=result.depleted_date,
    )
