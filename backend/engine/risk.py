"""Portfolio risk analytics: VaR/CVaR estimates and currency exposure."""

from __future__ import annotations

import math
from typing import TYPE_CHECKING

import numpy as np
from pydantic import BaseModel
from scipy.stats import norm

from .indicators import CASH_SYMBOL, TRADING_DAYS
from .metrics import active_window_bounds

if TYPE_CHECKING:
    from .simulator import MarketFrame, SimulationResult


class VarMethodEstimate(BaseModel):
    var_95: float
    cvar_95: float
    var_99: float
    cvar_99: float


class RiskVaRReport(BaseModel):
    historical: VarMethodEstimate
    parametric_cov: VarMethodEstimate
    monte_carlo: VarMethodEstimate
    cov_vol_daily: float
    cov_vol_annual: float
    sample_size: int


class CurrencyExposureEntry(BaseModel):
    currency: str
    ending_weight: float
    average_weight: float
    fx_return_total: float


class FxExposureReport(BaseModel):
    base_currency: str
    exposures: list[CurrencyExposureEntry]
    total_return_base: float
    estimated_local_return: float
    estimated_fx_contribution: float


def _active_end_index(dates: list[str], active_until: str | None) -> int:
    if not dates:
        return 0
    if active_until is None:
        return len(dates)
    try:
        return dates.index(active_until) + 1
    except ValueError:
        return len(dates)


def _finite_active_returns(sim: SimulationResult) -> np.ndarray:
    start, last = active_window_bounds(sim)
    end = min(last + 1, len(sim.twr_daily_returns))
    if end <= start:
        return np.array([], dtype=float)
    arr = np.asarray(sim.twr_daily_returns[start:end], dtype=float)
    return arr[np.isfinite(arr)]


def _fallback_vol(active_twr: np.ndarray) -> float:
    if active_twr.size < 2:
        return 0.0
    vol = float(np.std(active_twr, ddof=1))
    return vol if math.isfinite(vol) and vol >= 0.0 else 0.0


def _sanitized_estimate(var_95: float, cvar_95: float, var_99: float, cvar_99: float) -> VarMethodEstimate:
    values = []
    for value in (var_95, cvar_95, var_99, cvar_99):
        f = float(value)
        values.append(f if math.isfinite(f) else 0.0)
    v95, c95, v99, c99 = values
    v99 = min(v99, v95)
    c95 = min(c95, v95)
    c99 = min(c99, v99)
    return VarMethodEstimate(var_95=v95, cvar_95=c95, var_99=v99, cvar_99=c99)


def _zero_report(sample_size: int) -> RiskVaRReport:
    zero = VarMethodEstimate(var_95=0.0, cvar_95=0.0, var_99=0.0, cvar_99=0.0)
    return RiskVaRReport(
        historical=zero.model_copy(),
        parametric_cov=zero.model_copy(),
        monte_carlo=zero.model_copy(),
        cov_vol_daily=0.0,
        cov_vol_annual=0.0,
        sample_size=sample_size,
    )


