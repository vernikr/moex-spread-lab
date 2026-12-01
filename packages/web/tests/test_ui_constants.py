"""The UI constants registry keeps the browser layer honest (issue #401, slice 5).

JavaScript cannot import the Python registry, so the browser layer keeps its own
`static/js/constants.js`. These tests pin the properties that make the parallel
registry safe: every entry carries a business rationale, the values that mirror
server-side judgement stay equal to it, and the module loads without a browser.
"""

from __future__ import annotations

import importlib.util
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

_JS_DIR = Path(__file__).resolve().parents[1] / "src/moex_spread_lab/web/static/js"
_JS_REGISTRY = _JS_DIR / "constants.js"
#: The server-side registry, located through the repository root so the mirror check
#: survives any change to how the web package is nested.
_REPO_ROOT = next(p for p in Path(__file__).resolve().parents if (p / "packages").is_dir())
_PY_REGISTRY = _REPO_ROOT / "packages/core/src/moex_spread_lab/core/constants.py"


def _js_constants() -> dict[str, object]:
    """Parse `export const NAME = <number>;` entries from the UI registry."""
    text = _JS_REGISTRY.read_text(encoding="utf-8")
    return {
        name: float(value)
        for name, value in re.findall(
            r"^export const ([A-Z0-9_]+) = (-?\d+(?:\.\d+)?(?:e-?\d+)?);", text, re.MULTILINE
        )
    }


def _ui_entries() -> list[str]:
    """Whole `export const ...;` declarations, including wrapped ones."""
    text = _JS_REGISTRY.read_text(encoding="utf-8")
    pattern = r"^export const [A-Z0-9_]+ =(?:(?!;).)*;(?:[^\n]*)"
    entries = re.findall(pattern, text, re.MULTILINE | re.DOTALL)
    return entries


def test_ui_registry_entries_carry_business_rationale() -> None:
    entries = _ui_entries()
    assert entries, "the UI registry must declare constants"
    for entry in entries:
        assert "why:" in entry, f"missing business rationale: {entry[:80]}"
    # A rationale must not leak implementation references (issue #401, D4).
    for entry in entries:
        reason = entry.split("why:", 1)[1]
        assert not re.search(r"\.js\b|\.ts\b|function \w|module \w", reason), entry[:120]


def test_ui_registry_mirrors_the_server_values_it_must_match() -> None:
    ui = _js_constants()
    spec = importlib.util.spec_from_file_location("msl_core_constants_probe", _PY_REGISTRY)
    assert spec and spec.loader
    server = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(server)
    mirrors = {
        "DEFAULT_INITIAL_CAPITAL_RUB": "DEFAULT_INITIAL_CAPITAL_RUB",
        "DEFAULT_VALIDATION_PERCENT_MAX": "MAX_VALIDATION_PERCENT",
        "DEFAULT_SLIPPAGE_TICKS": "DEFAULT_SLIPPAGE_TICKS",
        "GRID_SNAP_EPSILON": "GRID_SNAP_EPSILON",
        "MONEY_DECIMALS": None,
    }
    for ui_name, server_name in mirrors.items():
        if server_name is None:
            continue
        assert ui[ui_name] == pytest.approx(float(getattr(server, server_name))), (
            f"{ui_name} drifted from the server registry ({server_name})"
        )


@pytest.mark.skipif(not shutil.which("node"), reason="Node is optional")
def test_ui_constants_module_loads_without_a_browser() -> None:
    script = (
        "const m = await import(" + json.dumps(_JS_REGISTRY.as_uri()) + ");"
        "console.log(JSON.stringify({keys: Object.keys(m).length,"
        " window: m.NORM_WINDOW_SHORT + m.NORM_WINDOW_LONG}));"
    )
    proc = subprocess.run(
        ["node", "--no-warnings", "--input-type=module"],
        input=script,
        capture_output=True,
        text=True,
        check=True,
    )
    payload = json.loads(proc.stdout)
    assert payload["keys"] > 50
    assert payload["window"] == 80


def test_retired_prescreen_constants_are_not_published() -> None:
    ui = _js_constants()
    assert not {
        "STRESS_MARGIN_MULTIPLE",
        "WORKING_BUFFER_RUB",
        "FALLBACK_MIN_DAILY_VOLUME",
    }.intersection(ui)
