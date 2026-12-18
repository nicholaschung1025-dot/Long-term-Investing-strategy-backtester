"""Rolling returns, calendar heatmap matrix, and historical crisis breakdown."""

from __future__ import annotations

from typing import Literal

import numpy as np
import pandas as pd
from pydantic import BaseModel

from .indicators import TRADING_DAYS

CRISIS_WINDOWS: list[tuple[str, str, str]] = [
    ("2000 Dot-Com Crash", "2000-03-24", "2002-10-09"),
    ("2008 Global Financial Crisis", "2007-10-09", "2009-03-09"),
    ("2020 COVID-19 Crash", "2020-02-19", "2020-03-23"),
    ("2022 Inflation & Rate Bear", "2022-01-03", "2022-10-12"),
]

_ROLLING_WINDOWS: dict[str, tuple[int, int]] = {
    "1Y": (1, int(TRADING_DAYS)),
    "3Y": (3, int(TRADING_DAYS * 3)),
    "5Y": (5, int(TRADING_DAYS * 5)),
    "10Y": (10, int(TRADING_DAYS * 10)),
}


class RollingWindowStats(BaseModel):
    window_years: int
    min: float
    p10: float
    median: float
    p90: float
    max: float
    positive_pct: float
    beating_benchmark_pct: float | None = None


class CalendarYearRow(BaseModel):
    year: int
    months: dict[int, float | None]
    annual_return: float


class CrisisStats(BaseModel):
    name: str
    start_date: str
    end_date: str
    overlap_start: str
    overlap_end: str
    total_return: float
    max_drawdown: float
    recovery_days: int | None
    benchmark_return: float | None = None
    excess_return: float | None = None


def _slice_window(
    series: pd.Series,
    idx: pd.DatetimeIndex,
    active_until: str | None,
    active_from: str | None = None,
) -> tuple[pd.Series, pd.DatetimeIndex]:
    if active_from is not None:
        mask = idx >= pd.Timestamp(active_from)
        series = series.loc[mask]
        idx = idx[mask]
    if active_until is not None:
        mask = idx <= pd.Timestamp(active_until)
        series = series.loc[mask]
        idx = idx[mask]
    return series, idx


def _slice_active(
    twr_daily: pd.Series,
    dates: pd.DatetimeIndex,
    active_until: str | None,
    active_from: str | None = None,
) -> tuple[pd.Series, pd.DatetimeIndex]:
    idx = pd.DatetimeIndex(dates)
    series = pd.Series(twr_daily.to_numpy(dtype=float), index=idx)
    return _slice_window(series, idx, active_until, active_from)


def _rolling_annualized(series: pd.Series, window_days: int, years: int) -> np.ndarray:
    growth = 1.0 + series.to_numpy(dtype=float)
    log_g = np.log(np.clip(growth, 1e-12, None))
    csum = np.concatenate(([0.0], np.cumsum(log_g)))
    window_log = csum[window_days:] - csum[:-window_days]
    return np.exp(window_log / float(years)) - 1.0


def compute_rolling_returns(
    twr_daily: pd.Series,
    dates: pd.DatetimeIndex,
    benchmark_twr_daily: pd.Series | None = None,
    active_until: str | None = None,
    active_from: str | None = None,
) -> dict[str, RollingWindowStats | Literal["insufficient_history"]]:
    # 計算 1Y / 3Y / 5Y / 10Y 滾動年化 TWR 分位數，資料長度不足時回傳 "insufficient_history"
    series, idx = _slice_active(twr_daily, dates, active_until, active_from)
    bench_series: pd.Series | None = None
    if benchmark_twr_daily is not None:
        bench_series = pd.Series(
            benchmark_twr_daily.to_numpy(dtype=float), index=pd.DatetimeIndex(dates)
        ).reindex(idx).fillna(0.0)

    out: dict[str, RollingWindowStats | Literal["insufficient_history"]] = {}
    for label, (years, n_days) in _ROLLING_WINDOWS.items():
        if len(series) < n_days:
            out[label] = "insufficient_history"
            continue
        ann = _rolling_annualized(series, n_days, years)
        beating_pct: float | None = None
        if bench_series is not None and len(bench_series) == len(series):
            bench_ann = _rolling_annualized(bench_series, n_days, years)
            beating_pct = float(np.mean(ann > bench_ann) * 100.0)

        out[label] = RollingWindowStats(
            window_years=years,
            min=float(np.min(ann)),
            p10=float(np.percentile(ann, 10)),
            median=float(np.percentile(ann, 50)),
            p90=float(np.percentile(ann, 90)),
            max=float(np.max(ann)),
            positive_pct=float(np.mean(ann > 0.0) * 100.0),
            beating_benchmark_pct=beating_pct,
        )
    return out


