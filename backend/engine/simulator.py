"""Core daily portfolio simulator.

The simulator consumes a validated strategy tree plus a pre-aligned
:class:`MarketFrame` and replays a single portfolio through time.  It is
deliberately organised around a small state object so that later tasks (DCA,
FIRE withdrawals) can hook extra cash movements into the existing daily
ordering without rewriting the accounting.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Literal

import numpy as np
import pandas as pd
from pydantic import BaseModel, Field

from .ast import StrategyNode, validate_strategy_tree
from .config import BacktestConfig
from .evaluator import evaluate_tree_with_trace
from .indicators import CASH_SYMBOL, TRADING_DAYS, IndicatorCache, build_cash_adj_close
from .metrics import MonthlyReturnEntry, compute_monthly_returns

LedgerEventType = Literal[
    "INIT",
    "DCA",
    "WITHDRAWAL",
    "DIVIDEND",
    "REBALANCE",
    "SIGNAL_SWITCH",
    "CASH_INTEREST",
]

ChartEventType = Literal["SIGNAL_SWITCH", "DCA_BOOST"]


class LedgerEntry(BaseModel):
    date: str
    event_type: LedgerEventType
    symbol: str
    shares_delta: float
    price: float
    gross_amount: float
    tax: float
    fee_slippage: float
    net_cash_impact: float
    notes: str = ""


class ActiveNodeInterval(BaseModel):
    start_date: str
    end_date: str
    active_node_ids: list[str]
    summary_label: str


class ChartEventMarker(BaseModel):
    date: str
    event_type: ChartEventType
    label: str


class ExecutionDiagnostics(BaseModel):
    blocked_entries: int = 0
    min_required_capital: float | None = None
    blocked_symbols: list[str] = Field(default_factory=list)


class SimulationResult(BaseModel):
    dates: list[str]
    nav_nominal: list[float]
    nav_real: list[float]
    twr_daily_returns: list[float]
    twr_index: list[float]
    external_cashflows: list[float]
    weights_history: dict[str, list[float]]
    ledger: list[LedgerEntry]
    active_node_intervals: list[ActiveNodeInterval]
    event_markers: list[ChartEventMarker]
    total_contributed: float
    total_withdrawn: float
    gross_dividends: float
    dividend_tax_paid: float
    net_dividends: float
    total_fees_slippage: float
    annualized_turnover: float
    depleted_date: str | None = None
    shortfall_total: float = 0.0
    active_until: str | None = None
    diagnostics: ExecutionDiagnostics = Field(default_factory=ExecutionDiagnostics)
    monthly_returns: list[MonthlyReturnEntry] = Field(default_factory=list)


@dataclass
class SymbolFrame:
    """Split-adjusted raw prices plus a total-return adjusted close series."""

    open: pd.Series
    close: pd.Series
    adj_close: pd.Series
    dividend: pd.Series
    currency: str = "USD"
    fx_rate: pd.Series | None = None


@dataclass
class MarketFrame:
    dates: pd.DatetimeIndex
    effective_start_idx: int
    symbols: dict[str, SymbolFrame]
    cpi_index: pd.Series
    tbill_rate: pd.Series
    macro_series: dict[str, pd.Series] = field(default_factory=dict)
    ohlcv_frames: dict[str, pd.DataFrame] = field(default_factory=dict)
    base_currency: str = "USD"


# ---------------------------------------------------------------------------
# small helpers
# ---------------------------------------------------------------------------


def _date_str(dates: pd.DatetimeIndex, idx: int) -> str:
    return dates[idx].strftime("%Y-%m-%d")


def _price_map(
    market: MarketFrame, idx: int, field_name: Literal["open", "close"]
) -> dict[str, float]:
    prices: dict[str, float] = {}
    for symbol, frame in market.symbols.items():
        series = frame.open if field_name == "open" else frame.close
        prices[symbol] = float(series.iloc[idx])
    return prices


def _price_map_arrays(
    arrays: dict[str, np.ndarray], idx: int
) -> dict[str, float]:
    return {symbol: float(series[idx]) for symbol, series in arrays.items()}


def _trade_terms(
    config: BacktestConfig,
    raw_price: float,
    qty: float,
    is_buy: bool,
    extra_bps: float = 0.0,
) -> tuple[float, float, float, float]:
    """Return ``(exec_price, gross, commission, fee_slippage)`` for a trade."""
    friction = config.friction
    slip = friction.slippage_bps / 10_000.0
    exec_price = raw_price * (1.0 + slip) if is_buy else raw_price * (1.0 - slip)
    gross = qty * raw_price
    commission = friction.commission_flat + gross * friction.commission_bps / 10_000.0
    fee = qty * raw_price * slip + commission
    if extra_bps > 0.0:
        fee += gross * extra_bps / 10_000.0
    return exec_price, gross, commission, fee


def _weights_differ(left: dict[str, float], right: dict[str, float]) -> bool:
    for symbol in set(left) | set(right):
        if abs(left.get(symbol, 0.0) - right.get(symbol, 0.0)) > 1e-12:
            return True
    return False


def _one_way_turnover(
    new_weights: dict[str, float], old_weights: dict[str, float]
) -> float:
    symbols = set(new_weights) | set(old_weights)
    return 0.5 * math.fsum(
        abs(new_weights.get(symbol, 0.0) - old_weights.get(symbol, 0.0))
        for symbol in symbols
    )


def _signal_due(idx: int, frequency: str, dates: pd.DatetimeIndex) -> bool:
    if frequency == "daily":
        return True
    current = dates[idx]
    following = dates[idx + 1] if idx + 1 < len(dates) else current + pd.offsets.BDay(1)
    if frequency == "weekly":
        return tuple(current.isocalendar())[:2] != tuple(following.isocalendar())[:2]
    if frequency == "monthly":
        return (current.year, current.month) != (following.year, following.month)
    return False


def _calendar_due(idx: int, calendar: str, dates: pd.DatetimeIndex) -> bool:
    if calendar == "none":
        return False
    current = dates[idx]
    following = dates[idx + 1] if idx + 1 < len(dates) else current + pd.offsets.BDay(1)
    if calendar == "monthly":
        return (current.year, current.month) != (following.year, following.month)
    if calendar == "quarterly":
        return (current.year, (current.month - 1) // 3) != (
            following.year,
            (following.month - 1) // 3,
        )
    if calendar == "semi_annual":
        return (current.year, current.month <= 6) != (
            following.year,
            following.month <= 6,
        )
    if calendar == "annual":
        return current.year != following.year
    return False


def _in_date_window(
    date_str: str, start_date: str | None, end_date: str | None
) -> bool:
    if start_date is not None and date_str < start_date:
        return False
    if end_date is not None and date_str > end_date:
        return False
    return True


def _is_period_start(
    idx: int, start: int, frequency: str, dates: pd.DatetimeIndex
) -> bool:
    if frequency == "none":
        return False
    if idx == start:
        return True
    if idx < start:
        return False
    current, previous = dates[idx], dates[idx - 1]
    if frequency == "weekly":
        return tuple(current.isocalendar())[:2] != tuple(previous.isocalendar())[:2]
    if frequency == "biweekly":
        return (idx - start) % 10 == 0
    if frequency == "monthly":
        return (current.year, current.month) != (previous.year, previous.month)
    if frequency == "quarterly":
        return (current.year, (current.month - 1) // 3) != (
            previous.year,
            (previous.month - 1) // 3,
        )
    if frequency == "annual":
        return current.year != previous.year
    return False


def _anniversary_years(current: pd.Timestamp, start_ts: pd.Timestamp) -> int:
    years = current.year - start_ts.year
    if (current.month, current.day) < (start_ts.month, start_ts.day):
        years -= 1
    return max(years, 0)


def _cpi_at(market: MarketFrame, cpi_arr: np.ndarray | None, idx: int) -> float:
    if cpi_arr is not None:
        return float(cpi_arr[idx])
    return float(market.cpi_index.iloc[idx])


def _compute_dca_amount(
    config: BacktestConfig,
    market: MarketFrame,
    indicator_cache: IndicatorCache,
    eval_idx: int,
    exec_idx: int,
    start: int,
    dates: pd.DatetimeIndex,
    portfolio_twr_dd: float,
    cpi_arr: np.ndarray | None = None,
) -> tuple[float, float]:
    """Return ``(dca_amount, applied_boost_pct)``."""
    dca = config.dca
    base = dca.base_amount
    if base <= 0.0:
        return 0.0, 0.0

    if dca.step_up_mode == "fixed_pct":
        year_k = _anniversary_years(dates[exec_idx], dates[start])
        stepped = base * ((1.0 + dca.step_up_rate) ** year_k)
    elif dca.step_up_mode == "cpi":
        cpi_start = _cpi_at(market, cpi_arr, start)
        cpi_eval = _cpi_at(market, cpi_arr, eval_idx)
        ratio = cpi_eval / cpi_start if cpi_start > 0.0 else 1.0
        stepped = base * ratio
    else:
        stepped = base

    boost_pct = 0.0
    if dca.drawdown_boost_tiers:
        if dca.drawdown_boost_target == "portfolio":
            dd = portfolio_twr_dd
        else:
            sym = dca.drawdown_boost_symbol or ""
            if sym in market.symbols and eval_idx >= start:
                dd = indicator_cache.get_value(sym, "drawdown", None, eval_idx)
            else:
                dd = 0.0
        matched = [tier for tier in dca.drawdown_boost_tiers if dd <= tier.threshold]
        if matched:
            deepest = min(matched, key=lambda tier: tier.threshold)
            boost_pct = deepest.boost_pct

    return stepped * (1.0 + boost_pct), boost_pct


def _compute_withdrawal_amount(
    config: BacktestConfig,
    market: MarketFrame,
    eval_idx: int,
    start: int,
    nav_eval: float,
    cpi_arr: np.ndarray | None = None,
) -> float:
    wd = config.withdrawal
    periods = {"monthly": 12.0, "quarterly": 4.0, "annual": 1.0}.get(wd.frequency)
    if periods is None:
        return 0.0
    if wd.mode == "percent_of_portfolio":
        return max(0.0, nav_eval * (wd.annual_rate / periods))
    base_period = wd.annual_amount / periods
    if wd.cpi_adjusted:
        cpi_start = _cpi_at(market, cpi_arr, start)
        cpi_eval = _cpi_at(market, cpi_arr, eval_idx)
        ratio = cpi_eval / cpi_start if cpi_start > 0.0 else 1.0
        return max(0.0, base_period * ratio)
    return max(0.0, base_period)


def _rate_at(series: pd.Series | np.ndarray, idx: int) -> float:
    try:
        value = float(
            series[idx] if isinstance(series, np.ndarray) else series.iloc[idx]
        )
    except (IndexError, TypeError, ValueError):
        return 0.0
    return value if math.isfinite(value) else 0.0


def _drift_breached(
    target_weights: dict[str, float],
    shares: dict[str, float],
    close_prices: dict[str, float],
    strategic_cash: float,
    nav: float,
    threshold: float,
) -> bool:
    if nav <= 0.0 or not target_weights:
        return False
    for symbol in set(target_weights) | set(shares):
        if symbol == CASH_SYMBOL:
            continue
        actual = shares.get(symbol, 0.0) * close_prices.get(symbol, 0.0) / nav
        if abs(actual - target_weights.get(symbol, 0.0)) > threshold:
            return True
    actual_cash = strategic_cash / nav
    return abs(actual_cash - target_weights.get(CASH_SYMBOL, 0.0)) > threshold


# ---------------------------------------------------------------------------
# portfolio state / accounting
# ---------------------------------------------------------------------------


@dataclass
class _PortfolioState:
    # 模擬器雙現金帳戶狀態：strategic_cash 屬策略目標現金部位，unallocated_cash_pool 存放碎股/股利餘額待下次再平衡投入
    config: BacktestConfig
    shares: dict[str, float] = field(default_factory=dict)
    strategic_cash: float = 0.0
    unallocated_cash_pool: float = 0.0
    ledger: list[LedgerEntry] = field(default_factory=list)
    total_contributed: float = 0.0
    total_withdrawn: float = 0.0
    gross_dividends: float = 0.0
    dividend_tax_paid: float = 0.0
    net_dividends: float = 0.0
    total_fees_slippage: float = 0.0
    traded_notional: float = 0.0
    diagnostics: ExecutionDiagnostics = field(default_factory=ExecutionDiagnostics)
    symbol_currencies: dict[str, str] = field(default_factory=dict)

    def _fx_spread_bps(self, symbol: str) -> float:
        if not self.config.fx_enabled:
            return 0.0
        spread = self.config.friction.fx_spread_bps
        if spread <= 0.0 or symbol == CASH_SYMBOL:
            return 0.0
        currency = self.symbol_currencies.get(symbol)
        if currency is None or currency == self.config.base_currency:
            return 0.0
        return spread

    # -- execution diagnostics --------------------------------------------
    def _record_blocked_entry(self, symbol: str, raw_price: float) -> None:
        self.diagnostics.blocked_entries += 1
        slip = self.config.friction.slippage_bps / 10_000.0
        extra_bps = self.config.friction.commission_bps + self._fx_spread_bps(symbol)
        required_cap = raw_price * (
            1.0 + slip + extra_bps / 10_000.0
        ) + self.config.friction.commission_flat
        if math.isfinite(required_cap) and required_cap > 0.0:
            current = self.diagnostics.min_required_capital
            if current is None or required_cap < current:
                self.diagnostics.min_required_capital = float(required_cap)
        if symbol not in self.diagnostics.blocked_symbols:
            self.diagnostics.blocked_symbols.append(symbol)

    # -- valuation ---------------------------------------------------------
    def nav(self, close_prices: dict[str, float]) -> float:
        holdings = math.fsum(
            self.shares.get(symbol, 0.0) * price
            for symbol, price in close_prices.items()
        )
        return self.strategic_cash + self.unallocated_cash_pool + holdings

    # -- ledger ------------------------------------------------------------
    def _record(
        self,
        *,
        date: str,
        event_type: LedgerEventType,
        symbol: str,
        shares_delta: float,
        price: float,
        gross: float,
        tax: float,
        fee: float,
        cash_impact: float,
        notes: str = "",
        count_turnover: bool = True,
    ) -> None:
        self.ledger.append(
            LedgerEntry(
                date=date,
                event_type=event_type,
                symbol=symbol,
                shares_delta=shares_delta,
                price=price,
                gross_amount=gross,
                tax=tax,
                fee_slippage=fee,
                net_cash_impact=cash_impact,
                notes=notes,
            )
        )
        self.total_fees_slippage += fee
        if count_turnover:
            self.traded_notional += abs(gross)

    # -- rebalancing -------------------------------------------------------
    def execute_rebalance(
        self,
        target_weights: dict[str, float],
        prices: dict[str, float],
        date: str,
        event_type: LedgerEventType,
    ) -> None:
        """Trade to ``target_weights`` at ``prices`` (raw, pre-slippage)."""
        config = self.config
        integer = config.share_granularity == "integer"
        symbols = sorted(prices)

        self.strategic_cash += self.unallocated_cash_pool
        self.unallocated_cash_pool = 0.0

        total_value = self.strategic_cash + math.fsum(
            self.shares.get(symbol, 0.0) * prices[symbol] for symbol in symbols
        )
        if total_value <= 0.0:
            return

        desired: dict[str, float] = {}
        for symbol in symbols:
            raw = prices[symbol]
            weight = max(target_weights.get(symbol, 0.0), 0.0)
            if raw <= 0.0 or weight <= 0.0:
                desired[symbol] = 0.0
                continue
            target_notional = weight * total_value
            qty = target_notional / raw
            target_qty = math.floor(qty + 1e-9) if integer else qty
            desired[symbol] = target_qty
            if (
                integer
                and target_notional > 0.0
                and target_qty <= 0.0
                and self.shares.get(symbol, 0.0) <= 0.0
            ):
                self._record_blocked_entry(symbol, raw)

        count_turnover = event_type != "INIT"

        # Sell first so the resulting cash can fund the buys.
        for symbol in symbols:
            current = self.shares.get(symbol, 0.0)
            target = desired.get(symbol, 0.0)
            if current - target <= 1e-12:
                continue
            qty = current - target
            raw = prices[symbol]
            extra_bps = self._fx_spread_bps(symbol)
            exec_price, gross, _commission, fee = _trade_terms(
                config, raw, qty, is_buy=False, extra_bps=extra_bps
            )
            proceeds = qty * exec_price - (
                config.friction.commission_flat
                + gross * config.friction.commission_bps / 10_000.0
            )
            if extra_bps > 0.0:
                proceeds -= gross * extra_bps / 10_000.0
            self.strategic_cash += proceeds
            self.shares[symbol] = target
            self._record(
                date=date,
                event_type=event_type,
                symbol=symbol,
                shares_delta=-qty,
                price=exec_price,
                gross=gross,
                tax=0.0,
                fee=fee,
                cash_impact=proceeds,
                notes="rebalance sell",
                count_turnover=count_turnover,
            )

        # Then buy up to the desired quantities, respecting available cash.
        # Scale all buys by one common factor if fees leave a shortfall, instead
        # of starving later symbols in sorted order.
        buy_scale: float | None = 1.0
        buy_symbols = [
            symbol
            for symbol in symbols
            if desired.get(symbol, 0.0) - self.shares.get(symbol, 0.0) > 1e-12
        ]
        if buy_symbols:
            variable_cost = 0.0
            for symbol in buy_symbols:
                raw = prices[symbol]
                qty = desired[symbol] - self.shares.get(symbol, 0.0)
                extra_bps = self._fx_spread_bps(symbol)
                exec_price = raw * (1.0 + config.friction.slippage_bps / 10_000.0)
                variable_cost += qty * (
                    exec_price
                    + raw
                    * (config.friction.commission_bps + extra_bps)
                    / 10_000.0
                )
            fixed_cost = config.friction.commission_flat * len(buy_symbols)
            if variable_cost > 0.0 and variable_cost + fixed_cost > self.strategic_cash + 1e-9:
                if self.strategic_cash > fixed_cost + 1e-12:
                    buy_scale = max(
                        0.0,
                        (self.strategic_cash - fixed_cost)
                        / variable_cost
                        * (1.0 - 1e-12),
                    )
                else:
                    buy_scale = None

        for symbol in symbols:
            current = self.shares.get(symbol, 0.0)
            target = desired.get(symbol, 0.0)
            if target - current <= 1e-12:
                continue
            raw = prices[symbol]
            qty = target - current
            extra_bps = self._fx_spread_bps(symbol)
            if buy_scale is not None and buy_scale < 1.0:
                qty *= buy_scale
                if integer:
                    qty = math.floor(qty + 1e-9)
                if qty <= 0.0:
                    if integer:
                        self._record_blocked_entry(symbol, raw)
                    continue
            exec_price, gross, _commission, fee = _trade_terms(
                config, raw, qty, is_buy=True, extra_bps=extra_bps
            )
            cost = qty * exec_price + (
                config.friction.commission_flat
                + gross * config.friction.commission_bps / 10_000.0
            )
            if extra_bps > 0.0:
                cost += gross * extra_bps / 10_000.0
            if cost > self.strategic_cash + 1e-9:
                per_share = exec_price * (
                    1.0 + config.friction.commission_bps / 10_000.0
                )
                if extra_bps > 0.0:
                    per_share += raw * extra_bps / 10_000.0
                available = self.strategic_cash - config.friction.commission_flat
                if per_share <= 0.0 or available <= 0.0:
                    if integer and per_share > 0.0:
                        self._record_blocked_entry(symbol, raw)
                    continue
                qty = available / per_share
                if integer:
                    qty = math.floor(qty + 1e-9)
                if qty <= 0.0:
                    if integer:
                        self._record_blocked_entry(symbol, raw)
                    continue
                exec_price, gross, _commission, fee = _trade_terms(
                    config, raw, qty, is_buy=True, extra_bps=extra_bps
                )
                cost = qty * exec_price + (
                    config.friction.commission_flat
                    + gross * config.friction.commission_bps / 10_000.0
                )
                if extra_bps > 0.0:
                    cost += gross * extra_bps / 10_000.0
            if qty <= 0.0 or cost > self.strategic_cash + 1e-6:
                continue
            self.strategic_cash -= cost
            self.shares[symbol] = current + qty
            self._record(
                date=date,
                event_type=event_type,
                symbol=symbol,
                shares_delta=qty,
                price=exec_price,
                gross=gross,
                tax=0.0,
                fee=fee,
                cash_impact=-cost,
                notes="rebalance buy",
                count_turnover=count_turnover,
            )

        if -1e-6 < self.strategic_cash < 0.0:
            self.strategic_cash = 0.0
        self.strategic_cash = max(self.strategic_cash, 0.0)

        # Keep the strategic sleeve at its target; integer remainders and fee
        # dust live in the unallocated pool until the next rebalance.
        target_cash = max(target_weights.get(CASH_SYMBOL, 0.0), 0.0) * total_value
        if self.strategic_cash > target_cash:
            self.unallocated_cash_pool += self.strategic_cash - target_cash
            self.strategic_cash = target_cash

    # -- cash interest -----------------------------------------------------
    def accrue_cash_interest(self, annual_rate: float, date: str) -> None:
        factor = (1.0 + max(annual_rate, 0.0)) ** (1.0 / TRADING_DAYS) - 1.0
        if factor <= 0.0:
            return
        strategic_interest = self.strategic_cash * factor
        pool_interest = self.unallocated_cash_pool * factor
        total_interest = strategic_interest + pool_interest
        if total_interest <= 0.0:
            return
        self.strategic_cash += strategic_interest
        self.unallocated_cash_pool += pool_interest
        self._record(
            date=date,
            event_type="CASH_INTEREST",
            symbol=CASH_SYMBOL,
            shares_delta=0.0,
            price=1.0,
            gross=total_interest,
            tax=0.0,
            fee=0.0,
            cash_impact=total_interest,
            notes="daily T-bill accrual",
            count_turnover=False,
        )

    # -- dividends ---------------------------------------------------------
    def apply_dividends(
        self,
        frames: dict[str, SymbolFrame],
        date: str,
        idx: int,
        holdings: dict[str, float] | None = None,
        *,
        div_arrs: dict[str, np.ndarray] | None = None,
        close_arrs: dict[str, np.ndarray] | None = None,
    ) -> None:
        config = self.config
        integer = config.share_granularity == "integer"

        for symbol in sorted(frames):
            held = (
                holdings.get(symbol, 0.0)
                if holdings is not None
                else self.shares.get(symbol, 0.0)
            )
            if held <= 0.0:
                continue
            frame = frames[symbol]
            dividend = (
                float(div_arrs[symbol][idx])
                if div_arrs is not None
                else float(frame.dividend.iloc[idx])
            )
            if dividend <= 0.0:
                continue

            gross = held * dividend
            tax = gross * config.dividend.tax_rate
            net = gross - tax
            self.gross_dividends += gross
            self.dividend_tax_paid += tax
            self.net_dividends += net

            price = (
                float(close_arrs[symbol][idx])
                if close_arrs is not None
                else float(frame.close.iloc[idx])
            )
            shares_delta = 0.0
            fee = 0.0
            cash_impact = 0.0

            if config.dividend.mode == "drip" and price > 0.0:
                shares_delta, fee, leftover = self._drip_buy(
                    symbol, net, price, integer
                )
                if leftover > 1e-12:
                    self.unallocated_cash_pool += leftover
                    cash_impact = leftover
            else:
                cash_payout = net
                fx_spread_bps = config.friction.fx_spread_bps
                if (
                    config.fx_enabled
                    and config.dividend.mode == "cash_pool"
                    and symbol != CASH_SYMBOL
                    and frame.currency != config.base_currency
                    and fx_spread_bps > 0.0
                ):
                    fee = net * fx_spread_bps / 10_000.0
                    cash_payout = max(0.0, net - fee)
                self.unallocated_cash_pool += cash_payout
                cash_impact = cash_payout

            self._record(
                date=date,
                event_type="DIVIDEND",
                symbol=symbol,
                shares_delta=shares_delta,
                price=price,
                gross=gross,
                tax=tax,
                fee=fee,
                cash_impact=cash_impact,
                notes="dividend drip" if shares_delta > 0.0 else "dividend cash",
                count_turnover=False,
            )

    def _drip_buy(
        self, symbol: str, net: float, price: float, integer: bool
    ) -> tuple[float, float, float]:
        """Reinvest ``net`` at ``price``; return ``(shares, fee, leftover)``."""
        config = self.config
        if net <= 0.0:
            return 0.0, 0.0, 0.0

        extra_bps = self._fx_spread_bps(symbol)
        fx_fee = net * extra_bps / 10_000.0 if extra_bps > 0.0 else 0.0
        investable = max(0.0, net - fx_fee)

        if config.dividend.drip_commission_free:
            qty = investable / price
            if integer:
                qty = math.floor(qty + 1e-9)
            if qty <= 0.0:
                return 0.0, fx_fee, investable
            cost = qty * price
            self.shares[symbol] = self.shares.get(symbol, 0.0) + qty
            leftover = max(0.0, investable - cost)
            return qty, fx_fee, leftover

        slip = config.friction.slippage_bps / 10_000.0
        exec_price = price * (1.0 + slip)
        per_share = exec_price + price * config.friction.commission_bps / 10_000.0
        available = investable - config.friction.commission_flat
        if per_share <= 0.0 or available <= 0.0:
            return 0.0, fx_fee, investable
        qty = available / per_share
        if integer:
            qty = math.floor(qty + 1e-9)
        if qty <= 0.0:
            return 0.0, fx_fee, investable

        _exec_price, gross, commission, fee = _trade_terms(
            config, price, qty, is_buy=True
        )
        cost = qty * exec_price + commission
        self.shares[symbol] = self.shares.get(symbol, 0.0) + qty
        leftover = max(0.0, investable - cost)
        return qty, fx_fee + fee, leftover

    # -- DCA & FIRE withdrawals -------------------------------------------
    def execute_dca(
        self,
        dca_amount: float,
        target_weights: dict[str, float],
        prices: dict[str, float],
        date: str,
    ) -> float:
        """Deploy ``dca_amount + unallocated_cash_pool`` along ``target_weights``."""
        if dca_amount <= 0.0 and self.unallocated_cash_pool <= 0.0:
            return 0.0
        config = self.config
        integer = config.share_granularity == "integer"
        deployable = dca_amount + self.unallocated_cash_pool
        self.unallocated_cash_pool = 0.0
        self.total_contributed += dca_amount

        cash_weight = max(target_weights.get(CASH_SYMBOL, 0.0), 0.0)
        if cash_weight > 0.0:
            cash_alloc = deployable * cash_weight
            self.strategic_cash += cash_alloc
            self._record(
                date=date,
                event_type="DCA",
                symbol=CASH_SYMBOL,
                shares_delta=0.0,
                price=1.0,
                gross=cash_alloc,
                tax=0.0,
                fee=0.0,
                cash_impact=-cash_alloc,
                notes="dca cash allocation",
                count_turnover=False,
            )

        for symbol in sorted(prices):
            weight = max(target_weights.get(symbol, 0.0), 0.0)
            raw = prices[symbol]
            if weight <= 0.0 or raw <= 0.0:
                continue
            budget = deployable * weight
            extra_bps = self._fx_spread_bps(symbol)
            slip = config.friction.slippage_bps / 10_000.0
            exec_price = raw * (1.0 + slip)
            per_share = exec_price + raw * config.friction.commission_bps / 10_000.0
            if extra_bps > 0.0:
                per_share += raw * extra_bps / 10_000.0
            available = budget - config.friction.commission_flat
            if per_share <= 0.0 or available <= 0.0:
                if integer and per_share > 0.0 and budget > 0.0:
                    self._record_blocked_entry(symbol, raw)
                self.unallocated_cash_pool += budget
                continue
            qty = available / per_share
            if integer:
                qty = math.floor(qty + 1e-9)
            if qty <= 0.0:
                if integer:
                    self._record_blocked_entry(symbol, raw)
                self.unallocated_cash_pool += budget
                continue
            exec_price, gross, commission, fee = _trade_terms(
                config, raw, qty, is_buy=True, extra_bps=extra_bps
            )
            cost = qty * exec_price + commission
            if extra_bps > 0.0:
                cost += gross * extra_bps / 10_000.0
            if cost > budget + 1e-6:
                qty = max(0.0, (budget - config.friction.commission_flat) / per_share)
                if integer:
                    qty = math.floor(qty + 1e-9)
                if qty <= 0.0:
                    if integer:
                        self._record_blocked_entry(symbol, raw)
                    self.unallocated_cash_pool += budget
                    continue
                exec_price, gross, commission, fee = _trade_terms(
                    config, raw, qty, is_buy=True, extra_bps=extra_bps
                )
                cost = qty * exec_price + commission
                if extra_bps > 0.0:
                    cost += gross * extra_bps / 10_000.0
            self.shares[symbol] = self.shares.get(symbol, 0.0) + qty
            leftover = budget - cost
            if leftover > 0.0:
                self.unallocated_cash_pool += leftover
            self._record(
                date=date,
                event_type="DCA",
                symbol=symbol,
                shares_delta=qty,
                price=exec_price,
                gross=gross,
                tax=0.0,
                fee=fee,
                cash_impact=-cost,
                notes="periodic dca buy",
                count_turnover=False,
            )
        return dca_amount

    def execute_withdrawal(
        self,
        target_payout: float,
        prices: dict[str, float],
        date: str,
    ) -> tuple[float, float, bool]:
        """Withdraw up to ``target_payout`` from cash first, then pro-rata equity."""
        if target_payout <= 0.0:
            return 0.0, 0.0, False

        config = self.config
        integer = config.share_granularity == "integer"
        remaining = target_payout

        from_pool = min(self.unallocated_cash_pool, remaining)
        self.unallocated_cash_pool -= from_pool
        remaining -= from_pool

        from_strat = min(self.strategic_cash, remaining)
        self.strategic_cash -= from_strat
        remaining -= from_strat

        if from_pool + from_strat > 0.0:
            cash_paid = from_pool + from_strat
            self._record(
                date=date,
                event_type="WITHDRAWAL",
                symbol=CASH_SYMBOL,
                shares_delta=0.0,
                price=1.0,
                gross=cash_paid,
                tax=0.0,
                fee=0.0,
                cash_impact=-cash_paid,
                notes="withdrawal from cash",
                count_turnover=False,
            )

        if remaining > 1e-9:
            equity_values = {
                symbol: self.shares.get(symbol, 0.0) * prices.get(symbol, 0.0)
                for symbol in sorted(prices)
                if self.shares.get(symbol, 0.0) > 0.0 and prices.get(symbol, 0.0) > 0.0
            }
            total_equity = math.fsum(equity_values.values())
            if total_equity > 0.0:
                slip = config.friction.slippage_bps / 10_000.0
                comm_bps = config.friction.commission_bps / 10_000.0
                cash_to_apply = remaining
                equity_target = remaining
                for symbol, market_val in equity_values.items():
                    if cash_to_apply <= 1e-9:
                        break
                    raw = prices[symbol]
                    held = self.shares[symbol]
                    share_fraction = market_val / total_equity
                    share_needed = equity_target * share_fraction
                    extra_bps = self._fx_spread_bps(symbol)
                    net_per_share = raw * (1.0 - slip) - raw * comm_bps
                    if extra_bps > 0.0:
                        net_per_share -= raw * extra_bps / 10_000.0
                    if net_per_share <= 0.0:
                        continue
                    qty = (share_needed + config.friction.commission_flat) / net_per_share
                    if integer:
                        qty = math.ceil(qty - 1e-9)
                    qty = min(qty, held)
                    if qty <= 0.0:
                        continue
                    exec_price, gross, commission, fee = _trade_terms(
                        config, raw, qty, is_buy=False, extra_bps=extra_bps
                    )
                    proceeds = qty * exec_price - commission
                    if extra_bps > 0.0:
                        proceeds -= gross * extra_bps / 10_000.0
                    proceeds = max(0.0, proceeds)
                    self.shares[symbol] = held - qty
                    if self.shares[symbol] <= 1e-12:
                        self.shares[symbol] = 0.0
                    self.unallocated_cash_pool += proceeds
                    applied = min(proceeds, cash_to_apply)
                    cash_to_apply -= applied
                    self._record(
                        date=date,
                        event_type="WITHDRAWAL",
                        symbol=symbol,
                        shares_delta=-qty,
                        price=exec_price,
                        gross=gross,
                        tax=0.0,
                        fee=fee,
                        cash_impact=-applied,
                        notes="pro-rata withdrawal sale",
                        count_turnover=True,
                    )
                from_sales = min(self.unallocated_cash_pool, remaining)
                self.unallocated_cash_pool -= from_sales
                remaining -= from_sales

        actual_paid = target_payout - remaining
        shortfall = max(0.0, remaining)
        self.total_withdrawn += actual_paid
        depleted_now = shortfall > 1e-6 or self.nav(prices) <= 1e-9
        return actual_paid, shortfall, depleted_now


# ---------------------------------------------------------------------------
# public entry point
# ---------------------------------------------------------------------------


def _empty_result(config: BacktestConfig, symbols: list[str]) -> SimulationResult:
    return SimulationResult(
        dates=[],
        nav_nominal=[],
        nav_real=[],
        twr_daily_returns=[],
        twr_index=[],
        external_cashflows=[],
        weights_history={symbol: [] for symbol in symbols + [CASH_SYMBOL]},
        ledger=[],
        active_node_intervals=[],
        event_markers=[],
        total_contributed=config.initial_capital,
        total_withdrawn=0.0,
        gross_dividends=0.0,
        dividend_tax_paid=0.0,
        net_dividends=0.0,
        total_fees_slippage=0.0,
        annualized_turnover=0.0,
    )


def run_simulation(
    tree: StrategyNode,
    config: BacktestConfig,
    market: MarketFrame,
    *,
    indicator_cache: IndicatorCache | None = None,
) -> SimulationResult:
    validation = validate_strategy_tree(tree)
    tree = validation.tree

    dates = pd.DatetimeIndex(market.dates)
    total_days = len(dates)
    start = market.effective_start_idx
    symbols = sorted(market.symbols)

    if total_days == 0 or start >= total_days:
        return _empty_result(config, symbols)

    date_strs = [d.strftime("%Y-%m-%d") for d in dates]
    open_arrs = {
        symbol: frame.open.to_numpy(dtype=float)
        for symbol, frame in market.symbols.items()
    }
    close_arrs = {
        symbol: frame.close.to_numpy(dtype=float)
        for symbol, frame in market.symbols.items()
    }
    div_arrs = {
        symbol: frame.dividend.to_numpy(dtype=float)
        for symbol, frame in market.symbols.items()
    }
    tbill_arr = (
        market.tbill_rate.to_numpy(dtype=float)
        if market.tbill_rate is not None
        else np.empty(0, dtype=float)
    )
    cpi_arr = market.cpi_index.to_numpy(dtype=float)

    adj_close_map: dict[str, pd.Series] = {
        symbol: frame.adj_close for symbol, frame in market.symbols.items()
    }
    adj_close_map[CASH_SYMBOL] = build_cash_adj_close(
        dates, config.cash_yield_mode, market.tbill_rate
    )
    for macro_name, macro_vals in market.macro_series.items():
        adj_close_map[f"MACRO:{macro_name}"] = macro_vals
    if indicator_cache is None:
        indicator_cache = IndicatorCache(
            adj_close_map,
            effective_start_idx=start,
            ohlcv_map=getattr(market, "ohlcv_frames", None),
        )

    state = _PortfolioState(
        config=config,
        symbol_currencies={
            symbol: frame.currency for symbol, frame in market.symbols.items()
        },
    )
    state.total_contributed = config.initial_capital
    state.strategic_cash = config.initial_capital

    pending_target: dict[str, float] | None = None
    pending_active_ids: list[str] | None = None
    pending_event: LedgerEventType = "REBALANCE"
    pending_dca_amount: float = 0.0
    pending_withdrawal_amount: float = 0.0
    previous_close_shares: dict[str, float] = {}

    # ---- initial target evaluation + execution ---------------------------
    deferred_initial = (
        config.execution_timing == "next_open" and start == 0
    )
    if config.execution_timing == "same_close" or deferred_initial:
        init_eval_idx = start
        init_field: Literal["open", "close"] = "close"
    else:
        init_eval_idx = start - 1
        init_field = "open"

    init_weights, init_active_ids = evaluate_tree_with_trace(
        tree, init_eval_idx, adj_close_map, indicator_cache
    )
    last_target_weights = dict(init_weights)
    active_node_ids = list(init_active_ids)
    if config.initial_capital > 0.0:
        if deferred_initial:
            pending_target = dict(init_weights)
            pending_event = "INIT"
        else:
            state.execute_rebalance(
                init_weights,
                _price_map_arrays(
                    open_arrs if init_field == "open" else close_arrs, start
                ),
                date_strs[start],
                "INIT",
            )

    result_dates: list[str] = []
    nav_nominal: list[float] = []
    nav_real: list[float] = []
    twr_returns: list[float] = []
    twr_index: list[float] = []
    external_cashflows: list[float] = []
    weights_history: dict[str, list[float]] = {
        symbol: [] for symbol in symbols + [CASH_SYMBOL]
    }
    daily_active_ids: list[list[str]] = []
    event_markers: list[ChartEventMarker] = []
    depleted_date: str | None = None
    shortfall_total = 0.0

    previous_nav = 0.0
    twr_level = 1.0
    peak_twr = 1.0
    has_invested = config.initial_capital > 0.0

    start_date_str = date_strs[start]
    if (
        config.dca.frequency != "none"
        and config.dca.dca_on_start_date
        and _in_date_window(start_date_str, config.dca.start_date, config.dca.end_date)
    ):
        day0_dca, day0_boost = _compute_dca_amount(
            config,
            market,
            indicator_cache,
            init_eval_idx,
            start,
            start,
            dates,
            0.0,
            cpi_arr=cpi_arr,
        )
        if config.execution_timing == "next_open" and day0_dca > 0.0:
            if deferred_initial:
                if start + 1 < total_days:
                    pending_dca_amount = day0_dca
                    if day0_boost > 0.0:
                        event_markers.append(
                            ChartEventMarker(
                                date=date_strs[start + 1],
                                event_type="DCA_BOOST",
                                label=f"DCA boost +{day0_boost:.0%}",
                            )
                        )
                day0_open_dca = 0.0
            else:
                state.execute_dca(
                    day0_dca,
                    last_target_weights,
                    _price_map_arrays(open_arrs, start),
                    start_date_str,
                )
                has_invested = True
                if day0_boost > 0.0:
                    event_markers.append(
                        ChartEventMarker(
                            date=start_date_str,
                            event_type="DCA_BOOST",
                            label=f"DCA boost +{day0_boost:.0%}",
                        )
                    )
                day0_open_dca = day0_dca
        else:
            day0_open_dca = 0.0
    else:
        day0_open_dca = 0.0

    for idx in range(start, total_days):
        date = date_strs[idx]
        open_cf = day0_open_dca if idx == start else 0.0
        close_cf = 0.0

        # 1. overnight cash interest
        if idx > start and config.cash_yield_mode == "tbill":
            state.accrue_cash_interest(_rate_at(tbill_arr, idx - 1), date)

        # 2. pending next-open fills (rebalance first, then DCA / withdrawal)
        # Step 2 (Open Fill): 執行昨日收盤排程之再平衡／切換與到期 DCA／FIRE 提領，防止前視偏差
        open_prices = _price_map_arrays(open_arrs, idx)
        nav_open_before_cf = state.nav(open_prices)
        defer_open_fills = deferred_initial and idx == start
        if pending_target is not None and not defer_open_fills:
            state.execute_rebalance(
                pending_target,
                open_prices,
                date,
                pending_event,
            )
            if pending_active_ids is not None:
                active_node_ids = list(pending_active_ids)
                pending_active_ids = None
            pending_target = None
            pending_event = "REBALANCE"
            nav_open_before_cf = state.nav(open_prices)

        if pending_dca_amount > 0.0 and not defer_open_fills:
            deployed = state.execute_dca(
                pending_dca_amount, last_target_weights, open_prices, date
            )
            open_cf += deployed
            if deployed > 0.0:
                has_invested = True
                if depleted_date is not None:
                    depleted_date = None
            pending_dca_amount = 0.0

        if pending_withdrawal_amount > 0.0 and not defer_open_fills:
            paid, shortfall, depleted_now = state.execute_withdrawal(
                pending_withdrawal_amount, open_prices, date
            )
            open_cf -= paid
            shortfall_total += shortfall
            if depleted_now and depleted_date is None and has_invested:
                depleted_date = date
            pending_withdrawal_amount = 0.0

        # 3. ex-dividend entitlement belongs to prior-close holders (empty on start day).
        state.apply_dividends(
            market.symbols,
            date,
            idx,
            previous_close_shares,
            div_arrs=div_arrs,
            close_arrs=close_arrs,
        )

        # Step 4 (Close Signal): 僅使用當日及歷史已收盤資料評估 AST 訊號、偏離閾值與日曆再平衡
        close_prices = _price_map_arrays(close_arrs, idx)
        nav_before_decision = state.nav(close_prices)

        # 4. same_close Day-0 DCA (if applicable) + signal / calendar / drift decisions
        if idx == start and config.execution_timing == "same_close":
            if (
                config.dca.frequency != "none"
                and config.dca.dca_on_start_date
                and _in_date_window(date, config.dca.start_date, config.dca.end_date)
            ):
                amt, boost = _compute_dca_amount(
                    config,
                    market,
                    indicator_cache,
                    idx,
                    idx,
                    start,
                    dates,
                    0.0,
                    cpi_arr=cpi_arr,
                )
                if amt > 0.0:
                    deployed = state.execute_dca(amt, last_target_weights, close_prices, date)
                    close_cf += deployed
                    has_invested = True
                    if boost > 0.0:
                        event_markers.append(
                            ChartEventMarker(
                                date=date,
                                event_type="DCA_BOOST",
                                label=f"DCA boost +{boost:.0%}",
                            )
                        )

        if idx > start or config.execution_timing == "next_open":
            signal_fired = False

            if _signal_due(
                idx, config.rebalance.signal_eval_frequency, dates
            ):
                new_weights, new_active_ids = evaluate_tree_with_trace(
                    tree, idx, adj_close_map, indicator_cache
                )
                turnover = _one_way_turnover(
                    new_weights, last_target_weights
                )
                threshold = config.rebalance.min_trade_threshold
                if threshold == 0.0:
                    should_switch = _weights_differ(
                        new_weights, last_target_weights
                    )
                else:
                    should_switch = turnover >= threshold

                if should_switch and new_weights:
                    last_target_weights = dict(new_weights)
                    signal_fired = True
                    label_symbols = "/".join(
                        sorted(
                            symbol
                            for symbol in new_weights
                            if symbol != CASH_SYMBOL
                        )
                    ) or CASH_SYMBOL
                    event_markers.append(
                        ChartEventMarker(
                            date=date,
                            event_type="SIGNAL_SWITCH",
                            label=f"Signal switch: {label_symbols}",
                        )
                    )
                    if config.execution_timing == "same_close":
                        state.execute_rebalance(
                            new_weights,
                            close_prices,
                            date,
                            "SIGNAL_SWITCH",
                        )
                        active_node_ids = list(new_active_ids)
                    elif idx + 1 < total_days:
                        pending_target = dict(new_weights)
                        pending_active_ids = list(new_active_ids)
                        pending_event = "SIGNAL_SWITCH"
                    else:
                        state.ledger.append(
                            LedgerEntry(
                                date=date,
                                event_type="SIGNAL_SWITCH",
                                symbol="",
                                shares_delta=0.0,
                                price=0.0,
                                gross_amount=0.0,
                                tax=0.0,
                                fee_slippage=0.0,
                                net_cash_impact=0.0,
                                notes="signal switch at end of data; no fill",
                            )
                        )

            if not signal_fired:
                drift = config.rebalance.drift_threshold
                drift_hit = (
                    drift is not None
                    and _drift_breached(
                        last_target_weights,
                        state.shares,
                        close_prices,
                        state.strategic_cash + state.unallocated_cash_pool,
                        nav_before_decision,
                        drift,
                    )
                )
                calendar_hit = _calendar_due(
                    idx, config.rebalance.calendar, dates
                )
                if drift_hit or calendar_hit:
                    if config.execution_timing == "same_close":
                        state.execute_rebalance(
                            last_target_weights,
                            close_prices,
                            date,
                            "REBALANCE",
                        )
                    elif idx + 1 < total_days:
                        pending_target = dict(last_target_weights)
                        pending_event = "REBALANCE"

            if config.execution_timing == "same_close":
                if (
                    config.dca.frequency != "none"
                    and _is_period_start(idx, start, config.dca.frequency, dates)
                    and _in_date_window(date, config.dca.start_date, config.dca.end_date)
                ):
                    if has_invested and previous_nav > 0.0 and peak_twr > 0.0:
                        today_level = twr_level * (nav_before_decision / previous_nav)
                        today_peak = max(peak_twr, today_level)
                        port_dd = today_level / today_peak - 1.0
                    else:
                        port_dd = 0.0
                    amt, boost = _compute_dca_amount(
                        config,
                        market,
                        indicator_cache,
                        idx,
                        idx,
                        start,
                        dates,
                        port_dd,
                        cpi_arr=cpi_arr,
                    )
                    if amt > 0.0:
                        deployed = state.execute_dca(amt, last_target_weights, close_prices, date)
                        close_cf += deployed
                        has_invested = True
                        if depleted_date is not None:
                            depleted_date = None
                        if boost > 0.0:
                            event_markers.append(
                                ChartEventMarker(
                                    date=date,
                                    event_type="DCA_BOOST",
                                    label=f"DCA boost +{boost:.0%}",
                                )
                            )

                if (
                    config.withdrawal.frequency != "none"
                    and _is_period_start(idx, start, config.withdrawal.frequency, dates)
                    and _in_date_window(
                        date, config.withdrawal.start_date, config.withdrawal.end_date
                    )
                ):
                    wd_amt = _compute_withdrawal_amount(
                        config, market, idx, start, state.nav(close_prices), cpi_arr=cpi_arr
                    )
                    if wd_amt > 0.0:
                        paid, shortfall, depleted_now = state.execute_withdrawal(
                            wd_amt, close_prices, date
                        )
                        close_cf -= paid
                        shortfall_total += shortfall
                        if depleted_now and depleted_date is None and has_invested:
                            depleted_date = date

        # 5. close valuation, TWR, weights, active-node interval
        nav_nom = max(0.0, state.nav(close_prices))
        cpi = float(cpi_arr[idx])
        nav_def = nav_nom / cpi if cpi > 0.0 else nav_nom

        external_cashflow = open_cf + close_cf
        if not has_invested:
            daily_return = 0.0
            twr_level = 1.0
        else:
            if idx == start:
                denominator = config.initial_capital + open_cf
                daily_return = (nav_nom - close_cf) / denominator - 1.0 if denominator > 0.0 else 0.0
                twr_level = 1.0 + daily_return
            elif open_cf != 0.0:
                # Sub-period chaining: prev close -> open (before CF), then open (after CF) -> close
                r_overnight = (
                    nav_open_before_cf / previous_nav - 1.0
                    if previous_nav > 0.0
                    else 0.0
                )
                denom_intraday = nav_open_before_cf + open_cf
                r_intraday = (
                    (nav_nom - close_cf) / denom_intraday - 1.0
                    if denom_intraday > 0.0
                    else 0.0
                )
                daily_return = (1.0 + r_overnight) * (1.0 + r_intraday) - 1.0
                twr_level *= 1.0 + daily_return
            else:
                daily_return = (
                    (nav_nom - close_cf) / previous_nav - 1.0
                    if previous_nav > 0.0
                    else 0.0
                )
                twr_level *= 1.0 + daily_return
            peak_twr = max(peak_twr, twr_level)

        # Schedule next_open cashflows for idx + 1 using today's close state
        if config.execution_timing == "next_open" and idx + 1 < total_days:
            next_date = date_strs[idx + 1]
            if (
                config.dca.frequency != "none"
                and _is_period_start(idx + 1, start, config.dca.frequency, dates)
                and _in_date_window(next_date, config.dca.start_date, config.dca.end_date)
            ):
                port_dd = (twr_level / peak_twr - 1.0) if has_invested and peak_twr > 0.0 else 0.0
                amt, boost = _compute_dca_amount(
                    config,
                    market,
                    indicator_cache,
                    idx,
                    idx + 1,
                    start,
                    dates,
                    port_dd,
                    cpi_arr=cpi_arr,
                )
                if amt > 0.0:
                    pending_dca_amount += amt
                    if boost > 0.0:
                        event_markers.append(
                            ChartEventMarker(
                                date=next_date,
                                event_type="DCA_BOOST",
                                label=f"DCA boost +{boost:.0%}",
                            )
                        )
            if (
                config.withdrawal.frequency != "none"
                and _is_period_start(idx + 1, start, config.withdrawal.frequency, dates)
                and _in_date_window(
                    next_date, config.withdrawal.start_date, config.withdrawal.end_date
                )
            ):
                pending_withdrawal_amount = _compute_withdrawal_amount(
                    config, market, idx, start, nav_nom, cpi_arr=cpi_arr
                )

        result_dates.append(date)
        nav_nominal.append(nav_nom)
        nav_real.append(nav_def)
        twr_returns.append(daily_return)
        twr_index.append(twr_level)
        external_cashflows.append(external_cashflow)
        daily_active_ids.append(list(active_node_ids))

        if nav_nom > 0.0:
            for symbol in symbols:
                weights_history[symbol].append(
                    state.shares.get(symbol, 0.0)
                    * close_prices.get(symbol, 0.0)
                    / nav_nom
                )
            weights_history[CASH_SYMBOL].append(
                (state.strategic_cash + state.unallocated_cash_pool) / nav_nom
            )
        else:
            for symbol in weights_history:
                weights_history[symbol].append(0.0)

        previous_nav = nav_nom
        previous_close_shares = dict(state.shares)

    # ---- run-length compress the active node trace -----------------------
    active_node_intervals: list[ActiveNodeInterval] = []
    for position, ids in enumerate(daily_active_ids):
        if (
            not active_node_intervals
            or active_node_intervals[-1].active_node_ids != ids
        ):
            if active_node_intervals:
                active_node_intervals[-1].end_date = result_dates[position - 1]
            active_node_intervals.append(
                ActiveNodeInterval(
                    start_date=result_dates[position],
                    end_date=result_dates[position],
                    active_node_ids=list(ids),
                    summary_label=" > ".join(ids),
                )
            )
    if active_node_intervals:
        active_node_intervals[-1].end_date = result_dates[-1]

    # ---- aggregate statistics -------------------------------------------
    simulated_days = len(result_dates)
    years = max(simulated_days / TRADING_DAYS, 1.0 / TRADING_DAYS)
    mean_nav = (
        math.fsum(nav_nominal) / len(nav_nominal) if nav_nominal else 0.0
    )
    annualized_turnover = (
        (state.traded_notional / 2.0) / (years * mean_nav)
        if mean_nav > 0.0
        else 0.0
    )

    active_until = depleted_date if depleted_date is not None else (result_dates[-1] if result_dates else None)
    monthly_return_entries = (
        compute_monthly_returns(
            pd.DatetimeIndex(result_dates),
            pd.Series(nav_nominal, index=pd.DatetimeIndex(result_dates), dtype=float),
            twr_returns=pd.Series(
                twr_returns, index=pd.DatetimeIndex(result_dates), dtype=float
            ),
        )
        if result_dates
        else []
    )

    return SimulationResult(
        dates=result_dates,
        nav_nominal=nav_nominal,
        nav_real=nav_real,
        twr_daily_returns=twr_returns,
        twr_index=twr_index,
        external_cashflows=external_cashflows,
        weights_history=weights_history,
        ledger=state.ledger,
        active_node_intervals=active_node_intervals,
        event_markers=event_markers,
        total_contributed=state.total_contributed,
        total_withdrawn=state.total_withdrawn,
        gross_dividends=state.gross_dividends,
        dividend_tax_paid=state.dividend_tax_paid,
        net_dividends=state.net_dividends,
        total_fees_slippage=state.total_fees_slippage,
        annualized_turnover=annualized_turnover,
        depleted_date=depleted_date,
        shortfall_total=shortfall_total,
        active_until=active_until,
        diagnostics=state.diagnostics,
        monthly_returns=monthly_return_entries,
    )