def compute_portfolio_cov_vol(
    sim: SimulationResult, market: MarketFrame
) -> tuple[float, np.ndarray | None, np.ndarray | None, np.ndarray | None]:
    active_twr = _finite_active_returns(sim)
    active_start, active_last = active_window_bounds(sim)
    active_end = min(active_last + 1, len(sim.dates))
    active_len = max(active_end - active_start, 0)
    if active_len < 2:
        return _fallback_vol(active_twr), None, None, None

    weights_history = sim.weights_history or {}
    ending_weights: dict[str, float] = {}
    for symbol, series in weights_history.items():
        if symbol == CASH_SYMBOL or symbol not in market.symbols:
            continue
        if not series:
            continue
        idx = min(active_end, len(series)) - 1
        if idx < 0:
            continue
        try:
            weight = float(series[idx])
        except (TypeError, ValueError):
            continue
        if math.isfinite(weight) and weight > 0.0:
            ending_weights[symbol] = weight

    if not ending_weights:
        return _fallback_vol(active_twr), None, None, None

    symbols = sorted(ending_weights)
    start = max(int(market.effective_start_idx), 0) + active_start
    returns_list: list[np.ndarray] = []
    for symbol in symbols:
        close = market.symbols[symbol].close
        if len(close) < start + active_len:
            return _fallback_vol(active_twr), None, None, None
        prices = np.asarray(close.iloc[start : start + active_len], dtype=float)
        if prices.size < 2:
            return _fallback_vol(active_twr), None, None, None
        with np.errstate(divide="ignore", invalid="ignore"):
            asset_returns = prices[1:] / prices[:-1] - 1.0
        asset_returns = np.where(np.isfinite(asset_returns), asset_returns, 0.0)
        returns_list.append(asset_returns)

    returns_matrix = np.column_stack(returns_list).astype(float)
    if returns_matrix.shape[0] < 2:
        return _fallback_vol(active_twr), None, None, None

    n_assets = len(symbols)
    cov = np.atleast_2d(np.cov(returns_matrix, rowvar=False, ddof=1)).astype(float)
    if cov.shape != (n_assets, n_assets):
        cov = cov.reshape((n_assets, n_assets))
    mean_vec = np.mean(returns_matrix, axis=0).astype(float)
    w = np.asarray([ending_weights[symbol] for symbol in symbols], dtype=float)
    if not (np.all(np.isfinite(cov)) and np.all(np.isfinite(mean_vec)) and np.all(np.isfinite(w))):
        return _fallback_vol(active_twr), None, None, None

    cov_vol_daily = float(np.sqrt(max(0.0, float(w @ cov @ w))))
    if not math.isfinite(cov_vol_daily):
        return _fallback_vol(active_twr), None, None, None
    return cov_vol_daily, w, mean_vec, cov


def _is_psd(matrix: np.ndarray) -> bool:
    if matrix.ndim != 2 or matrix.shape[0] != matrix.shape[1] or matrix.shape[0] == 0:
        return False
    if not np.all(np.isfinite(matrix)):
        return False
    try:
        eigvals = np.linalg.eigvalsh(0.5 * (matrix + matrix.T))
    except np.linalg.LinAlgError:
        return False
    scale = max(1.0, float(np.max(np.abs(eigvals))))
    return bool(np.min(eigvals) >= -1e-8 * scale)


