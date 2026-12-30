"""TDD coverage for data providers, the Parquet cache and calendar alignment."""

from __future__ import annotations

from pathlib import Path

import httpx
import pandas as pd
import pytest

from backend.data.cache import (
    CacheMeta,
    ParquetCacheManager,
    align_market_frame,
)
from backend.data.provider import CsvImportProvider, DataProvider, FredProvider

BUNDLED_DIR = Path("data_cache/bundled")


def make_frame(start: str, end: str, close: float = 100.0) -> pd.DataFrame:
    index = pd.bdate_range(start, end, name="Date")
    return pd.DataFrame(
        {
            "Open": close,
            "High": close,
            "Low": close,
            "Close": close,
            "Adj Close": close,
            "Volume": 1_000.0,
            "Dividends": 0.0,
            "Stock Splits": 0.0,
        },
        index=index,
    )


class RecordingProvider(DataProvider):
    def __init__(
        self,
        full: dict[str, pd.DataFrame],
        delta: dict[str, pd.DataFrame] | None = None,
    ) -> None:
        self.full = full
        self.delta = delta or {}
        self.calls: list[dict[str, str | None]] = []

    def fetch_equity_history(
        self,
        symbol: str,
        start: str | None = None,
        end: str | None = None,
    ) -> pd.DataFrame:
        self.calls.append({"symbol": symbol, "start": start, "end": end})
        if start in (None, "1970-01-01"):
            return self.full[symbol].copy()
        if symbol in self.delta:
            return self.delta[symbol].copy()
        return self.full[symbol].loc[str(start) :].copy()


class MetadataStore:
    def __init__(self) -> None:
        self.items: dict[str, CacheMeta] = {}

    def read(self, key: str) -> CacheMeta | None:
        return self.items.get(key)

    def write(self, meta: CacheMeta) -> None:
        self.items[meta.symbol] = meta


def build_manager(
    cache_dir: Path,
    provider: DataProvider,
    store: MetadataStore | None = None,
    freshness_days: int = 1,
) -> ParquetCacheManager:
    fred = FredProvider(bundled_dir=BUNDLED_DIR)
    if store is None:
        return ParquetCacheManager(
            cache_dir=cache_dir,
            provider=provider,
            fred=fred,
            freshness_days=freshness_days,
        )
    return ParquetCacheManager(
        cache_dir=cache_dir,
        provider=provider,
        fred=fred,
        freshness_days=freshness_days,
        meta_reader=store.read,
        meta_writer=store.write,
    )


def age_meta(store: MetadataStore, symbol: str) -> None:
    meta = store.items[symbol]
    store.items[symbol] = meta.model_copy(
        update={"last_fetched_at": "2020-01-01T00:00:00+00:00"}
    )


def test_incremental_cache_detects_new_split_and_triggers_full_refetch(tmp_path: Path):
    full = pd.concat(
        [
            make_frame("2023-12-01", "2024-01-12", 100.0),
            make_frame("2024-01-16", "2024-01-31", 50.0),
        ]
    )
    full.loc[pd.Timestamp("2024-01-16"), "Stock Splits"] = 2.0

    cached_slice = full.loc[:"2024-01-10"].copy()
    delta_slice = full.loc["2024-01-05":].copy()

    provider = RecordingProvider(full={"SPLIT": cached_slice})
    store = MetadataStore()
    manager = build_manager(tmp_path, provider, store)

    seeded = manager.get_equity("SPLIT", force_refresh=True)
    assert list(seeded.index) == list(cached_slice.index)
    assert store.items["SPLIT"].source == "yfinance"
    assert store.items["SPLIT"].last_date == "2024-01-10"

    age_meta(store, "SPLIT")
    provider.full = {"SPLIT": full}
    provider.delta = {"SPLIT": delta_slice}

    refreshed = manager.get_equity("SPLIT")

    starts = [call["start"] for call in provider.calls]
    assert starts[1] != "1970-01-01"
    assert "1970-01-01" in starts[2:], f"expected full refetch, saw {starts}"

    assert len(refreshed) == len(full)
    assert refreshed.index.max() == full.index.max()
    assert refreshed.loc["2024-01-16", "Stock Splits"] == pytest.approx(2.0)
    assert store.items["SPLIT"].last_date == "2024-01-31"
    assert store.items["SPLIT"].row_count == len(full)


