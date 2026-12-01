"""Tests for process-startup calculation code digest (`math_code_digest`)."""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from moex_spread_lab.core import code_digest, math_code_digest

REPO_ROOT = Path(__file__).resolve().parents[3]


def _seed_synthetic_repo(root: Path) -> None:
    (root / "packages/core/src/moex_spread_lab/core").mkdir(parents=True)
    (root / "packages/core/src/moex_spread_lab/core/margin.py").write_text(
        "MARGIN_RATE = 0.10\n", encoding="utf-8"
    )
    (root / "packages/core/src/moex_spread_lab/core/constants.py").write_text(
        "SEED = 41\n", encoding="utf-8"
    )
    (root / "packages/core/src/moex_spread_lab/core/_fastcore.c").write_text(
        "int fastcore_version(void) { return 1; }\n", encoding="utf-8"
    )
    (root / "packages/data/src/moex_spread_lab/data/lake").mkdir(parents=True)
    (root / "packages/data/src/moex_spread_lab/data/lake/mart_reader.py").write_text(
        "SCHEMA = 'v1'\n", encoding="utf-8"
    )
    (root / "packages/accounting/src/moex_spread_lab/accounting").mkdir(parents=True)
    (root / "packages/accounting/src/moex_spread_lab/accounting/costs.py").write_text(
        "FEE = 1.0\n", encoding="utf-8"
    )
    (root / "packages/strategies/src/moex_spread_lab/strategies").mkdir(parents=True)
    (root / "packages/strategies/src/moex_spread_lab/strategies/signals.py").write_text(
        "Z = 2.0\n", encoding="utf-8"
    )
    (root / "packages/proof/src/moex_spread_lab/proof").mkdir(parents=True)
    (root / "packages/proof/src/moex_spread_lab/proof/service.py").write_text(
        "SCHEMA = 'v1'\n", encoding="utf-8"
    )


def test_real_repo_digest_is_fast_and_memoized_once_per_process(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    code_digest.clear_math_code_digest_cache()
    t0 = time.perf_counter()
    first = math_code_digest(REPO_ROOT)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    assert len(first) == 64
    assert elapsed_ms < 100.0

    calls: list[Path] = []
    orig = code_digest._compute_digest

    def fail_if_recomputed(path: Path) -> str:
        calls.append(path)
        return orig(path)

    monkeypatch.setattr(code_digest, "_compute_digest", fail_if_recomputed)
    assert math_code_digest(REPO_ROOT) == first
    assert calls == []


def test_data_only_workspace_falls_back_to_installed_calculation_sources(tmp_path: Path) -> None:
    (tmp_path / "data/w1").mkdir(parents=True)
    assert math_code_digest(tmp_path) == math_code_digest(REPO_ROOT)


def test_positive_invalidation_on_calculation_python_and_fastcore_c(tmp_path: Path) -> None:
    _seed_synthetic_repo(tmp_path)
    baseline = math_code_digest(tmp_path, fresh=True)

    targets = (
        tmp_path / "packages/core/src/moex_spread_lab/core/margin.py",
        tmp_path / "packages/core/src/moex_spread_lab/core/constants.py",
        tmp_path / "packages/core/src/moex_spread_lab/core/_fastcore.c",
        tmp_path / "packages/data/src/moex_spread_lab/data/lake/mart_reader.py",
        tmp_path / "packages/accounting/src/moex_spread_lab/accounting/costs.py",
        tmp_path / "packages/strategies/src/moex_spread_lab/strategies/signals.py",
        tmp_path / "packages/proof/src/moex_spread_lab/proof/service.py",
    )
    for target in targets:
        original = target.read_text(encoding="utf-8")
        try:
            target.write_text(original + "\n# calculation change\n", encoding="utf-8")
            updated = math_code_digest(tmp_path, fresh=True)
            assert updated != baseline, f"expected digest change for {target}"
        finally:
            target.write_text(original, encoding="utf-8")
        assert math_code_digest(tmp_path, fresh=True) == baseline


def test_negative_scope_excludes_web_remote_runtime_data_tests_egg_info_and_binaries(
    tmp_path: Path,
) -> None:
    _seed_synthetic_repo(tmp_path)
    baseline = math_code_digest(tmp_path, fresh=True)

    excluded_files = {
        "packages/web/src/moex_spread_lab/web/server.py": "PORT = 8765\n",
        "packages/web/src/moex_spread_lab/web/static/js/app.js": "console.log('ui');\n",
        "packages/remote/src/moex_spread_lab/remote/cli.py": "TIMEOUT = 30\n",
        "packages/strategies/tests/test_dummy.py": "assert True\n",
        "packages/core/src/msl_core.egg-info/PKG-INFO": "Metadata-Version: 2.1\n",
        "packages/core/src/msl_core.egg-info/SOURCES.txt": "foo.py\n",
        "packages/core/src/moex_spread_lab/core/_fastcore.cpython-312.so": "binary",
        "packages/core/src/moex_spread_lab/core/_fastcore.so.stamp": "stamp",
        "packages/core/src/moex_spread_lab/core/__pycache__/margin.cpython-312.pyc": "pyc",
        "data/w1/current-intake.json": '{"instruments": []}\n',
        "data/analytics/windows-catalog.json": "{}\n",
    }
    for rel, content in excluded_files.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

    assert math_code_digest(tmp_path, fresh=True) == baseline