def compute_risk_var_report(
    sim: SimulationResult,
    market: MarketFrame,
    *,
    mc_simulations: int = 10_000,
    seed: int = 42,
) -> RiskVaRReport:
    active_twr = _finite_active_returns(sim)
    sample_size = int(active_twr.size)
    if sample_size < 2:
        return _zero_report(sample_size)

    # Historical simulation
    hist_var_95 = float(np.quantile(active_twr, 0.05))
    hist_var_99 = float(np.quantile(active_twr, 0.01))
    tail_95 = active_twr[active_twr <= hist_var_95]
    tail_99 = active_twr[active_twr <= hist_var_99]
    hist_cvar_95 = float(np.mean(tail_95)) if tail_95.size else hist_var_95
    hist_cvar_99 = float(np.mean(tail_99)) if tail_99.size else hist_var_99
    historical = _sanitized_estimate(hist_var_95, hist_cvar_95, hist_var_99, hist_cvar_99)

    # Parametric variance-covariance
    cov_vol_daily, w, mean_vec, cov = compute_portfolio_cov_vol(sim, market)
    if not math.isfinite(cov_vol_daily) or cov_vol_daily < 0.0:
        cov_vol_daily = 0.0
    mu = float(np.mean(active_twr))
    sigma = float(cov_vol_daily)
    if sigma <= 1e-15:
        par_var_95 = par_cvar_95 = par_var_99 = par_cvar_99 = mu
    else:
        z95 = float(norm.ppf(0.05))
        z99 = float(norm.ppf(0.01))
        par_var_95 = mu + sigma * z95
        par_cvar_95 = mu - sigma * float(norm.pdf(z95)) / 0.05
        par_var_99 = mu + sigma * z99
        par_cvar_99 = mu - sigma * float(norm.pdf(z99)) / 0.01
    parametric_cov = _sanitized_estimate(par_var_95, par_cvar_95, par_var_99, par_cvar_99)

    # Monte Carlo simulation
    rng = np.random.default_rng(seed)
    n_sims = max(int(mc_simulations), 1)
    covariance_usable = (
        w is not None
        and mean_vec is not None
        and cov is not None
        and w.ndim == 1
        and mean_vec.ndim == 1
        and cov.ndim == 2
        and cov.shape == (w.size, w.size)
        and mean_vec.shape == (w.size,)
        and np.all(np.isfinite(w))
        and np.all(np.isfinite(mean_vec))
        and _is_psd(cov)
    )
    if covariance_usable:
        cov_sym = 0.5 * (cov + cov.T)
        try:
            min_eig = float(np.min(np.linalg.eigvalsh(cov_sym)))
        except np.linalg.LinAlgError:
            min_eig = 0.0
        jitter = 1e-12 * np.eye(cov_sym.shape[0])
        if min_eig < 0.0:
            jitter = jitter + (-min_eig + 1e-15) * np.eye(cov_sym.shape[0])
        draws = (
            rng.multivariate_normal(
                mean_vec, cov_sym + jitter, size=n_sims, method="eigh"
            )
            @ w
        )
    else:
        draws = rng.normal(mu, sigma, size=n_sims)
    draws_arr = np.asarray(draws, dtype=float).reshape(-1)
    draws_arr = draws_arr[np.isfinite(draws_arr)]
    if draws_arr.size == 0:
        draws_arr = np.array([mu], dtype=float)
    mc_var_95 = float(np.quantile(draws_arr, 0.05))
    mc_var_99 = float(np.quantile(draws_arr, 0.01))
    mc_tail_95 = draws_arr[draws_arr <= mc_var_95]
    mc_tail_99 = draws_arr[draws_arr <= mc_var_99]
    mc_cvar_95 = float(np.mean(mc_tail_95)) if mc_tail_95.size else mc_var_95
    mc_cvar_99 = float(np.mean(mc_tail_99)) if mc_tail_99.size else mc_var_99
    monte_carlo = _sanitized_estimate(mc_var_95, mc_cvar_95, mc_var_99, mc_cvar_99)

    cov_vol_annual = cov_vol_daily * math.sqrt(TRADING_DAYS)
    if not math.isfinite(cov_vol_annual):
        cov_vol_annual = 0.0
    return RiskVaRReport(
        historical=historical,
        parametric_cov=parametric_cov,
        monte_carlo=monte_carlo,
        cov_vol_daily=cov_vol_daily,
        cov_vol_annual=cov_vol_annual,
        sample_size=sample_size,
    )


def _aligned_fx_values(
    market: MarketFrame, symbol: str, active_len: int
) -> np.ndarray | None:
    frame = market.symbols.get(symbol)
    if frame is None or frame.fx_rate is None or active_len <= 0:
        return None
    start = max(int(market.effective_start_idx), 0)
    fx_rate = frame.fx_rate
    if len(fx_rate) < start + active_len:
        return None
    try:
        values = np.asarray(fx_rate.iloc[start : start + active_len], dtype=float)
    except (TypeError, ValueError):
        return None
    return values


def _compound_returns(returns: np.ndarray) -> float:
    if returns.size == 0:
        return 0.0
    vals = np.asarray(returns, dtype=float)
    vals = np.where(np.isfinite(vals), vals, 0.0)
    try:
        total = float(np.prod(1.0 + vals) - 1.0)
    except (FloatingPointError, OverflowError):
        return 0.0
    return total if math.isfinite(total) else 0.0


