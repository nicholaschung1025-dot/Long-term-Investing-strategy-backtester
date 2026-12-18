from __future__ import annotations

import math
from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

SUPPORTED_CURRENCIES = ("USD", "HKD", "TWD", "JPY", "EUR", "GBP", "CNY")
CurrencyCode = Literal["USD", "HKD", "TWD", "JPY", "EUR", "GBP", "CNY"]


class _Model(BaseModel):
    # 所有回測設定模型啟用 extra="forbid"，防止前端錯字或過時欄位默默被忽略
    model_config = ConfigDict(extra="forbid")


def _normalize_window_date(value: str | None) -> str | None:
    if value is None:
        return None
    text = value.strip()
    if not text:
        return None
    try:
        parsed = date.fromisoformat(text)
    except ValueError as exc:
        raise ValueError("date must use YYYY-MM-DD format") from exc
    if len(text) != 10 or parsed.isoformat() != text:
        raise ValueError("date must use YYYY-MM-DD format")
    return text


def _required_iso_date(value: str, field_name: str) -> str:
    normalized = _normalize_window_date(value)
    if normalized is None:
        raise ValueError(f"{field_name} must use YYYY-MM-DD format")
    return normalized


def _finite(value: float, field_name: str) -> float:
    if not math.isfinite(value):
        raise ValueError(f"{field_name} must be finite")
    return value


class DrawdownBoostTier(_Model):
    threshold: float = Field(ge=-1.0, lt=0.0)
    boost_pct: float = Field(ge=0.0)

    @field_validator("boost_pct")
    @classmethod
    def _finite_boost(cls, value: float) -> float:
        if not math.isfinite(value):
            raise ValueError("boost_pct must be finite")
        return value


class DcaConfig(_Model):
    # 定期定額（DCA）設定：支援固定/通膨階梯加碼及依投資組合/參考標的回撤觸發的加倍買進階梯
    frequency: Literal[
        "none", "weekly", "biweekly", "monthly", "quarterly", "annual"
    ] = "none"
    base_amount: float = Field(default=0.0, ge=0.0)
    step_up_mode: Literal["none", "fixed_pct", "cpi"] = "none"
    step_up_rate: float = 0.0
    drawdown_boost_target: Literal["portfolio", "symbol"] = "portfolio"
    drawdown_boost_symbol: str | None = None
    drawdown_boost_tiers: list[DrawdownBoostTier] = Field(default_factory=list)
    dca_on_start_date: bool = True
    start_date: str | None = None
    end_date: str | None = None

    @field_validator("drawdown_boost_symbol")
    @classmethod
    def _normalize_symbol(cls, value: str | None) -> str | None:
        if value is None:
            return None
        symbol = value.strip().upper()
        if not symbol:
            raise ValueError("drawdown_boost_symbol must not be empty")
        return symbol

    @field_validator("start_date", "end_date")
    @classmethod
    def _validate_window_dates(cls, value: str | None) -> str | None:
        return _normalize_window_date(value)

    @field_validator("base_amount")
    @classmethod
    def _finite_base_amount(cls, value: float) -> float:
        return _finite(value, "base_amount")

    @field_validator("step_up_rate")
    @classmethod
    def _validate_step_up_rate(cls, value: float) -> float:
        if not math.isfinite(value) or value <= -1.0:
            raise ValueError("step_up_rate must be finite and greater than -1")
        return value

    @model_validator(mode="after")
    def _validate_window_order(self) -> DcaConfig:
        if (
            self.start_date is not None
            and self.end_date is not None
            and self.start_date > self.end_date
        ):
            raise ValueError("start_date must be <= end_date")
        return self

    @model_validator(mode="after")
    def _require_boost_symbol(self) -> DcaConfig:
        if (
            self.drawdown_boost_target == "symbol"
            and self.drawdown_boost_tiers
            and self.drawdown_boost_symbol is None
        ):
            raise ValueError(
                "drawdown_boost_symbol is required when "
                "drawdown_boost_target='symbol' and boost tiers are set"
            )
        return self


class WithdrawalConfig(_Model):
    # FIRE 退休提領設定：支援固定金額（含 CPI 調整）與按淨值比例提領
    frequency: Literal["none", "monthly", "quarterly", "annual"] = "none"
    mode: Literal["fixed_amount", "percent_of_portfolio"] = "fixed_amount"
    annual_amount: float = Field(default=0.0, ge=0.0)
    annual_rate: float = Field(default=0.0, ge=0.0, le=1.0)
    cpi_adjusted: bool = True
    start_date: str | None = None
    end_date: str | None = None

    @field_validator("start_date", "end_date")
    @classmethod
    def _validate_window_dates(cls, value: str | None) -> str | None:
        return _normalize_window_date(value)

    @field_validator("annual_amount", "annual_rate")
    @classmethod
    def _finite_amounts(cls, value: float) -> float:
        return _finite(value, "withdrawal amount/rate")

    @model_validator(mode="after")
    def _validate_window_order(self) -> WithdrawalConfig:
        if (
            self.start_date is not None
            and self.end_date is not None
            and self.start_date > self.end_date
        ):
            raise ValueError("start_date must be <= end_date")
        return self


