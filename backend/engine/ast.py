from __future__ import annotations

import math
from typing import Annotated, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    TypeAdapter,
    field_validator,
    model_validator,
)

from .config import BacktestConfig, DcaConfig, DrawdownBoostTier, RebalanceConfig, WithdrawalConfig

IndicatorType = Literal[
    "price",
    "sma",
    "ema",
    "cum_return",
    "rsi",
    "drawdown",
    "volatility",
    "bb_upper",
    "bb_mid",
    "bb_lower",
    "atr",
    "adx",
    "plus_di",
    "minus_di",
    "stoch_k",
    "stoch_d",
    "willr",
    "cci",
    "vwap",
    "obv",
    "macd",
    "macd_signal",
    "macd_hist",
]

_DEFAULT_WARMUP_WINDOWS = {
    "rsi": 14,
    "bb_upper": 20,
    "bb_mid": 20,
    "bb_lower": 20,
    "atr": 14,
    "adx": 14,
    "plus_di": 14,
    "minus_di": 14,
    "stoch_k": 14,
    "stoch_d": 14,
    "willr": 14,
    "cci": 20,
    "macd": 35,
    "macd_signal": 35,
    "macd_hist": 35,
}

MacroSeriesType = Literal[
    "CPI_YOY", "DTB3", "DGS10", "T10Y2Y", "FEDFUNDS", "UNRATE"
]

_WEIGHT_EPSILON = 1e-6


def _normalize_symbol(value: str) -> str:
    symbol = value.strip().upper()
    if not symbol:
        raise ValueError("symbol must not be empty")
    return symbol


