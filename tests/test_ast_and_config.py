import pytest

from backend.engine.ast import StrategyNode, get_builtin_presets, validate_strategy_tree
from backend.engine.config import BacktestConfig, DcaConfig, DrawdownBoostTier


def asset(symbol: str) -> dict:
    return {"type": "asset", "symbol": symbol}


def test_specified_weights_over_one_rejected_with_sum_error():
    tree = {
        "type": "weight",
        "method": "specified",
        "weights": [0.7, 0.5],
        "children": [asset("VTI"), asset("BND")],
    }
    with pytest.raises(ValueError, match="sum"):
        validate_strategy_tree(tree)


def test_specified_weights_under_one_warns_cash_and_assigns_ids():
    tree = {
        "type": "weight",
        "method": "specified",
        "weights": [0.6, 0.3],
        "children": [asset("vti"), asset("bnd")],
    }
    result = validate_strategy_tree(tree)

    assert result.tree.id == "n0"
    assert [child.id for child in result.tree.children] == ["n0.0", "n0.1"]
    assert [child.symbol for child in result.tree.children] == ["VTI", "BND"]
    assert "CASH" in result.symbols
    assert any("CASH" in warning for warning in result.warnings)


def test_existing_ids_are_preserved_and_duplicates_rejected():
    tree = {
        "type": "weight",
        "id": "root",
        "method": "equal",
        "children": [{"type": "asset", "id": "root", "symbol": "VTI"}],
    }
    with pytest.raises(ValueError, match="root"):
        validate_strategy_tree(tree)


def test_filter_rank_rejects_count_above_candidates():
    tree = {
        "type": "filter_rank",
        "metric": "cum_return",
        "window": 252,
        "count": 3,
        "candidates": [asset("SPY"), asset("VXUS")],
    }
    with pytest.raises(ValueError):
        validate_strategy_tree(tree)


def test_filter_rank_rejects_non_asset_candidate():
    tree = {
        "type": "filter_rank",
        "metric": "cum_return",
        "window": 252,
        "count": 1,
        "candidates": [
            {"type": "weight", "method": "equal", "children": [asset("SPY")]}
        ],
    }
    with pytest.raises(ValueError):
        validate_strategy_tree(tree)


@pytest.mark.parametrize("preset", get_builtin_presets(), ids=lambda p: p.id)
def test_builtin_presets_validate(preset):
    result = validate_strategy_tree(preset.tree)
    assert result.symbols
    assert result.max_warmup_days >= 0


def test_gem_preset_warmup_covers_cum_return_window():
    gem = next(p for p in get_builtin_presets() if p.id == "dual-momentum-gem")
    assert validate_strategy_tree(gem.tree).max_warmup_days >= 252


def test_spy_200ma_inverse_preset_contains_spy_and_sh():
    preset = next(p for p in get_builtin_presets() if p.id == "spy-200ma-inverse")
    result = validate_strategy_tree(preset.tree)
    assert {"SPY", "SH"} <= set(result.symbols)


def test_backtest_config_defaults():
    config = BacktestConfig(start_date="2020-01-01", end_date="2024-12-31")

    assert config.execution_timing == "next_open"
    assert config.share_granularity == "fractional"
    assert config.friction.slippage_bps == 5.0
    assert config.dca.dca_on_start_date is True


def test_backtest_config_forbids_unknown_fields():
    with pytest.raises(ValueError):
        BacktestConfig(start_date="2020-01-01", end_date="2024-12-31", nope=1)


def test_drawdown_boost_tier_bounds():
    with pytest.raises(ValueError):
        DrawdownBoostTier(threshold=0.10, boost_pct=0.25)
    with pytest.raises(ValueError):
        DrawdownBoostTier(threshold=-1.5, boost_pct=0.25)
    with pytest.raises(ValueError):
        DrawdownBoostTier(threshold=-0.10, boost_pct=-0.25)


def test_dca_symbol_boost_requires_symbol_and_normalizes():
    tiers = [{"threshold": -0.10, "boost_pct": 0.25}]
    with pytest.raises(ValueError):
        DcaConfig(drawdown_boost_target="symbol", drawdown_boost_tiers=tiers)

    config = DcaConfig(
        drawdown_boost_target="symbol",
        drawdown_boost_symbol="spy",
        drawdown_boost_tiers=tiers,
    )
    assert config.drawdown_boost_symbol == "SPY"


def test_strategy_node_is_discriminated_union():
    node: StrategyNode = validate_strategy_tree(asset("SPY")).tree
    assert node.type == "asset"
