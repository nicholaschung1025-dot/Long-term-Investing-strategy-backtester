"""Parquet cache manager (incremental + split refetch + CSV lock) and date aligner."""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import threading
import uuid
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Literal

import numpy as np
import pandas as pd
from pydantic import BaseModel, Field

from backend.engine.config import SUPPORTED_CURRENCIES
from backend.engine.indicators import CASH_SYMBOL, compute_adjusted_ohlc
from backend.engine.simulator import MarketFrame, SymbolFrame

from .provider import (
    CsvImportProvider,
    DataProvider,
    FredProvider,
    normalize_equity_frame,
)

_MACRO_SPEC: dict[str, tuple[str, bool, int]] = {
    "CPI_YOY": ("CPIAUCSL", True, 1),
    "DTB3": ("DTB3", False, 0),
    "DGS10": ("DGS10", False, 0),
    "T10Y2Y": ("T10Y2Y", False, 0),
    "FEDFUNDS": ("FEDFUNDS", False, 1),
    "UNRATE": ("UNRATE", False, 1),
}

YAHOO_FX_PAIRS: dict[str, tuple[str, bool, float]] = {
    "HKD": ("USDHKD=X", True, 7.80),
    "TWD": ("USDTWD=X", True, 31.50),
    "JPY": ("USDJPY=X", True, 150.0),
    "CNY": ("USDCNY=X", True, 7.20),
    "EUR": ("EURUSD=X", False, 1.08),
    "GBP": ("GBPUSD=X", False, 1.27),
}


_CACHE_SYMBOL_RE = re.compile(r"^[A-Z0-9^._=\-]{1,32}$")
_WINDOWS_RESERVED_SYMBOLS = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


def _normalize_cache_symbol(symbol: str) -> str:
    sym = symbol.strip().upper()
    if (
        not _CACHE_SYMBOL_RE.fullmatch(sym)
        or ".." in sym
        or not any(ch.isalnum() for ch in sym)
        or sym.split(".", 1)[0] in _WINDOWS_RESERVED_SYMBOLS
    ):
        raise ValueError(f"Invalid symbol: {symbol!r}")
    return sym


def parse_currency_cash_symbol(symbol: str) -> str | None:
    norm = symbol.strip().upper()
    if norm.startswith("CASH_") and norm[5:] in SUPPORTED_CURRENCIES:
        return norm[5:]
    return None


def infer_symbol_currency(
    symbol: str,
    overrides: dict[str, str] | None = None,
    base_currency: str = "USD",
) -> str:
    if symbol.strip().upper() == CASH_SYMBOL:
        return base_currency.strip().upper()

    if (ccy := parse_currency_cash_symbol(symbol)) is not None:
        return ccy

    normalized = symbol.strip().upper()
    if overrides:
        for raw_key, raw_value in overrides.items():
            key = raw_key.strip().upper()
            if key and key == normalized:
                value = raw_value.strip().upper()
                if value:
                    return value

    if normalized.endswith(".HK"):
        return "HKD"
    if normalized.endswith(".TW") or normalized.endswith(".TWO"):
        return "TWD"
    if normalized.endswith(".T"):
        return "JPY"
    if normalized.endswith(".L"):
        return "GBP"
    if normalized.endswith((".DE", ".PA", ".AS", ".MI")):
        return "EUR"
    if normalized.endswith((".SS", ".SZ")):
        return "CNY"
    return "USD"


class MacroSeriesProvenance(BaseModel):
    series: str
    fred_id: str
    source: str  # e.g. "fred" | "fred_bundled" | "unknown"
    last_observation_date: str | None = None
    missing_months: list[str] = Field(default_factory=list)
    stale_days: int = 0
    fallback_used: bool = False


class AlignmentNotice(BaseModel):
    requested_start_date: str
    requested_end_date: str
    effective_start_date: str
    effective_end_date: str
    warmup_days_applied: int
    trimmed_start: bool
    trimmed_end: bool
    constraining_start_symbols: list[str] = Field(default_factory=list)
    constraining_end_symbols: list[str] = Field(default_factory=list)
    macro_fallback_used: bool = False
    macro_provenance: list[MacroSeriesProvenance] = Field(default_factory=list)
    message: str = ""
    data_fingerprint: str | None = None
    symbol_provenance: dict[str, str] = Field(default_factory=dict)


_MONTHLY_MACRO_FRED_IDS = {"CPIAUCSL", "FEDFUNDS", "UNRATE"}
_MACRO_STALE_DAYS_MONTHLY = 45
_MACRO_STALE_DAYS_DAILY = 10