class _Node(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ConstantOperand(_Node):
    kind: Literal["constant"] = "constant"
    value: float

    @field_validator("value")
    @classmethod
    def _finite_value(cls, value: float) -> float:
        if not math.isfinite(value):
            raise ValueError("constant value must be finite")
        return value


class IndicatorOperand(_Node):
    kind: Literal["indicator"] = "indicator"
    symbol: str
    indicator: IndicatorType
    window: int | None = None
    timeframe: Literal["daily", "weekly"] = "daily"

    @field_validator("symbol")
    @classmethod
    def _normalize_symbol(cls, value: str) -> str:
        return _normalize_symbol(value)

    @model_validator(mode="after")
    def _check_window(self) -> IndicatorOperand:
        if self.indicator == "price" and self.window is not None:
            raise ValueError("price indicator does not accept a window")
        if (
            self.indicator in ("obv", "macd", "macd_signal", "macd_hist")
            and self.window is not None
        ):
            raise ValueError(f"{self.indicator} indicator does not accept a window")
        if self.indicator in ("sma", "ema", "cum_return", "volatility") and self.window is None:
            raise ValueError(f"{self.indicator} indicator requires a window >= 1")
        if self.window is not None and self.window < 1:
            raise ValueError("window must be >= 1 when provided")
        if self.indicator == "volatility" and self.window is not None and self.window < 2:
            raise ValueError("volatility window must be >= 2")
        return self


class MacroOperand(_Node):
    kind: Literal["macro"] = "macro"
    series: MacroSeriesType
    window: int | None = None

    @model_validator(mode="after")
    def _check_window(self) -> MacroOperand:
        if self.window is not None and self.window < 1:
            raise ValueError("window must be >= 1 when provided")
        return self


Operand = Annotated[
    ConstantOperand | IndicatorOperand | MacroOperand, Field(discriminator="kind")
]


class Condition(_Node):
    left: Operand
    operator: Literal[">", ">=", "<", "<="]
    right: Operand


class AssetNode(_Node):
    id: str | None = None
    type: Literal["asset"] = "asset"
    symbol: str

    @field_validator("symbol")
    @classmethod
    def _normalize_symbol(cls, value: str) -> str:
        return _normalize_symbol(value)


class WeightNode(_Node):
    id: str | None = None
    type: Literal["weight"] = "weight"
    method: Literal["equal", "specified", "inverse_vol"]
    lookback_days: int = Field(default=63, ge=2)
    weights: list[float] | None = None
    children: list[StrategyNode] = Field(min_length=1)


class IfElseNode(_Node):
    id: str | None = None
    type: Literal["if_else"] = "if_else"
    combinator: Literal["AND", "OR"] = "AND"
    conditions: list[Condition] = Field(min_length=1)
    then_branch: StrategyNode
    else_branch: StrategyNode


class FilterRankNode(_Node):
    id: str | None = None
    type: Literal["filter_rank"] = "filter_rank"
    metric: Literal["cum_return", "volatility", "rsi", "drawdown"]
    window: int = Field(ge=1)
    select: Literal["top", "bottom"] = "top"
    count: int = Field(default=1, ge=1)
    weight_method: Literal["equal", "inverse_vol"] = "equal"
    vol_lookback_days: int = Field(default=63, ge=2)
    candidates: list[AssetNode] = Field(min_length=1)

    @model_validator(mode="after")
    def _check_count(self) -> FilterRankNode:
        if self.count > len(self.candidates):
            raise ValueError(
                f"count {self.count} exceeds candidate count {len(self.candidates)}"
            )
        if self.metric == "volatility" and self.window < 2:
            raise ValueError("volatility window must be >= 2")
        return self


StrategyNode = Annotated[
    AssetNode | WeightNode | IfElseNode | FilterRankNode,
    Field(discriminator="type"),
]
# 策略 AST 核心：4 種可組合節點 (Asset / Weight / IfElse / FilterRank) 均禁止未定義欄位 extra="forbid"

_TREE_ADAPTER = TypeAdapter(StrategyNode)

for _model in (WeightNode, IfElseNode):
    _model.model_rebuild()


class ValidationResult(_Node):
    tree: StrategyNode
    symbols: list[str]
    max_warmup_days: int
    warnings: list[str]
    macro_series: list[str] = Field(default_factory=list)


class _WalkContext:
    def __init__(self) -> None:
        self.symbols: set[str] = set()
        self.ids: set[str] = set()
        self.warnings: list[str] = []
        self.max_warmup_days = 0
        self.macro_series: set[str] = set()

    def add_symbol(self, symbol: str) -> None:
        self.symbols.add(symbol)

    def add_macro(self, series: str) -> None:
        self.macro_series.add(series)

    def assign_id(self, node_id: str | None, fallback: str) -> str:
        resolved = node_id.strip() if node_id and node_id.strip() else fallback
        if resolved in self.ids:
            raise ValueError(f"Duplicate node id: {resolved}")
        self.ids.add(resolved)
        return resolved

    def bump_warmup(self, days: int) -> None:
        self.max_warmup_days = max(self.max_warmup_days, days)


def _operand_warmup(
    operand: ConstantOperand | IndicatorOperand | MacroOperand,
) -> int:
    # 計算各技術指標所需的歷史暖身天數（例如 SMA(200) -> 200 天，RSI 預設 14 天）
    if isinstance(operand, ConstantOperand):
        return 0
    if isinstance(operand, MacroOperand):
        return operand.window or 0
    if operand.indicator == "drawdown":
        warmth = operand.window or 0
    else:
        warmth = operand.window or _DEFAULT_WARMUP_WINDOWS.get(operand.indicator, 0)
        if operand.indicator == "adx":
            warmth = 2 * warmth - 1
        elif operand.indicator == "stoch_d":
            warmth = warmth + 2
        elif operand.indicator in ("cum_return", "volatility", "rsi"):
            warmth += 1
    if operand.timeframe == "weekly":
        if warmth == 0 and operand.indicator not in ("drawdown", "vwap"):
            return 5
        return warmth * 5
    return warmth


def _visit_operand(
    operand: ConstantOperand | IndicatorOperand | MacroOperand, ctx: _WalkContext
) -> None:
    if isinstance(operand, IndicatorOperand):
        ctx.add_symbol(operand.symbol)
        ctx.bump_warmup(_operand_warmup(operand))
    elif isinstance(operand, MacroOperand):
        ctx.add_macro(operand.series)
        ctx.bump_warmup(_operand_warmup(operand))


def _validate_specified_weights(node: WeightNode, ctx: _WalkContext) -> None:
    if node.weights is None:
        raise ValueError(f"Weight node {node.id} (specified) requires weights")
    if any(not math.isfinite(weight) for weight in node.weights):
        raise ValueError(f"Weight node {node.id}: weights must be finite")
    if len(node.weights) != len(node.children):
        raise ValueError(
            f"Weight node {node.id}: weights length {len(node.weights)} "
            f"does not match children length {len(node.children)}"
        )
    if any(weight < 0 for weight in node.weights):
        raise ValueError(f"Weight node {node.id}: weights must be >= 0")

    total = math.fsum(node.weights)
    if total > 1.0 + _WEIGHT_EPSILON:
        raise ValueError(
            f"Weight node {node.id}: weights sum to {total}, which exceeds 1.0"
        )
    if total < 1.0 - _WEIGHT_EPSILON:
        ctx.warnings.append(
            f"Weight node {node.id}: weights sum to {total} < 1.0; "
            "implicit CASH remainder will be allocated"
        )
        ctx.add_symbol("CASH")


def _visit(node: StrategyNode, fallback_id: str, ctx: _WalkContext) -> None:
    node.id = ctx.assign_id(node.id, fallback_id)

    if isinstance(node, AssetNode):
        ctx.add_symbol(node.symbol)
        return

    if isinstance(node, WeightNode):
        if node.method == "inverse_vol":
            ctx.bump_warmup(node.lookback_days + 1)
            if any(
                isinstance(child, AssetNode) and child.symbol == "CASH"
                for child in node.children
            ):
                ctx.warnings.append(
                    f"Weight node {node.id}: inverse_vol mixes CASH; "
                    "prefer an outer Weight(specified) for cash allocation"
                )
        elif node.method == "specified":
            _validate_specified_weights(node, ctx)
        for index, child in enumerate(node.children):
            _visit(child, f"{node.id}.{index}", ctx)
        return

    if isinstance(node, IfElseNode):
        for condition in node.conditions:
            _visit_operand(condition.left, ctx)
            _visit_operand(condition.right, ctx)
        _visit(node.then_branch, f"{node.id}.then", ctx)
        _visit(node.else_branch, f"{node.id}.else", ctx)
        return

    if isinstance(node, FilterRankNode):
        extra_lookback = (
            node.vol_lookback_days + 1 if node.weight_method == "inverse_vol" else 0
        )
        metric_warmup = node.window + (
            1 if node.metric in ("cum_return", "volatility", "rsi") else 0
        )
        ctx.bump_warmup(max(metric_warmup, extra_lookback))
        for index, candidate in enumerate(node.candidates):
            _visit(candidate, f"{node.id}.c{index}", ctx)


def validate_strategy_tree(node: dict | StrategyNode) -> ValidationResult:
    tree = _TREE_ADAPTER.validate_python(node)
    ctx = _WalkContext()
    _visit(tree, "n0", ctx)
    return ValidationResult(
        tree=tree,
        symbols=sorted(ctx.symbols),
        max_warmup_days=ctx.max_warmup_days,
        warnings=ctx.warnings,
        macro_series=sorted(ctx.macro_series),
    )


class StrategyPreset(_Node):
    id: str
    name: str
    description: str
    tags: list[str]
    tree: StrategyNode
    default_config: BacktestConfig


def _config(start_date: str, **overrides: object) -> BacktestConfig:
    return BacktestConfig(start_date=start_date, end_date="2025-12-31", **overrides)


def _weight(weights: list[float], symbols: list[str]) -> WeightNode:
    return WeightNode(
        method="specified",
        weights=weights,
        children=[AssetNode(symbol=symbol) for symbol in symbols],
    )


def get_builtin_presets() -> list[StrategyPreset]:
    presets = [
        StrategyPreset(
            id="classic-60-40",
            name="Classic 60/40",
            description="60% VTI / 40% BND, rebalanced quarterly.",
            tags=["classic", "balanced"],
            tree=_weight([0.6, 0.4], ["VTI", "BND"]),
            default_config=_config(
                "2000-01-01", rebalance=RebalanceConfig(calendar="quarterly")
            ),
        ),
        StrategyPreset(
            id="all-weather",
            name="All-Weather Portfolio",
            description="Risk-parity style mix of equities, bonds, gold and commodities.",
            tags=["diversified", "defensive"],
            tree=_weight([0.30, 0.40, 0.15, 0.075, 0.075], ["VTI", "TLT", "IEF", "GLD", "DBC"]),
            default_config=_config(
                "2007-01-01", rebalance=RebalanceConfig(calendar="annual")
            ),
        ),
        StrategyPreset(
            id="spy-200ma",
            name="SPY 200MA Trend Filter",
            description="Hold SPY while price is above its 200-day SMA, else SHY.",
            tags=["trend", "timing"],
            tree=IfElseNode(
                conditions=[
                    Condition(
                        left=IndicatorOperand(symbol="SPY", indicator="price"),
                        operator=">",
                        right=IndicatorOperand(
                            symbol="SPY", indicator="sma", window=200
                        ),
                    )
                ],
                then_branch=AssetNode(symbol="SPY"),
                else_branch=AssetNode(symbol="SHY"),
            ),
            default_config=_config(
                "2003-01-01",
                rebalance=RebalanceConfig(signal_eval_frequency="monthly"),
            ),
        ),
        StrategyPreset(
            id="dual-momentum-gem",
            name="Dual Momentum (GEM)",
            description="Absolute momentum gate with relative momentum inside equities.",
            tags=["momentum", "timing"],
            tree=IfElseNode(
                conditions=[
                    Condition(
                        left=IndicatorOperand(
                            symbol="SPY", indicator="cum_return", window=252
                        ),
                        operator=">",
                        right=IndicatorOperand(
                            symbol="SHY", indicator="cum_return", window=252
                        ),
                    )
                ],
                then_branch=FilterRankNode(
                    metric="cum_return",
                    window=252,
                    select="top",
                    count=1,
                    candidates=[AssetNode(symbol="SPY"), AssetNode(symbol="VXUS")],
                ),
                else_branch=AssetNode(symbol="BND"),
            ),
            default_config=_config(
                "2012-01-01",
                rebalance=RebalanceConfig(signal_eval_frequency="monthly"),
            ),
        ),
        StrategyPreset(
            id="buy-the-dip-dca",
            name="Buy-the-Dip Step-up DCA",
            description="$1000 monthly DCA with 5%/yr step-up and drawdown boosts.",
            tags=["dca", "accumulation"],
            tree=_weight([0.7, 0.3], ["VOO", "QQQ"]),
            default_config=_config(
                "2011-01-01",
                dca=DcaConfig(
                    frequency="monthly",
                    base_amount=1000.0,
                    step_up_mode="fixed_pct",
                    step_up_rate=0.05,
                    drawdown_boost_target="portfolio",
                    drawdown_boost_tiers=[
                        DrawdownBoostTier(threshold=-0.10, boost_pct=0.25),
                        DrawdownBoostTier(threshold=-0.20, boost_pct=0.50),
                    ],
                ),
            ),
        ),
        StrategyPreset(
            id="fire-4-percent",
            name="FIRE 4% Rule",
            description="$1M starting portfolio withdrawing 4%/yr monthly, CPI adjusted.",
            tags=["retirement", "withdrawal"],
            tree=_weight([0.75, 0.25], ["VTI", "BND"]),
            default_config=_config(
                "2000-01-01",
                initial_capital=1_000_000.0,
                withdrawal=WithdrawalConfig(
                    frequency="monthly",
                    mode="percent_of_portfolio",
                    annual_rate=0.04,
                    cpi_adjusted=True,
                ),
            ),
        ),
        StrategyPreset(
            id="spy-200ma-inverse",
            name="SPY 200MA Long / Inverse (SH)",
            description="Hold SPY while price is above its 200-day SMA, else rotate into SH (-1x S&P 500 inverse ETF).",
            tags=["trend", "timing", "inverse"],
            tree=IfElseNode(
                conditions=[
                    Condition(
                        left=IndicatorOperand(symbol="SPY", indicator="price"),
                        operator=">",
                        right=IndicatorOperand(
                            symbol="SPY", indicator="sma", window=200
                        ),
                    )
                ],
                then_branch=AssetNode(symbol="SPY"),
                else_branch=AssetNode(symbol="SH"),
            ),
            default_config=_config(
                "2007-01-01",
                rebalance=RebalanceConfig(signal_eval_frequency="monthly"),
            ),
        ),
    ]
    for preset in presets:
        preset.tree = validate_strategy_tree(preset.tree).tree
    return presets