def compute_calendar_matrix(
    twr_daily: pd.Series,
    dates: pd.DatetimeIndex,
    active_until: str | None = None,
    active_from: str | None = None,
) -> list[CalendarYearRow]:
    if len(dates) == 0:
        return []
    idx = pd.DatetimeIndex(dates)
    series = pd.Series(twr_daily.to_numpy(dtype=float), index=idx)
    series, idx = _slice_window(series, idx, active_until, active_from)
    if len(idx) == 0:
        return []
    monthly = (1.0 + series).groupby([idx.year, idx.month]).prod() - 1.0
    yearly = (1.0 + series).groupby(idx.year).prod() - 1.0

    rows: list[CalendarYearRow] = []
    for year in sorted({int(y) for y in idx.year}):
        months = {
            month: (float(monthly.loc[(year, month)]) if (year, month) in monthly.index else None)
            for month in range(1, 13)
        }
        rows.append(
            CalendarYearRow(
                year=year,
                months=months,
                annual_return=float(yearly.loc[year]),
            )
        )
    return rows


def compute_crisis_breakdown(
    twr_daily: pd.Series,
    dates: pd.DatetimeIndex,
    benchmark_twr_daily: pd.Series | None = None,
    active_until: str | None = None,
    active_from: str | None = None,
) -> list[CrisisStats]:
    # 針對四大歷史危機區間（Dot-Com / GFC / COVID / 2022 升息熊市）統計區間報酬、回撤與創新高天數
    if len(dates) == 0:
        return []
    idx = pd.DatetimeIndex(dates)
    series = pd.Series(twr_daily.to_numpy(dtype=float), index=idx)
    bench_series: pd.Series | None = None
    if benchmark_twr_daily is not None:
        bench_series = pd.Series(
            benchmark_twr_daily.to_numpy(dtype=float), index=idx
        )
    series, idx = _slice_window(series, idx, active_until, active_from)
    if len(idx) == 0:
        return []
    if bench_series is not None:
        bench_series = bench_series.reindex(idx)

    cum_full = (1.0 + series).cumprod()
    results: list[CrisisStats] = []

    for name, c_start, c_end in CRISIS_WINDOWS:
        ts_start = pd.Timestamp(c_start)
        ts_end = pd.Timestamp(c_end)
        mask = (idx >= ts_start) & (idx <= ts_end)
        if not mask.any():
            continue

        sub = series.loc[mask]
        sub_dates = idx[mask]
        total_ret = float((1.0 + sub).prod() - 1.0)

        sub_cum = (1.0 + sub).cumprod()
        sub_peaks = sub_cum.cummax().clip(lower=1.0)
        sub_dd = sub_cum / sub_peaks - 1.0
        mdd = float(sub_dd.min())

        # Recovery: from the trough back to the highest peak reached before the trough
        # (including pre-crisis history and any new highs inside the crisis window).
        trough_date = sub_dd.idxmin()
        trough_pos = int(idx.get_loc(trough_date))
        recovery_days: int | None = None
        if mdd < -1e-12:
            recovery_target = max(
                1.0, float(cum_full.iloc[: trough_pos + 1].max())
            )
            for pos in range(trough_pos + 1, len(cum_full)):
                if float(cum_full.iloc[pos]) >= recovery_target - 1e-12:
                    recovery_days = pos - trough_pos
                    break

        bench_ret: float | None = None
        excess_ret: float | None = None
        if bench_series is not None:
            bench_ret = float((1.0 + bench_series.loc[mask]).prod() - 1.0)
            excess_ret = total_ret - bench_ret

        results.append(
            CrisisStats(
                name=name,
                start_date=c_start,
                end_date=c_end,
                overlap_start=sub_dates[0].strftime("%Y-%m-%d"),
                overlap_end=sub_dates[-1].strftime("%Y-%m-%d"),
                total_return=total_ret,
                max_drawdown=mdd,
                recovery_days=recovery_days,
                benchmark_return=bench_ret,
                excess_return=excess_ret,
            )
        )
    return results