def _build_macro_provenance(
    cache_mgr: ParquetCacheManager,
    series_name: str,
    fred_id: str,
    raw: pd.Series,
    *,
    fallback_used: bool,
    is_monthly: bool,
    window_start: pd.Timestamp | None,
    window_end: pd.Timestamp | None,
) -> MacroSeriesProvenance:
    get_meta = getattr(cache_mgr, "get_meta", None)
    meta = get_meta(fred_id) if callable(get_meta) else None
    if fallback_used:
        source = "fred_bundled"
    elif meta is not None:
        source = meta.source
    else:
        source = "fred"
    last_obs = raw.index[-1] if len(raw.index) else None
    missing_months: list[str] = []
    if is_monthly and last_obs is not None and window_start is not None and window_end is not None:
        clipped = raw.index[(raw.index >= window_start) & (raw.index <= window_end)]
        months = sorted({pd.Timestamp(d.year, d.month, 1) for d in clipped})
        for prev, nxt in zip(months, months[1:]):
            cur = prev + pd.DateOffset(months=1)
            while cur < nxt:
                missing_months.append(cur.strftime("%Y-%m-%d"))
                cur += pd.DateOffset(months=1)
    stale_days = 0
    if last_obs is not None and window_end is not None and window_end > last_obs:
        stale_days = int((window_end - last_obs).days)
    return MacroSeriesProvenance(
        series=series_name,
        fred_id=fred_id,
        source=source,
        last_observation_date=last_obs.strftime("%Y-%m-%d") if last_obs is not None else None,
        missing_months=missing_months,
        stale_days=stale_days,
        fallback_used=fallback_used,
    )


def _format_fingerprint_value(value: object) -> str:
    try:
        numeric = float(value)
    except (TypeError, ValueError):
        return "nan"
    return f"{numeric:.6f}" if math.isfinite(numeric) else "nan"


def _update_series_hash(
    hasher: "hashlib._Hash", label: str, series: pd.Series, dates: pd.DatetimeIndex
) -> None:
    hasher.update(label.encode("utf-8"))
    hasher.update(b"\n")
    aligned = series if series.index.equals(dates) else series.reindex(dates)
    try:
        arr = aligned.to_numpy(dtype=float, copy=False)
        hasher.update(
            "".join(
                f"{v:.6f}\n" if math.isfinite(v) else "nan\n" for v in arr
            ).encode("ascii")
        )
    except (TypeError, ValueError):
        for value in aligned.to_numpy():
            hasher.update(_format_fingerprint_value(value).encode("ascii"))
            hasher.update(b"\n")


def compute_market_provenance(market: MarketFrame) -> tuple[str, dict[str, str]]:
    """Build a deterministic data fingerprint and per-symbol provenance summaries."""
    dates = pd.DatetimeIndex(market.dates)
    date_strs = [ts.strftime("%Y-%m-%d") for ts in dates]
    date_bytes = "".join(f"date:{date_str}\n" for date_str in date_strs).encode(
        "ascii"
    )
    overall = hashlib.sha256()
    if market.base_currency != "USD":
        overall.update(f"base_currency:{market.base_currency}\n".encode("ascii"))
    overall.update(date_bytes)

    symbol_provenance: dict[str, str] = {}
    for sym in sorted(market.symbols):
        if sym == CASH_SYMBOL:
            continue
        frame = market.symbols[sym]
        sym_hasher = hashlib.sha256()
        sym_hasher.update(f"symbol:{sym}\n".encode("utf-8"))
        sym_hasher.update(date_bytes)
        for label, series in (
            ("adj_close", frame.adj_close),
            ("close", frame.close),
            ("open", frame.open),
            ("dividend", frame.dividend),
        ):
            _update_series_hash(sym_hasher, label, series, dates)
        if frame.fx_rate is not None:
            _update_series_hash(sym_hasher, "fx_rate", frame.fx_rate, dates)

        sym_digest = sym_hasher.hexdigest()
        overall.update(b"symbol:")
        overall.update(sym.encode("utf-8"))
        overall.update(b"\n")
        overall.update(sym_digest.encode("ascii"))
        overall.update(b"\n")
        if frame.fx_rate is not None:
            _update_series_hash(overall, "fx_rate", frame.fx_rate, dates)

        if not date_strs:
            symbol_provenance[sym] = ""
        else:
            symbol_provenance[sym] = (
                f"{date_strs[0]}..{date_strs[-1]} "
                f"({len(date_strs)}d) #{sym_digest[:8]}"
            )

    _update_series_hash(overall, "cpi_index", market.cpi_index, dates)
    _update_series_hash(overall, "tbill_rate", market.tbill_rate, dates)
    for name in sorted(market.macro_series):
        _update_series_hash(overall, f"macro:{name}", market.macro_series[name], dates)

    return overall.hexdigest()[:16], symbol_provenance


class CacheMeta(BaseModel):
    symbol: str
    source: Literal["yfinance", "fred", "fred_bundled", "csv"]
    first_date: str
    last_date: str
    row_count: int
    last_fetched_at: str


