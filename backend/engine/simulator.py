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

import pandas as pd
from pydantic import BaseModel, Field

from .ast import StrategyNode, validate_strategy_tree
from .config import BacktestConfig
from .evaluator import evaluate_tree_with_trace
from .indicators import CASH_SYMBOL, TRADING_DAYS, IndicatorCache, build_cash_adj_close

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


@dataclass
class SymbolFrame:
    """Split-adjusted raw prices plus a total-return adjusted close series."""

    open: pd.Series
    close: pd.Series
    adj_close: pd.Series
    dividend: pd.Series


@dataclass
class MarketFrame:
    dates: pd.DatetimeIndex
    effective_start_idx: int
    symbols: dict[str, SymbolFrame]
    cpi_index: pd.Series
    tbill_rate: pd.Series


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


def _trade_terms(
    config: BacktestConfig, raw_price: float, qty: float, is_buy: bool
) -> tuple[float, float, float, float]:
    """Return ``(exec_price, gross, commission, fee_slippage)`` for a trade."""
    friction = config.friction
    slip = friction.slippage_bps / 10_000.0
    exec_price = raw_price * (1.0 + slip) if is_buy else raw_price * (1.0 - slip)
    gross = qty * raw_price
    commission = friction.commission_flat + gross * friction.commission_bps / 10_000.0
    fee = qty * raw_price * slip + commission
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
    if idx >= len(dates) - 1:
        return True
    current, following = dates[idx], dates[idx + 1]
    if frequency == "weekly":
        return tuple(current.isocalendar())[:2] != tuple(following.isocalendar())[:2]
    if frequency == "monthly":
        return (current.year, current.month) != (following.year, following.month)
    return False


def _calendar_due(idx: int, calendar: str, dates: pd.DatetimeIndex) -> bool:
    if calendar == "none":
        return False
    if idx >= len(dates) - 1:
        return True
    current, following = dates[idx], dates[idx + 1]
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


