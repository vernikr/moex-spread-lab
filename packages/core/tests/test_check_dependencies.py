"""Fail-first tests for ``scripts/check_dependencies.py`` using real deptry on tiny trees."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
from scripts import check_dependencies as cd
from scripts import check_health
from scripts.code_health_gate_common import tool

ROOT = Path(__file__).resolve().parents[3]
DEPTRY = tool("deptry")


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _pyproject(name: str, deps: tuple[str, ...] = (), *, workspace: bool = False) -> str:
    rendered = ", ".join(json.dumps(dep) for dep in deps)
    text = (
        f'[project]\nname = "{name}"\nversion = "0.1.0"\n'
        f'requires-python = ">=3.15"\ndependencies = [{rendered}]\n'
    )
    if workspace:
        text += '\n[tool.uv.workspace]\nmembers = ["packages/*"]\nexclude = ["packages/skipme"]\n'
    return text


@pytest.fixture
def tiny_workspace(tmp_path: Path) -> Path:
    _write(tmp_path / "pyproject.toml", _pyproject("probe-root", workspace=True))
    _write(tmp_path / "src/probe_root.py", "VALUE = 1\n")
    _write(tmp_path / "packages/core/pyproject.toml", _pyproject("probe-core"))
    _write(tmp_path / "packages/core/src/moex_spread_lab/__init__.py", "")
    _write(tmp_path / "packages/core/src/moex_spread_lab/core/__init__.py", "")
    _write(tmp_path / "packages/core/src/moex_spread_lab/core/helper.py", "VALUE = 1\n")
    _write(tmp_path / "packages/skipme/pyproject.toml", _pyproject("probe-skipme"))
    _write(
        tmp_path / "packages/skipme/src/skipme.py",
        "import missing_third_party_xyz\n",
    )
    return tmp_path


def test_clean_workspace_passes_and_excluded_tests_do_not_force_runtime_deps(
    tiny_workspace: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _write(
        tiny_workspace / "packages/core/tests/test_helper.py",
        "import missing_test_only_dep_xyz\n",
    )
    assert cd.main(["--root", str(tiny_workspace)]) == 0
    out = capsys.readouterr().out
    assert "2 targets clean" in out  # non-member packages/skipme is not a uv member


def test_redundant_declared_third_party_dep_fails_at_root_and_member(
    tiny_workspace: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _write(
        tiny_workspace / "pyproject.toml", _pyproject("probe-root", ("certifi",), workspace=True)
    )
    assert cd.main(["--root", str(tiny_workspace)]) == 1
    assert "DEP002" in capsys.readouterr().out
    _write(tiny_workspace / "pyproject.toml", _pyproject("probe-root", workspace=True))
    _write(tiny_workspace / "packages/core/pyproject.toml", _pyproject("probe-core", ("certifi",)))
    assert cd.main(["--root", str(tiny_workspace)]) == 1
    out = capsys.readouterr().out
    assert "packages/core:" in out and "DEP002" in out and "certifi" in out


def test_used_but_undeclared_third_party_dep_fails_then_passes_when_declared(
    tiny_workspace: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _write(
        tiny_workspace / "packages/core/src/moex_spread_lab/core/helper.py",
        "import certifi\n\nWHERE = certifi.where()\n",
    )
    assert cd.main(["--root", str(tiny_workspace)]) == 1
    out = capsys.readouterr().out
    assert "packages/core:" in out and "DEP00" in out and "certifi" in out
    _write(tiny_workspace / "packages/core/pyproject.toml", _pyproject("probe-core", ("certifi",)))
    assert cd.main(["--root", str(tiny_workspace)]) == 0
    capsys.readouterr()


def test_known_first_party_flag_prevents_split_namespace_self_import_false_positive(
    tiny_workspace: Path, tmp_path: Path
) -> None:
    _write(
        tiny_workspace / "packages/core/src/moex_spread_lab/core/helper.py",
        "from moex_spread_lab.core import sibling\n",
    )
    _write(tiny_workspace / "packages/core/src/moex_spread_lab/core/sibling.py", "X = 1\n")
    target = next(t for t in cd.discover_targets(tiny_workspace) if t.label == "packages/core")
    result = cd.run_target(target, DEPTRY, tmp_path / "kfp")
    assert result.ok, result.findings
    # Without --known-first-party, deptry treats moex_spread_lab as an external distribution.
    raw = subprocess.run(
        [*DEPTRY, ".", "--no-ansi"],
        cwd=target.cwd,
        text=True,
        capture_output=True,
        check=False,
    )
    assert raw.returncode == 1 and "moex_spread_lab" in (raw.stdout + raw.stderr)


def test_vacuous_or_missing_sources_fail_closed(tiny_workspace: Path, tmp_path: Path) -> None:
    _write(tiny_workspace / "packages/empty/pyproject.toml", _pyproject("probe-empty"))
    with pytest.raises(cd.LayoutError, match="packages/empty"):
        cd.discover_targets(tiny_workspace)
    assert cd.main(["--root", str(tmp_path / "missing")]) == 1
    assert cd.main(["--root", str(tiny_workspace)]) == 1


def test_real_workspace_members_are_clean_and_report_target_counts(tmp_path: Path) -> None:
    targets = cd.discover_targets(ROOT)
    members = [t for t in targets if t.label != "root"]
    assert {t.label for t in members} == {
        f"packages/{name}"
        for name in ("core", "data", "accounting", "strategies", "proof", "web", "remote")
    }
    results = [cd.run_target(t, DEPTRY, tmp_path) for t in members]
    assert all(r.ok for r in results), [r.findings for r in results if not r.ok]
    assert cd.main(["--root", str(ROOT)]) == 0


@pytest.mark.parametrize(
    ("touched", "imports", "expected"),
    [
        (["docs/development/ci.md"], False, False),
        (["packages/web/src/moex_spread_lab/web/server.py"], False, False),
        (["packages/web/src/moex_spread_lab/web/server.py"], True, True),
        (["pyproject.toml"], False, True),
        (["uv.lock"], False, True),
        (["packages/web/pyproject.toml"], False, True),
        (["packages/web/manifest.json"], False, True),
        (["scripts/check_dependencies.py"], True, True),
    ],
)
def test_health_gate_runs_deptry_for_dependency_inputs_and_import_edits(
    touched: list[str], imports: bool, expected: bool
) -> None:
    full = check_health.check_command("deptry", check_health.Scope(False, "HEAD"))
    assert full is not None and full[-1] == "scripts/check_dependencies.py"
    scope = check_health.Scope(
        True, "HEAD", touched, imports=imports, deps=check_health.dependency_inputs(touched)
    )
    assert (check_health.check_command("deptry", scope) is not None) is expected
    assert "deptry" in check_health.TASKS and "deptry" in check_health.CHANGED_ORDER