class ParquetCacheManager:
    """Manages local Parquet caches for equities and FRED macro series."""

    def __init__(
        self,
        cache_dir: Path,
        provider: DataProvider,
        fred: FredProvider,
        freshness_days: int = 1,
        meta_reader: Callable[[str], CacheMeta | None] | None = None,
        meta_writer: Callable[[CacheMeta], None] | None = None,
        meta_lister: Callable[[], list[CacheMeta]] | None = None,
    ) -> None:
        self.cache_dir = Path(cache_dir)
        self.market_dir = self.cache_dir / "market"
        self.macro_dir = self.cache_dir / "macro"
        self.market_dir.mkdir(parents=True, exist_ok=True)
        self.macro_dir.mkdir(parents=True, exist_ok=True)
        self.meta_file = self.cache_dir / "meta.json"
        self.provider = provider
        self.fred = fred
        self.csv_provider = CsvImportProvider()
        self.freshness_days = freshness_days
        self._meta_reader = meta_reader
        self._meta_writer = meta_writer
        self._meta_lister = meta_lister
        self._lock_guard = threading.Lock()
        self._meta_lock = threading.RLock()
        self._symbol_locks: dict[str, threading.RLock] = {}

    def _symbol_lock(self, symbol: str) -> threading.RLock:
        key = symbol.strip().upper()
        with self._lock_guard:
            lock = self._symbol_locks.get(key)
            if lock is None:
                lock = threading.RLock()
                self._symbol_locks[key] = lock
            return lock

    def _read_sidecar(self) -> dict[str, dict]:
        if not self.meta_file.exists():
            return {}
        try:
            return json.loads(self.meta_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}

    def _write_sidecar(self, data: dict[str, dict]) -> None:
        tmp_path = self.meta_file.with_name(
            f".{self.meta_file.name}.{uuid.uuid4().hex}.tmp"
        )
        try:
            tmp_path.write_text(json.dumps(data, indent=2), encoding="utf-8")
            os.replace(tmp_path, self.meta_file)
        finally:
            tmp_path.unlink(missing_ok=True)

    def get_meta(self, symbol: str) -> CacheMeta | None:
        sym = symbol.strip().upper()
        if self._meta_reader is not None:
            return self._meta_reader(sym)
        raw = self._read_sidecar().get(sym)
        return CacheMeta.model_validate(raw) if raw is not None else None

    def _save_meta(self, meta: CacheMeta) -> None:
        if self._meta_writer is not None:
            self._meta_writer(meta)
        with self._meta_lock:
            data = self._read_sidecar()
            data[meta.symbol] = meta.model_dump()
            self._write_sidecar(data)

    def list_meta(self) -> list[CacheMeta]:
        if self._meta_lister is not None:
            return self._meta_lister()
        return [CacheMeta.model_validate(v) for v in self._read_sidecar().values()]

    def _equity_path(self, symbol: str) -> Path:
        return self.market_dir / f"{_normalize_cache_symbol(symbol)}.parquet"

    def _macro_path(self, series_id: str) -> Path:
        return self.macro_dir / f"{_normalize_cache_symbol(series_id)}.parquet"

    def _is_fresh(self, meta: CacheMeta | None, end_date: str | None = None) -> bool:
        """Freshness is calendar-age based (``freshness_days`` since last fetch)."""
        if meta is None:
            return False
        now = datetime.now(timezone.utc)
        try:
            fetched = datetime.fromisoformat(meta.last_fetched_at)
        except ValueError:
            return False
        if fetched.tzinfo is None:
            fetched = fetched.replace(tzinfo=timezone.utc)
        if (now - fetched) > timedelta(days=self.freshness_days):
            return False
        if end_date is not None:
            try:
                requested_end = pd.Timestamp(end_date).normalize()
                cached_last = pd.Timestamp(meta.last_date).normalize()
            except (TypeError, ValueError):
                return False
            if pd.isna(requested_end) or pd.isna(cached_last):
                return False
            target_end = min(requested_end, pd.Timestamp.now().normalize())
            if (target_end - cached_last).days > 7:
                return False
        return True

    def _write_equity(
        self, symbol: str, df: pd.DataFrame, source: Literal["yfinance", "csv"]
    ) -> CacheMeta:
        sym = _normalize_cache_symbol(symbol)
        norm = normalize_equity_frame(df)
        if norm.empty:
            raise ValueError(f"No market data returned for ticker {sym}")
        with self._symbol_lock(sym):
            path = self._equity_path(sym)
            tmp_path = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
            try:
                norm.to_parquet(tmp_path)
                os.replace(tmp_path, path)
            finally:
                tmp_path.unlink(missing_ok=True)
            meta = CacheMeta(
                symbol=sym,
                source=source,
                first_date=norm.index[0].strftime("%Y-%m-%d"),
                last_date=norm.index[-1].strftime("%Y-%m-%d"),
                row_count=len(norm),
                last_fetched_at=datetime.now(timezone.utc).isoformat(),
            )
            self._save_meta(meta)
            return meta

    def get_equity(
        self,
        symbol: str,
        end_date: str | None = None,
        *,
        offline_only: bool = False,
        force_refresh: bool = False,
    ) -> pd.DataFrame:
        sym = symbol.strip().upper()
        with self._symbol_lock(sym):
            return self._get_equity_locked(
                symbol,
                end_date,
                offline_only=offline_only,
                force_refresh=force_refresh,
            )

    def _get_equity_locked(
        self,
        symbol: str,
        end_date: str | None = None,
        *,
        offline_only: bool = False,
        force_refresh: bool = False,
    ) -> pd.DataFrame:
        # 讀取股票 Parquet 快取；若來源為使用者匯入 CSV 則鎖定不被線上刷新覆寫
        sym = symbol.strip().upper()
        path = self._equity_path(sym)
        meta = self.get_meta(sym)

        # CSV overrides are strictly locked against auto or force refresh
        if meta is not None and meta.source == "csv" and path.exists():
            return normalize_equity_frame(pd.read_parquet(path))

        if offline_only:
            if not path.exists():
                raise FileNotFoundError(
                    f"Ticker {sym} is not cached for offline mode"
                )
            return normalize_equity_frame(pd.read_parquet(path))

        if path.exists() and not force_refresh and self._is_fresh(meta, end_date):
            return normalize_equity_frame(pd.read_parquet(path))

        if path.exists() and not force_refresh and meta is not None:
            existing = normalize_equity_frame(pd.read_parquet(path))
            last_ts = existing.index[-1]
            delta_start = (last_ts - pd.Timedelta(days=5)).strftime("%Y-%m-%d")
            delta = normalize_equity_frame(
                self.provider.fetch_equity_history(sym, start=delta_start, end=end_date)
            )
            # Detect any stock split in the delta window (new or overlapping rows):
            # it invalidates every previously stored split-adjusted price.
            overlap = delta[delta.index >= last_ts]
            split_triggered = not overlap.empty and bool(
                (overlap["Stock Splits"].abs() > 1e-9).any()
            )
            if split_triggered:
                full = self.provider.fetch_equity_history(sym, start="1970-01-01", end=end_date)
                self._write_equity(sym, full, "yfinance")
                return normalize_equity_frame(full)

            if delta.empty or delta.index.max() <= last_ts:
                self._save_meta(
                    meta.model_copy(
                        update={"last_fetched_at": datetime.now(timezone.utc).isoformat()}
                    )
                )
                return existing

            combined = pd.concat([existing, delta])
            combined = combined[~combined.index.duplicated(keep="last")].sort_index()
            self._write_equity(sym, combined, "yfinance")
            return normalize_equity_frame(combined)

        full = self.provider.fetch_equity_history(sym, start="1970-01-01", end=end_date)
        self._write_equity(sym, full, "yfinance")
        return normalize_equity_frame(full)

    def refresh_equity(self, symbol: str, *, force: bool = True) -> CacheMeta | None:
        sym = symbol.strip().upper()
        with self._symbol_lock(sym):
            meta = self.get_meta(sym)
            if meta is not None and meta.source == "csv":
                return None
            self._get_equity_locked(sym, force_refresh=force)
            return self.get_meta(sym)

    def import_csv(self, symbol: str, content: bytes | str) -> CacheMeta:
        sym = _normalize_cache_symbol(symbol)
        with self._symbol_lock(sym):
            parsed = self.csv_provider.parse_csv(content)
            return self._write_equity(sym, parsed, "csv")

    def reset_csv_override(self, symbol: str) -> CacheMeta:
        sym = _normalize_cache_symbol(symbol)
        with self._symbol_lock(sym):
            full = self.provider.fetch_equity_history(sym, start="1970-01-01")
            return self._write_equity(sym, full, "yfinance")

    def get_macro(
        self,
        series_id: str,
        *,
        offline_only: bool = False,
        force_refresh: bool = False,
    ) -> tuple[pd.Series, bool]:
        sid = series_id.strip().upper()
        path = self._macro_path(sid)
        meta = self.get_meta(sid)

        if offline_only:
            if path.exists():
                df = pd.read_parquet(path)
                fallback = meta is not None and meta.source == "fred_bundled"
                return df["value"].astype(float), fallback
            series, _ = self.fred._fetch_bundled(sid)
            return series, True

        if path.exists() and not force_refresh and self._is_fresh(meta, None):
            df = pd.read_parquet(path)
            fallback = meta is not None and meta.source == "fred_bundled"
            return df["value"].astype(float), fallback

        series, note = self.fred.fetch_series(sid)
        fallback_used = note.startswith("bundled:")
        df = pd.DataFrame({"value": series.to_numpy(dtype=float)}, index=series.index)
        df.index.name = "Date"
        df.to_parquet(path)
        self._save_meta(
            CacheMeta(
                symbol=sid,
                source="fred_bundled" if fallback_used else "fred",
                first_date=series.index[0].strftime("%Y-%m-%d"),
                last_date=series.index[-1].strftime("%Y-%m-%d"),
                row_count=len(series),
                last_fetched_at=datetime.now(timezone.utc).isoformat(),
            )
        )
        return series, fallback_used