def compute_fx_exposure_report(sim: SimulationResult, market: MarketFrame) -> FxExposureReport:
    base_currency = str(market.base_currency)
    base_norm = base_currency.strip().upper()
    active_len = min(_active_end_index(sim.dates, sim.active_until), len(sim.dates))
    if active_len <= 0 or not sim.weights_history:
        return FxExposureReport(
            base_currency=base_currency,
            exposures=[],
            total_return_base=0.0,
            estimated_local_return=0.0,
            estimated_fx_contribution=0.0,
        )

    weights_history = sim.weights_history or {}
    symbol_currency: dict[str, str] = {}
    currency_symbols: dict[str, list[str]] = {}
    for symbol in weights_history:
        if symbol == CASH_SYMBOL:
            currency = base_currency
        else:
            frame = market.symbols.get(symbol)
            raw_currency = frame.currency if frame is not None else None
            currency = str(raw_currency).strip().upper() if raw_currency else base_currency
            if not currency:
                currency = base_currency
        symbol_currency[symbol] = currency
        currency_symbols.setdefault(currency, []).append(symbol)

    currencies = sorted(currency_symbols)
    daily_weights = {ccy: np.zeros(active_len, dtype=float) for ccy in currencies}
    for symbol, series in weights_history.items():
        ccy = symbol_currency[symbol]
        if not series:
            continue
        count = min(active_len, len(series))
        try:
            arr = np.asarray(series[:count], dtype=float)
        except (TypeError, ValueError):
            continue
        arr = np.where(np.isfinite(arr), arr, 0.0)
        daily_weights[ccy][:count] += arr

    exposures: list[CurrencyExposureEntry] = []
    for ccy in currencies:
        weights_arr = daily_weights[ccy]
        ending_weight = float(weights_arr[-1])
        average_weight = float(np.mean(weights_arr))
        if ccy.strip().upper() == base_norm:
            fx_return_total = 0.0
        else:
            fx_return_total = 0.0
            for symbol in currency_symbols[ccy]:
                fx_vals = _aligned_fx_values(market, symbol, active_len)
                if fx_vals is None or fx_vals.size == 0:
                    continue
                first = float(fx_vals[0])
                last = float(fx_vals[-1])
                if math.isfinite(first) and math.isfinite(last) and first > 0.0:
                    fx_return_total = last / first - 1.0
                    break
        if not math.isfinite(ending_weight):
            ending_weight = 0.0
        if not math.isfinite(average_weight):
            average_weight = 0.0
        if not math.isfinite(fx_return_total):
            fx_return_total = 0.0
        exposures.append(
            CurrencyExposureEntry(
                currency=ccy,
                ending_weight=ending_weight,
                average_weight=average_weight,
                fx_return_total=fx_return_total,
            )
        )

    exposures.sort(key=lambda entry: (-entry.ending_weight, -entry.average_weight, entry.currency))

    portfolio_fx_returns = np.zeros(active_len, dtype=float)
    for symbol, series in weights_history.items():
        ccy = symbol_currency[symbol]
        if ccy.strip().upper() == base_norm or not series:
            continue
        fx_vals = _aligned_fx_values(market, symbol, active_len)
        if fx_vals is None or fx_vals.size < 2:
            continue
        with np.errstate(divide="ignore", invalid="ignore"):
            fx_daily = fx_vals[1:] / fx_vals[:-1] - 1.0
        fx_daily = np.where(np.isfinite(fx_daily), fx_daily, 0.0)
        count = min(active_len, len(series))
        if count < 2:
            continue
        try:
            weights_arr = np.asarray(series[:count], dtype=float)
        except (TypeError, ValueError):
            continue
        weights_arr = np.where(np.isfinite(weights_arr), weights_arr, 0.0)
        portfolio_fx_returns[1:count] += weights_arr[:-1] * fx_daily[: count - 1]

    estimated_fx_contribution = _compound_returns(portfolio_fx_returns[1:])
    base_returns_count = min(active_len, len(sim.twr_daily_returns))
    base_returns = np.asarray(sim.twr_daily_returns[:base_returns_count], dtype=float)
    total_return_base = _compound_returns(base_returns)
    denominator = 1.0 + estimated_fx_contribution
    if denominator > 1e-9:
        estimated_local_return = (1.0 + total_return_base) / denominator - 1.0
        if not math.isfinite(estimated_local_return):
            estimated_local_return = 0.0
    else:
        estimated_local_return = 0.0

    return FxExposureReport(
        base_currency=base_currency,
        exposures=exposures,
        total_return_base=total_return_base,
        estimated_local_return=estimated_local_return,
        estimated_fx_contribution=estimated_fx_contribution,
    )
