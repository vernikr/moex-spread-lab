"""Coverage and strategy routes share the same settings fallback."""

from pathlib import Path
from types import SimpleNamespace

import pytest

from moex_spread_lab.web import routes_proof


@pytest.mark.parametrize("path", ["/api/proof/coverage", "/api/strategies"])
@pytest.mark.parametrize(
    "settings, expected", [({"timeframe": "1h"}, "1h"), ({}, "1d"), ({"timeframe": None}, "1d")]
)
def test_timeframe_fallback_for_get_routes(monkeypatch, path, settings, expected):
    monkeypatch.setattr(routes_proof, "read_settings", lambda root: settings)
    monkeypatch.setattr(routes_proof, "require_mart", lambda root: object())
    monkeypatch.setattr(
        routes_proof, "coverage_health_from_mart", lambda root, mart, *, timeframe: timeframe
    )
    monkeypatch.setattr(routes_proof, "strategy_registry_payload", lambda *, timeframe: timeframe)
    store = SimpleNamespace(inputs=SimpleNamespace(root=Path(".")))
    assert routes_proof.handle_get_proof(path, store) == (True, expected)


@pytest.mark.parametrize("error", [ValueError, OSError])
def test_timeframe_fallback_on_settings_error(monkeypatch, error):
    def fail(root):
        raise error("unavailable")

    monkeypatch.setattr(routes_proof, "read_settings", fail)
    assert routes_proof._settings_timeframe(Path(".")) == routes_proof.DEFAULT_TIMEFRAME