def align_market_frame(
    symbols: list[str],
    start_date: str,
    end_date: str,
    warmup_days: int,
    inflation_mode: str,
    fixed_inflation_rate: float,
    cash_yield_mode: str,
    cache_mgr: ParquetCacheManager,
    offline_only: bool = False,
    macro_series: list[str] | None = None,
    base_currency: str = "USD",
    symbol_currencies: dict[str, str] | None = None,
    fx_enabled: bool = False,
) -> tuple[MarketFrame, AlignmentNotice]:
    # 依所有策略標的之交集交易日對齊資料，保留有效起日之前 warmup_days 根 K 線以計算均線/波動率
    effective_base_currency = base_currency.strip().upper() if fx_enabled else "USD"
    req_start_ts = pd.Timestamp(start_date)
    req_end_ts = pd.Timestamp(end_date)
    currency_cash_symbols = sorted(
        {
            s.strip().upper()
            for s in symbols
            if parse_currency_cash_symbol(s) is not None
        }
    )
    equity_symbols = sorted(
        {
            s.strip().upper()
            for s in symbols
            if s.strip().upper() != CASH_SYMBOL
            and parse_currency_cash_symbol(s) is None
        }
    )
    has_base_cash = any(s.strip().upper() == CASH_SYMBOL for s in symbols)
    if not equity_symbols and not currency_cash_symbols and not has_base_cash:
        raise ValueError("At least one non-CASH symbol is required to align market dates")

    frames: dict[str, pd.DataFrame] = {
        sym: cache_mgr.get_equity(sym, end_date=end_date, offline_only=offline_only)
        for sym in equity_symbols
    }

    symbol_ccy: dict[str, str] = {
        sym: (
            infer_symbol_currency(
                sym, symbol_currencies, base_currency=effective_base_currency
            )
            if fx_enabled
            else "USD"
        )
        for sym in frames
    }
    for sym in currency_cash_symbols:
        ccy = parse_currency_cash_symbol(sym)
        assert ccy is not None
        symbol_ccy[sym] = ccy

    needed_currencies: set[str] = {
        symbol_ccy[sym]
        for sym in currency_cash_symbols
        if symbol_ccy[sym] != effective_base_currency
    }
    if fx_enabled:
        needed_currencies.update(
            ccy
            for ccy in (symbol_ccy[sym] for sym in frames)
            if ccy != effective_base_currency
        )

    currencies_to_resolve = set(needed_currencies)
    if effective_base_currency != "USD":
        currencies_to_resolve.add(effective_base_currency)
    fx_prefetch: dict[str, pd.DataFrame | None] = {}
    for ccy in sorted(currencies_to_resolve):
        if ccy == "USD":
            continue
        if ccy not in YAHOO_FX_PAIRS:
            raise ValueError(f"Unsupported currency: {ccy}")
        pair_ticker = YAHOO_FX_PAIRS[ccy][0]
        try:
            fx_prefetch[ccy] = cache_mgr.get_equity(
                pair_ticker, end_date=end_date, offline_only=offline_only
            )
        except FileNotFoundError:
            if not offline_only:
                raise
            fx_prefetch[ccy] = None

    if equity_symbols:
        # Build intersected trading index across all symbols up to req_end_ts
        common_index: pd.DatetimeIndex | None = None
        for df in frames.values():
            idx = df.index[df.index <= req_end_ts]
            common_index = idx if common_index is None else common_index.intersection(idx)

        if common_index is None or len(common_index) <= warmup_days:
            raise ValueError(
                f"Insufficient overlapping history for symbols {equity_symbols} "
                f"with warmup_days={warmup_days}"
            )
        common_index = common_index.sort_values()
    else:
        common_index = None
        for fx_df in fx_prefetch.values():
            if fx_df is None or fx_df.empty:
                continue
            idx = fx_df.index[fx_df.index <= req_end_ts]
            if len(idx) == 0:
                continue
            common_index = (
                idx if common_index is None else common_index.intersection(idx)
            )
        if common_index is None or len(common_index) <= warmup_days:
            common_index = pd.bdate_range(
                req_start_ts - pd.Timedelta(days=max(warmup_days * 2 + 10, 30)),
                req_end_ts,
            )
        common_index = common_index.sort_values()
    # 尋找請求起始日後（含）且具備足夠 warmup 的首個交易日索引
    pos_req_start = int(common_index.searchsorted(req_start_ts, side="left"))
    effective_start_idx = max(pos_req_start, warmup_days)
    if effective_start_idx >= len(common_index):
        raise ValueError("Effective start date exceeds available overlapping history")

    # Trim leading excess history beyond warmup_days before effective_start_idx
    keep_from = max(0, effective_start_idx - warmup_days)
    aligned_dates = common_index[keep_from:]
    effective_start_idx = effective_start_idx - keep_from

    eff_start_str = aligned_dates[effective_start_idx].strftime("%Y-%m-%d")
    eff_end_str = aligned_dates[-1].strftime("%Y-%m-%d")

    trimmed_start = aligned_dates[effective_start_idx] > req_start_ts
    trimmed_end = aligned_dates[-1] < req_end_ts

    constraining_start: list[str] = []
    if trimmed_start:
        for sym, df in frames.items():
            sym_dates = df.index
            if len(sym_dates) > warmup_days and sym_dates[warmup_days] >= aligned_dates[effective_start_idx]:
                constraining_start.append(sym)
            elif sym_dates[0] > req_start_ts - pd.Timedelta(days=max(warmup_days * 2, 10)):
                if sym not in constraining_start:
                    constraining_start.append(sym)

    constraining_end: list[str] = []
    if trimmed_end:
        for sym, df in frames.items():
            if df.index[-1] <= aligned_dates[-1]:
                constraining_end.append(sym)

    fx_usd_per_ccy: dict[str, pd.Series] = {}
    fx_fallback = False
    if needed_currencies:
        for ccy in sorted(currencies_to_resolve):
            if ccy == "USD":
                fx_usd_per_ccy["USD"] = pd.Series(
                    1.0, index=aligned_dates, dtype=float
                )
                continue
            if ccy not in YAHOO_FX_PAIRS:
                raise ValueError(f"Unsupported currency: {ccy}")
            _, invert_to_usd, offline_fallback = YAHOO_FX_PAIRS[ccy]
            fallback_usd = (
                1.0 / offline_fallback if invert_to_usd else offline_fallback
            )
            fx_df: pd.DataFrame | None = fx_prefetch.get(ccy)

            if fx_df is None or fx_df.empty:
                fx_fallback = True
                quote = offline_fallback
                usd_per_local = 1.0 / quote if invert_to_usd else quote
                aligned_fx = pd.Series(
                    usd_per_local, index=aligned_dates, dtype=float
                )
            else:
                price_col = "Close" if "Close" in fx_df.columns else "Adj Close"
                raw_fx = pd.to_numeric(
                    fx_df[price_col], errors="coerce"
                ).astype(float)
                if raw_fx.dropna().empty:
                    fx_fallback = True
                    quote = offline_fallback
                    usd_per_local = 1.0 / quote if invert_to_usd else quote
                    aligned_fx = pd.Series(
                        usd_per_local, index=aligned_dates, dtype=float
                    )
                else:
                    raw_fx = raw_fx[
                        ~raw_fx.index.duplicated(keep="last")
                    ].sort_index()
                    raw_fx = raw_fx.where(raw_fx > 0.0).ffill()
                    if raw_fx.dropna().empty:
                        fx_fallback = True
                        quote = offline_fallback
                        usd_per_local = 1.0 / quote if invert_to_usd else quote
                        aligned_fx = pd.Series(
                            usd_per_local, index=aligned_dates, dtype=float
                        )
                    else:
                        if invert_to_usd:
                            raw_fx = 1.0 / raw_fx
                        union_idx_fx = raw_fx.index.union(aligned_dates).sort_values()
                        aligned_fx = (
                            raw_fx.reindex(union_idx_fx)
                            .ffill()
                            .reindex(aligned_dates)
                            .astype(float)
                        )
                        if aligned_fx.isna().any():
                            fx_fallback = True
                            aligned_fx = aligned_fx.fillna(fallback_usd)
            fx_usd_per_ccy[ccy] = aligned_fx

    symbol_frames: dict[str, SymbolFrame] = {}
    ohlcv_frames: dict[str, pd.DataFrame] = {}
    for sym, df in frames.items():
        sub = df.reindex(aligned_dates)
        ccy = symbol_ccy[sym]
        fx_series: pd.Series | None = None
        if fx_enabled and ccy != effective_base_currency:
            usd_per_local = fx_usd_per_ccy[ccy]
            if effective_base_currency == "USD":
                fx_series = usd_per_local
            else:
                fx_series = usd_per_local / fx_usd_per_ccy[effective_base_currency]
        opens = sub["Open"]
        closes = sub["Close"]
        dividends = sub["Dividends"]
        if fx_series is not None:
            opens = opens * fx_series
            closes = closes * fx_series
            dividends = dividends * fx_series
        symbol_frames[sym] = SymbolFrame(
            open=opens,
            close=closes,
            adj_close=sub["Adj Close"],
            dividend=dividends,
            currency=ccy,
            fx_rate=fx_series,
        )
        adjusted = compute_adjusted_ohlc(df).reindex(aligned_dates)
        ohlc = {}
        for column in ("Open", "High", "Low", "Close"):
            if column in adjusted.columns:
                ohlc[column] = (
                    pd.to_numeric(adjusted[column], errors="coerce")
                    .astype(float)
                    .ffill()
                )
        if "Volume" in adjusted.columns:
            ohlc["Volume"] = (
                pd.to_numeric(adjusted["Volume"], errors="coerce")
                .astype(float)
                .fillna(0.0)
            )
        ohlcv_frames[sym] = pd.DataFrame(ohlc, index=aligned_dates)

    for sym in currency_cash_symbols:
        ccy = parse_currency_cash_symbol(sym)
        assert ccy is not None
        fx_series: pd.Series | None = None
        if ccy != effective_base_currency:
            usd_per_local = fx_usd_per_ccy[ccy]
            if effective_base_currency == "USD":
                fx_series = usd_per_local
            else:
                fx_series = usd_per_local / fx_usd_per_ccy[effective_base_currency]
        unit_series = (
            fx_series
            if fx_series is not None
            else pd.Series(1.0, index=aligned_dates, dtype=float)
        )
        symbol_frames[sym] = SymbolFrame(
            open=unit_series,
            close=unit_series,
            adj_close=unit_series,
            dividend=pd.Series(0.0, index=aligned_dates, dtype=float),
            currency=ccy,
            fx_rate=fx_series,
        )
        ohlcv_frames[sym] = pd.DataFrame(
            {
                "Open": unit_series,
                "High": unit_series,
                "Low": unit_series,
                "Close": unit_series,
                "Volume": 0.0,
            },
            index=aligned_dates,
        )

    macro_fallback = False
    macro_provenance: list[MacroSeriesProvenance] = []
    recorded_macro_series: set[str] = set()
    macro_window_start = (
        aligned_dates[0] - pd.DateOffset(months=13) if len(aligned_dates) else None
    )
    macro_window_end = aligned_dates[-1] if len(aligned_dates) else None

    def record_macro_provenance(
        series_name: str,
        fred_id: str,
        raw: pd.Series,
        fallback_used: bool,
        is_monthly: bool,
    ) -> None:
        if series_name in recorded_macro_series:
            return
        recorded_macro_series.add(series_name)
        macro_provenance.append(
            _build_macro_provenance(
                cache_mgr,
                series_name,
                fred_id,
                raw,
                fallback_used=fallback_used,
                is_monthly=is_monthly,
                window_start=macro_window_start,
                window_end=macro_window_end,
            )
        )

    # CPI index normalized to 1.0 at effective_start_idx
    if inflation_mode == "none":
        cpi_series = pd.Series(1.0, index=aligned_dates, dtype=float)
    elif inflation_mode == "fixed_rate":
        origin = aligned_dates[effective_start_idx]
        elapsed_years = (aligned_dates - origin).days.to_numpy(dtype=float) / 365.25
        cpi_vals = np.power(1.0 + fixed_inflation_rate, elapsed_years)
        cpi_series = pd.Series(cpi_vals, index=aligned_dates, dtype=float)
    else:
        raw_cpi, fb_cpi = cache_mgr.get_macro("CPIAUCSL", offline_only=offline_only)
        macro_fallback = macro_fallback or fb_cpi
        raw_cpi = raw_cpi[~raw_cpi.index.duplicated(keep="last")].sort_index()
        if inflation_mode == "historical_cpi":
            record_macro_provenance("CPIAUCSL", "CPIAUCSL", raw_cpi, fb_cpi, True)
        union_idx = raw_cpi.index.union(aligned_dates).sort_values()
        interp = raw_cpi.reindex(union_idx).interpolate(method="time").ffill()
        cpi_aligned = interp.reindex(aligned_dates).astype(float)
        if not np.isfinite(
            cpi_aligned.iloc[effective_start_idx:].to_numpy(dtype=float)
        ).all():
            raise ValueError("CPI data does not cover requested date range")
        base_cpi = float(cpi_aligned.iloc[effective_start_idx])
        cpi_series = cpi_aligned / (base_cpi if base_cpi > 0.0 else 1.0)

    # T-Bill annual rate (decimal, e.g. 0.04 for 4%)
    raw_tbill, fb_tbill = cache_mgr.get_macro("DTB3", offline_only=offline_only)
    macro_fallback = macro_fallback or fb_tbill
    raw_tbill = raw_tbill[~raw_tbill.index.duplicated(keep="last")].sort_index()
    record_macro_provenance("DTB3", "DTB3", raw_tbill, fb_tbill, False)
    tbill_decimal = (raw_tbill / 100.0).reindex(raw_tbill.index.union(aligned_dates)).sort_index().ffill()
    tbill_aligned = tbill_decimal.reindex(aligned_dates).fillna(0.0).astype(float)

    aligned_macro: dict[str, pd.Series] = {}
    for req_name in macro_series or []:
        if req_name not in _MACRO_SPEC:
            raise ValueError(f"Unsupported macro series: {req_name}")
        fred_id, is_yoy, lag_months = _MACRO_SPEC[req_name]
        raw_s, fb_s = cache_mgr.get_macro(fred_id, offline_only=offline_only)
        macro_fallback = macro_fallback or fb_s
        raw_s = raw_s[~raw_s.index.duplicated(keep="last")].sort_index().astype(float)
        record_macro_provenance(
            req_name,
            fred_id,
            raw_s,
            fb_s,
            lag_months > 0 or fred_id in _MONTHLY_MACRO_FRED_IDS,
        )
        if is_yoy:
            prior = raw_s.copy()
            prior.index = prior.index + pd.DateOffset(years=1)
            raw_s = ((raw_s / prior.reindex(raw_s.index)) - 1.0) * 100.0
            raw_s = raw_s.dropna()
        if lag_months > 0:
            raw_s.index = raw_s.index + pd.DateOffset(months=lag_months)
        raw_s = raw_s[~raw_s.index.duplicated(keep="last")].sort_index()
        union_m = raw_s.index.union(aligned_dates).sort_values()
        aligned_macro[req_name] = (
            raw_s.reindex(union_m).ffill().reindex(aligned_dates).astype(float)
        )

    notice_parts: list[str] = []
    if trimmed_start:
        notice_parts.append(
            f"Start trimmed from {start_date} to {eff_start_str} (after {warmup_days}d warmup)"
            + (f" due to {', '.join(constraining_start)}" if constraining_start else "")
            + "."
        )
    if trimmed_end:
        notice_parts.append(
            f"End trimmed from {end_date} to {eff_end_str}"
            + (f" due to {', '.join(constraining_end)}" if constraining_end else "")
            + "."
        )
    if macro_fallback:
        notice_parts.append("Macro series used bundled offline fallback snapshot.")
    fallback_names = [p.series for p in macro_provenance if p.fallback_used]
    if fallback_names:
        notice_parts.append(f"Macro fallback series: {', '.join(fallback_names)}.")
    for prov in macro_provenance:
        if prov.missing_months:
            extra = (
                f" (+{len(prov.missing_months) - 6} more)"
                if len(prov.missing_months) > 6
                else ""
            )
            notice_parts.append(
                f"Macro series {prov.series} ({prov.fred_id}) missing months: "
                f"{', '.join(prov.missing_months[:6])}{extra}."
            )
        stale_limit = (
            _MACRO_STALE_DAYS_MONTHLY
            if prov.fred_id in _MONTHLY_MACRO_FRED_IDS
            else _MACRO_STALE_DAYS_DAILY
        )
        if prov.stale_days > stale_limit:
            notice_parts.append(
                f"Macro series {prov.series} ({prov.fred_id}) stale by "
                f"{prov.stale_days}d (last observation {prov.last_observation_date})."
            )
    if fx_fallback:
        notice_parts.append("FX rates used offline fallback constants for uncached pairs.")

    notice = AlignmentNotice(
        requested_start_date=start_date,
        requested_end_date=end_date,
        effective_start_date=eff_start_str,
        effective_end_date=eff_end_str,
        warmup_days_applied=warmup_days,
        trimmed_start=trimmed_start,
        trimmed_end=trimmed_end,
        constraining_start_symbols=sorted(constraining_start),
        constraining_end_symbols=sorted(constraining_end),
        macro_fallback_used=macro_fallback,
        macro_provenance=macro_provenance,
        message=" ".join(notice_parts),
    )

    frame = MarketFrame(
        dates=aligned_dates,
        effective_start_idx=effective_start_idx,
        symbols=symbol_frames,
        cpi_index=cpi_series,
        tbill_rate=tbill_aligned,
        macro_series=aligned_macro,
        ohlcv_frames=ohlcv_frames,
        base_currency=effective_base_currency,
    )
    data_fingerprint, symbol_provenance = compute_market_provenance(frame)
    notice = notice.model_copy(
        update={
            "data_fingerprint": data_fingerprint,
            "symbol_provenance": symbol_provenance,
        }
    )
    return frame, notice