def test_csv_override_locked_against_force_refresh_until_reset(tmp_path: Path):
    provider = RecordingProvider(full={"LOCKED": make_frame("2024-01-01", "2024-01-31", 200.0)})
    store = MetadataStore()
    manager = build_manager(tmp_path, provider, store)

    csv_text = "Date,Close,Dividends\n2024-01-02,150.0,0.0\n2024-01-03,151.0,0.0\n"
    meta = manager.import_csv("LOCKED", csv_text)
    assert meta.source == "csv"
    assert meta.first_date == "2024-01-02"
    assert meta.last_date == "2024-01-03"

    calls_before = len(provider.calls)

    forced = manager.get_equity("LOCKED", force_refresh=True)
    assert list(forced["Close"]) == [150.0, 151.0]
    assert manager.refresh_equity("LOCKED") is None
    assert len(provider.calls) == calls_before, "CSV override must not be overwritten"

    standalone = ParquetCacheManager(
        cache_dir=tmp_path,
        provider=provider,
        fred=FredProvider(bundled_dir=BUNDLED_DIR),
    )
    reloaded = standalone.get_equity("LOCKED", force_refresh=True)
    assert list(reloaded["Close"]) == [150.0, 151.0]
    assert len(provider.calls) == calls_before, "sidecar meta.json must survive a new manager"

    rewritten = manager.reset_csv_override("LOCKED")
    assert rewritten.source == "yfinance"
    assert len(provider.calls) == calls_before + 1
    unlocked = manager.get_equity("LOCKED")
    assert unlocked["Close"].iloc[0] == pytest.approx(200.0)


def test_alignment_notice_trims_to_latest_ipo_after_warmup_and_fred_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    aapl = make_frame("2015-01-02", "2021-12-31", 120.0)
    qqqm = make_frame("2020-10-13", "2021-12-31", 90.0)
    provider = RecordingProvider(full={"AAPL": aapl, "QQQM": qqqm})
    store = MetadataStore()
    manager = build_manager(tmp_path, provider, store)

    manager.get_equity("AAPL", force_refresh=True)
    manager.get_equity("QQQM", force_refresh=True)

    def offline(*args, **kwargs):
        raise httpx.ConnectError("no network in tests")

    monkeypatch.setattr(httpx, "get", offline)

    market, notice = align_market_frame(
        symbols=["CASH", "AAPL", "QQQM"],
        start_date="2019-01-01",
        end_date="2021-12-31",
        warmup_days=5,
        inflation_mode="historical_cpi",
        fixed_inflation_rate=0.0,
        cash_yield_mode="tbill",
        cache_mgr=manager,
    )

    assert notice.trimmed_start is True
    assert notice.effective_start_date > "2019-01-01"
    assert notice.effective_start_date == market.dates[market.effective_start_idx].strftime(
        "%Y-%m-%d"
    )
    assert notice.constraining_start_symbols == ["QQQM"]
    assert notice.warmup_days_applied == 5
    assert notice.macro_fallback_used is True
    assert "QQQM" in notice.message

    assert set(market.symbols) == {"AAPL", "QQQM"}
    assert len(market.cpi_index) == len(market.dates)
    assert len(market.tbill_rate) == len(market.dates)
    assert market.cpi_index.iloc[market.effective_start_idx] == pytest.approx(1.0)
    assert (market.tbill_rate >= 0.0).all()
    assert market.symbols["QQQM"].close.index.equals(market.dates)

    offline_dir = tmp_path / "offline"
    offline_provider = RecordingProvider(full={"AAPL": aapl})
    offline_manager = build_manager(offline_dir, offline_provider, MetadataStore())
    offline_manager.get_equity("AAPL", force_refresh=True)

    with pytest.raises(FileNotFoundError, match="QQQM"):
        align_market_frame(
            symbols=["AAPL", "QQQM"],
            start_date="2019-01-01",
            end_date="2021-12-31",
            warmup_days=5,
            inflation_mode="none",
            fixed_inflation_rate=0.0,
            cash_yield_mode="none",
            cache_mgr=offline_manager,
            offline_only=True,
        )


