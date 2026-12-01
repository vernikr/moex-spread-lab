"""Regression tests for the magic-number gate (issue #401, D3/D4).

Scope: the gate's own mechanics — which files it exempts, how it treats JS prose,
how it rejects an unreasoned opt-out, and whether both runtime registries pass the
rationale gate. The contents of the UI registry itself are covered next to the web
package (`packages/web/tests/test_ui_constants.py`).
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

from scripts import check_magic_numbers as gate

_JS_DIR = gate.ROOT / "packages" / "web" / "src" / "moex_spread_lab" / "web" / "static" / "js"
_JS_REGISTRY = _JS_DIR / "constants.js"
_PY_REGISTRY = gate.ROOT / "packages" / "core" / "src" / "moex_spread_lab" / "core" / "constants.py"


def test_both_runtime_registries_are_exempt_from_scanning() -> None:
    assert _JS_REGISTRY in gate.REGISTRY_FILES, "the UI registry must be recognised by the gate"
    assert _PY_REGISTRY in gate.REGISTRY_FILES
    scanned = {p.resolve() for p in gate.js_files()}
    assert _JS_REGISTRY.resolve() not in scanned


def test_numbers_in_prose_are_masked() -> None:
    source = (
        "// 20 observations of context\n"
        "const bias = (/** 1.4826 scale */ a) => a * 100;\n"
        "const hint = 'window of 60 bars';\n"
    )
    masked = gate._mask_js(source).splitlines()
    assert "20" not in masked[0]
    assert "1.4826" not in masked[1]
    assert "bias" in masked[1], "code around a comment must survive masking"
    assert "100" in masked[1], "a real literal on a commented line must still be visible"
    assert "60" not in masked[2]
    # Offsets are preserved so violations report true line numbers.
    assert len(masked) == source.count("\n")


def test_magic_ok_marker_requires_a_reason(tmp_path: Path) -> None:
    path = tmp_path / "x.js"
    violations: list[str] = []
    gate._scan_js_line(path, 7, "const t = 900;", violations, set(), "const t = 900;")
    assert len(violations) == 1
    violations.clear()
    gate._scan_js_line(path, 7, "", violations, set(), "const t = 900; // magic-ok:")
    assert any("magic-ok marker without a reason" in v for v in violations), violations
    violations.clear()
    gate._scan_js_line(
        path, 7, "", violations, set(), "const t = 900; // magic-ok: deliberate slow ease"
    )
    assert violations == []


def test_python_registry_entries_without_a_why_are_reported(tmp_path: Path) -> None:
    lines = [
        "WITH_REASON = 10  # why: ten because of the documented trading month.",
        "WITHOUT_REASON = 20",
        "WRAPPED = (",
        "    30",
        ")  # why: a wrapped statement keeps its rationale on the closing line.",
    ]
    gaps = gate._rationale_gaps(tmp_path / "constants.py", lines)
    assert len(gaps) == 1
    assert "WITHOUT_REASON" in gaps[0]


def test_ui_registry_entries_without_a_why_are_reported(tmp_path: Path) -> None:
    lines = [
        "export const WITH_REASON = 10; // why: ten, because one trading month is the gate.",
        "export const WITHOUT_REASON = 20;",
        "export const WRAPPED =",
        "  30; // why: a wrapped statement keeps its rationale on the closing line.",
    ]
    gaps = gate._js_rationale_gaps(tmp_path / "constants.js", lines)
    assert len(gaps) == 1, gaps
    assert "WITHOUT_REASON" in gaps[0]


def test_repository_passes_the_gate() -> None:
    proc = subprocess.run(
        [
            shutil.which("python3") or "python3",
            str(gate.ROOT / "scripts" / "check_magic_numbers.py"),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