def _rate_at(series: pd.Series, idx: int) -> float:
    try:
        value = float(series.iloc[idx])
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
            qty = weight * total_value / raw
            desired[symbol] = math.floor(qty + 1e-9) if integer else qty

        count_turnover = event_type != "INIT"

        # Sell first so the resulting cash can fund the buys.
        for symbol in symbols:
            current = self.shares.get(symbol, 0.0)
            target = desired.get(symbol, 0.0)
            if current - target <= 1e-12:
                continue
            qty = current - target
            raw = prices[symbol]
            exec_price, gross, _commission, fee = _trade_terms(
                config, raw, qty, is_buy=False
            )
            proceeds = qty * exec_price - (
                config.friction.commission_flat
                + gross * config.friction.commission_bps / 10_000.0
            )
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
        for symbol in symbols:
            current = self.shares.get(symbol, 0.0)
            target = desired.get(symbol, 0.0)
            if target - current <= 1e-12:
                continue
            raw = prices[symbol]
            qty = target - current
            exec_price, gross, _commission, fee = _trade_terms(
                config, raw, qty, is_buy=True
            )
            cost = qty * exec_price + (
                config.friction.commission_flat
                + gross * config.friction.commission_bps / 10_000.0
            )
            if cost > self.strategic_cash + 1e-9:
                per_share = exec_price * (
                    1.0 + config.friction.commission_bps / 10_000.0
                )
                available = self.strategic_cash - config.friction.commission_flat
                if per_share <= 0.0 or available <= 0.0:
                    continue
                qty = available / per_share
                if integer:
                    qty = math.floor(qty + 1e-9)
                if qty <= 0.0:
                    continue
                exec_price, gross, _commission, fee = _trade_terms(
                    config, raw, qty, is_buy=True
                )
                cost = qty * exec_price + (
                    config.friction.commission_flat
                    + gross * config.friction.commission_bps / 10_000.0
                )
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
    ) -> None:
        config = self.config
        integer = config.share_granularity == "integer"

        for symbol in sorted(frames):
            held = self.shares.get(symbol, 0.0)
            if held <= 0.0:
                continue
            frame = frames[symbol]
            dividend = float(frame.dividend.iloc[idx])
            if dividend <= 0.0:
                continue

            gross = held * dividend
            tax = gross * config.dividend.tax_rate
            net = gross - tax
            self.gross_dividends += gross
            self.dividend_tax_paid += tax
            self.net_dividends += net

            price = float(frame.close.iloc[idx])
            shares_delta = 0.0
            fee = 0.0
            cash_impact = 0.0

            if config.dividend.mode == "drip" and price > 0.0:
                shares_delta, fee = self._drip_buy(symbol, net, price, integer)
                if shares_delta <= 0.0:
                    self.unallocated_cash_pool += net
                    cash_impact = net
            else:
                self.unallocated_cash_pool += net
                cash_impact = net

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
    ) -> tuple[float, float]:
        """Reinvest ``net`` at ``price``; return ``(shares_bought, fee)``."""
        config = self.config
        if net <= 0.0:
            return 0.0, 0.0

        if config.dividend.drip_commission_free:
            qty = net / price
            if integer:
                qty = math.floor(qty + 1e-9)
            if qty <= 0.0:
                return 0.0, 0.0
            cost = qty * price
            self.shares[symbol] = self.shares.get(symbol, 0.0) + qty
            leftover = net - cost
            if leftover > 0.0:
                self.unallocated_cash_pool += leftover
            return qty, 0.0

        slip = config.friction.slippage_bps / 10_000.0
        exec_price = price * (1.0 + slip)
        per_share = exec_price + price * config.friction.commission_bps / 10_000.0
        available = net - config.friction.commission_flat
        if per_share <= 0.0 or available <= 0.0:
            return 0.0, 0.0
        qty = available / per_share
        if integer:
            qty = math.floor(qty + 1e-9)
        if qty <= 0.0:
            return 0.0, 0.0

        _exec_price, gross, commission, fee = _trade_terms(
            config, price, qty, is_buy=True
        )
        cost = qty * exec_price + commission
        self.shares[symbol] = self.shares.get(symbol, 0.0) + qty
        leftover = net - cost
        if leftover > 0.0:
            self.unallocated_cash_pool += leftover
        return qty, fee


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
    tree: StrategyNode, config: BacktestConfig, market: MarketFrame
) -> SimulationResult:
    validation = validate_strategy_tree(tree)
    tree = validation.tree

    dates = pd.DatetimeIndex(market.dates)
    total_days = len(dates)
    start = market.effective_start_idx
    symbols = sorted(market.symbols)

    if total_days == 0 or start >= total_days:
        return _empty_result(config, symbols)

    adj_close_map: dict[str, pd.Series] = {
        symbol: frame.adj_close for symbol, frame in market.symbols.items()
    }
    adj_close_map[CASH_SYMBOL] = build_cash_adj_close(
        dates, config.cash_yield_mode, market.tbill_rate
    )
    indicator_cache = IndicatorCache(
        adj_close_map, effective_start_idx=start
    )

    state = _PortfolioState(config=config)
    state.total_contributed = config.initial_capital
    state.strategic_cash = config.initial_capital

    # ---- initial target evaluation + execution ---------------------------
    if config.execution_timing == "same_close":
        init_eval_idx = start
        init_field: Literal["open", "close"] = "close"
    else:
        init_eval_idx = max(start - 1, 0)
        init_field = "open"

    init_weights, init_active_ids = evaluate_tree_with_trace(
        tree, init_eval_idx, adj_close_map, indicator_cache
    )
    last_target_weights = dict(init_weights)
    active_node_ids = list(init_active_ids)
    state.execute_rebalance(
        init_weights,
        _price_map(market, start, init_field),
        _date_str(dates, start),
        "INIT",
    )

    pending_target: dict[str, float] | None = None
    pending_event: LedgerEventType = "REBALANCE"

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

    for idx in range(start, total_days):
        date = _date_str(dates, idx)

        # 1. overnight cash interest
        if idx > start and config.cash_yield_mode == "tbill":
            state.accrue_cash_interest(_rate_at(market.tbill_rate, idx - 1), date)

        # 2. pending next-open fills
        if pending_target is not None:
            state.execute_rebalance(
                pending_target,
                _price_map(market, idx, "open"),
                date,
                pending_event,
            )
            pending_target = None
            pending_event = "REBALANCE"

        # 3. ex-dividend events on today's (post-fill) holdings
        state.apply_dividends(market.symbols, date, idx)

        close_prices = _price_map(market, idx, "close")
        nav_before_decision = state.nav(close_prices)

        # 4. signal / calendar / drift decisions
        if idx > start:
            signal_fired = False

            if _signal_due(
                idx, config.rebalance.signal_eval_frequency, dates
            ):
                new_weights, new_active_ids = evaluate_tree_with_trace(
                    tree, idx, adj_close_map, indicator_cache
                )
                active_node_ids = list(new_active_ids)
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
                    elif idx + 1 < total_days:
                        pending_target = dict(new_weights)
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
                        state.strategic_cash,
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

        # 5. close valuation, TWR, weights, active-node interval
        nav_nom = state.nav(close_prices)
        cpi = float(market.cpi_index.iloc[idx])
        nav_def = nav_nom / cpi if cpi > 0.0 else nav_nom

        external_cashflow = 0.0
        if idx == start:
            denominator = config.initial_capital + external_cashflow
        else:
            denominator = previous_nav + external_cashflow
        if denominator > 0.0:
            daily_return = nav_nom / denominator - 1.0
        else:
            daily_return = 0.0

        if idx == start:
            twr_level = 1.0 + daily_return
        else:
            twr_level *= 1.0 + daily_return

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

        if nav_nom <= 0.0:
            depleted_date = date
            shortfall_total = max(0.0, -nav_nom)
            break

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

    active_until = result_dates[-1] if result_dates else None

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
    )