def test_alignment_notice_reports_missing_macro_month(tmp_path: Path):
    aapl = make_frame("2019-01-02", "2021-12-31", 100.0)
    provider = RecordingProvider(full={"AAPL": aapl})
    manager = build_manager(tmp_path, provider, MetadataStore())
    manager.get_equity("AAPL", force_refresh=True)

    cpi_index = pd.date_range("2018-01-01", "2022-12-01", freq="MS")
    cpi_index = cpi_index[cpi_index != pd.Timestamp("2020-06-01")]
    cpi = pd.Series(
        [100.0 + i for i in range(len(cpi_index))], index=cpi_index, name="value"
    )
    cpi.index.name = "Date"
    cpi.to_frame("value").to_parquet(manager.macro_dir / "CPIAUCSL.parquet")

    tbill_index = pd.bdate_range("2019-01-01", "2021-12-31")
    tbill = pd.Series(2.0, index=tbill_index, name="value")
    tbill.index.name = "Date"
    tbill.to_frame("value").to_parquet(manager.macro_dir / "DTB3.parquet")

    _, notice = align_market_frame(
        symbols=["AAPL"],
        start_date="2019-01-02",
        end_date="2021-12-31",
        warmup_days=0,
        inflation_mode="historical_cpi",
        fixed_inflation_rate=0.0,
        cash_yield_mode="tbill",
        cache_mgr=manager,
        offline_only=True,
    )

    cpi_prov = next(p for p in notice.macro_provenance if p.fred_id == "CPIAUCSL")
    assert "2020-06-01" in cpi_prov.missing_months
    assert cpi_prov.source == "fred"
    assert "missing months" in notice.message
    assert "2020-06-01" in notice.message


def test_alignment_notice_reports_bundled_macro_fallback_provenance(tmp_path: Path):
    aapl = make_frame("2019-01-02", "2021-12-31", 100.0)
    provider = RecordingProvider(full={"AAPL": aapl})
    manager = build_manager(tmp_path, provider, MetadataStore())
    manager.get_equity("AAPL", force_refresh=True)
    assert not (tmp_path / "macro" / "CPIAUCSL.parquet").exists()

    _, notice = align_market_frame(
        symbols=["AAPL"],
        start_date="2019-01-02",
        end_date="2021-12-31",
        warmup_days=0,
        inflation_mode="historical_cpi",
        fixed_inflation_rate=0.0,
        cash_yield_mode="tbill",
        cache_mgr=manager,
        offline_only=True,
    )

    assert notice.macro_fallback_used is True
    by_fred = {p.fred_id: p for p in notice.macro_provenance}
    assert by_fred["CPIAUCSL"].fallback_used is True
    assert by_fred["CPIAUCSL"].source == "fred_bundled"
    assert by_fred["DTB3"].fallback_used is True
    assert by_fred["DTB3"].source == "fred_bundled"
    assert "CPIAUCSL" in notice.message
    assert "DTB3" in notice.message


def test_csv_import_reconstructs_adj_close_from_dividends():
    parser = CsvImportProvider()
    content = (
        "date,open,high,low,close,volume,dividends,splits\n"
        "2024-01-02,100,100,100,100,1000,0,0\n"
        "2024-01-03,100,100,100,100,1000,0,0\n"
        "2024-01-04,100,100,100,100,1000,2.0,0\n"
    )

    frame = parser.parse_csv(content)

    assert frame.index.name == "Date"
    assert isinstance(frame.index, pd.DatetimeIndex)
    assert list(frame.columns) == [
        "Open",
        "High",
        "Low",
        "Close",
        "Adj Close",
        "Volume",
        "Dividends",
        "Stock Splits",
    ]
    assert frame["Adj Close"].iloc[-1] == pytest.approx(100.0)
    assert frame["Adj Close"].iloc[1] == pytest.approx(10000.0 / 102.0)
    assert frame["Adj Close"].iloc[0] == pytest.approx(10000.0 / 102.0)

    bytes_frame = parser.parse_csv(content.encode("utf-8"))
    assert bytes_frame["Adj Close"].tolist() == frame["Adj Close"].tolist()

    with pytest.raises(ValueError, match="Date"):
        parser.parse_csv("Close\n100\n")
    with pytest.raises(ValueError, match="Close"):
        parser.parse_csv("Date\n2024-01-02\n")

    minimal = parser.parse_csv("Date,Close\n2024-01-02,50\n2024-01-03,55\n")
    assert minimal["Open"].tolist() == [50.0, 55.0]
    assert minimal["High"].tolist() == [50.0, 55.0]
    assert minimal["Low"].tolist() == [50.0, 55.0]
    assert minimal["Volume"].tolist() == [0.0, 0.0]
    assert minimal["Dividends"].tolist() == [0.0, 0.0]
    assert minimal["Stock Splits"].tolist() == [0.0, 0.0]
    assert minimal["Adj Close"].tolist() == [50.0, 55.0]
