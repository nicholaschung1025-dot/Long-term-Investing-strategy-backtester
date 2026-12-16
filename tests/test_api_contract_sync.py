"""Verify FastAPI OpenAPI schemas stay synchronized with frontend/src/api/types.ts."""

from __future__ import annotations

import re
from pathlib import Path

from backend.api.app import create_app

ROOT = Path(__file__).resolve().parents[1]
TS_TYPES_PATH = ROOT / "frontend" / "src" / "api" / "types.ts"

CHECKED_SCHEMAS = (
    "MetricsSummary",
    "SimulationResult",
    "LedgerEntry",
    "RollingWindowStats",
    "CrisisStats",
    "CalendarYearRow",
    "MonteCarloResult",
    "SweepResult",
    "SweepBestPoint",
    "AlignmentNotice",
    "ActiveNodeInterval",
    "ChartEventMarker",
    "RunSummaryRecord",
    "RunDetailRecord",
    "CacheMeta",
    "StrategyRecord",
    "ComparisonSetRecord",
    "BacktestRunResponse",
    "SingleStrategyResult",
    "RiskVaRReport",
    "VarMethodEstimate",
    "FxExposureReport",
    "CurrencyExposureEntry",
)


def _extract_ts_interface_fields(source: str) -> dict[str, set[str]]:
    interfaces: dict[str, set[str]] = {}
    current_name: str | None = None
    depth = 0
    header_re = re.compile(r"^export\s+interface\s+([A-Za-z0-9_]+)\s*\{")
    field_re = re.compile(r"^\s*([A-Za-z0-9_]+)\??\s*:")

    for line in source.splitlines():
        if current_name is None:
            m = header_re.match(line)
            if m:
                current_name = m.group(1)
                interfaces[current_name] = set()
                depth = line.count("{") - line.count("}")
                if depth <= 0:
                    current_name = None
                    depth = 0
            continue

        if depth == 1:
            fm = field_re.match(line)
            if fm:
                interfaces[current_name].add(fm.group(1))
        depth += line.count("{") - line.count("}")
        if depth <= 0:
            current_name = None
            depth = 0

    return interfaces


def test_openapi_schemas_match_typescript_interfaces() -> None:
    app = create_app()
    components = app.openapi()["components"]["schemas"]
    ts_interfaces = _extract_ts_interface_fields(TS_TYPES_PATH.read_text(encoding="utf-8"))

    for schema_name in CHECKED_SCHEMAS:
        assert schema_name in components, f"Missing OpenAPI schema: {schema_name}"
        assert schema_name in ts_interfaces, f"Missing TS interface: {schema_name}"
        backend_props = set(components[schema_name].get("properties", {}).keys())
        frontend_props = ts_interfaces[schema_name]
        missing = backend_props - frontend_props
        extra = frontend_props - backend_props
        assert not missing, f"{schema_name} missing in TS types.ts: {sorted(missing)}"
        assert not extra, f"{schema_name} extra stale keys in TS types.ts: {sorted(extra)}"