class DividendConfig(_Model):
    tax_rate: float = Field(default=0.0, ge=0.0, le=0.50)
    mode: Literal["drip", "cash_pool"] = "drip"
    drip_commission_free: bool = True

    @field_validator("tax_rate")
    @classmethod
    def _finite_tax(cls, value: float) -> float:
        return _finite(value, "tax_rate")


class FrictionConfig(_Model):
    commission_flat: float = Field(default=0.0, ge=0.0)
    commission_bps: float = Field(default=0.0, ge=0.0)
    slippage_bps: float = Field(default=5.0, ge=0.0)
    fx_spread_bps: float = Field(default=0.0, ge=0.0)

    @field_validator(
        "commission_flat", "commission_bps", "slippage_bps", "fx_spread_bps"
    )
    @classmethod
    def _finite_friction(cls, value: float) -> float:
        return _finite(value, "friction")


class RebalanceConfig(_Model):
    calendar: Literal["none", "monthly", "quarterly", "semi_annual", "annual"] = "none"
    drift_threshold: float | None = Field(default=None, gt=0.0, lt=1.0)
    signal_eval_frequency: Literal["daily", "weekly", "monthly"] = "monthly"
    min_trade_threshold: float = Field(default=0.005, ge=0.0, le=1.0)

    @field_validator("drift_threshold", "min_trade_threshold")
    @classmethod
    def _finite_threshold(cls, value: float | None) -> float | None:
        if value is None:
            return None
        return _finite(value, "rebalance threshold")


class BacktestConfig(_Model):
    # 單次回測全域執行環境：本金、下單時點（次日開盤/當日收盤）、現金利息與通膨平減模式
    start_date: str
    end_date: str
    initial_capital: float = Field(default=100000.0, ge=0.0)
    execution_timing: Literal["next_open", "same_close"] = "next_open"
    share_granularity: Literal["fractional", "integer"] = "fractional"
    cash_yield_mode: Literal["zero", "tbill"] = "tbill"
    inflation_mode: Literal["historical_cpi", "fixed_rate", "none"] = "historical_cpi"
    fixed_inflation_rate: float = 0.025
    dca: DcaConfig = Field(default_factory=DcaConfig)
    withdrawal: WithdrawalConfig = Field(default_factory=WithdrawalConfig)
    dividend: DividendConfig = Field(default_factory=DividendConfig)
    friction: FrictionConfig = Field(default_factory=FrictionConfig)
    rebalance: RebalanceConfig = Field(default_factory=RebalanceConfig)
    base_currency: CurrencyCode = "USD"
    symbol_currencies: dict[str, str] = Field(default_factory=dict)
    fx_enabled: bool = False

    @field_validator("symbol_currencies")
    @classmethod
    def _normalize_symbol_currencies(cls, value: dict[str, str]) -> dict[str, str]:
        normalized: dict[str, str] = {}
        for raw_key, raw_value in value.items():
            key = raw_key.strip().upper()
            if not key:
                continue
            currency = raw_value.strip().upper()
            if currency not in SUPPORTED_CURRENCIES:
                raise ValueError(f"Unsupported currency for {key}: {raw_value}")
            normalized[key] = currency
        return normalized

    @field_validator("start_date")
    @classmethod
    def _validate_start_date(cls, value: str) -> str:
        return _required_iso_date(value, "start_date")

    @field_validator("end_date")
    @classmethod
    def _validate_end_date(cls, value: str) -> str:
        return _required_iso_date(value, "end_date")

    @field_validator("fixed_inflation_rate")
    @classmethod
    def _validate_fixed_inflation_rate(cls, value: float) -> float:
        if not math.isfinite(value) or value <= -1.0:
            raise ValueError("fixed_inflation_rate must be finite and greater than -1")
        return value

    @field_validator("initial_capital")
    @classmethod
    def _finite_initial_capital(cls, value: float) -> float:
        return _finite(value, "initial_capital")

    @model_validator(mode="after")
    def _validate_date_order(self) -> BacktestConfig:
        if self.start_date > self.end_date:
            raise ValueError("start_date must be <= end_date")
        return self
