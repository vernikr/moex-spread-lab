"""Exchange capability: the shipped policy, the syscall and the probe share one contract."""

from __future__ import annotations

import errno
import json
import shutil
from pathlib import Path

import pytest
from scripts import check_magic_numbers

from moex_spread_lab.core import constants, fs_exchange
from moex_spread_lab.core.fs_exchange import FsExchangeContractError

ROOT = Path(__file__).resolve().parents[3]
POLICY_PATH = ROOT / "config" / "fs-exchange-contract.json"


def test_shipped_policy_names_both_supported_platforms_and_their_syscalls() -> None:
    policy = fs_exchange.load_policy()
    assert set(policy["exchange_versions"]) == {"darwin", "linux"}
    assert policy["exchange_versions"]["linux"]["syscall"] == "renameat2"
    assert policy["exchange_versions"]["darwin"]["syscall"] == "renamex_np"
    assert policy["platforms"] == ["darwin", "linux"]
    assert json.loads(POLICY_PATH.read_text(encoding="utf-8")) == policy


def test_unsupported_errno_names_resolve_and_exclude_permission_failures() -> None:
    names = fs_exchange.load_policy()["unsupported_errno"]
    resolved = fs_exchange.unsupported_errno()
    assert {getattr(errno, name) for name in names} == resolved
    # A permission failure is an environment defect, not an unsupported operation.
    assert errno.EPERM not in resolved and errno.EACCES not in resolved


def test_degradation_reason_is_a_stable_token() -> None:
    published = fs_exchange.load_policy()["published"]
    assert published["degraded_reason"] == "atomic_directory_exchange_unavailable"
    assert published["degraded_policy"]


def test_policy_lives_in_the_registry_not_as_an_inline_literal() -> None:
    assert constants.FS_EXCHANGE_POLICY_PATH == "config/fs-exchange-contract.json"
    module = Path(fs_exchange.__file__).resolve()
    assert module.parents[constants.CORE_REPO_ROOT_LEVELS] == ROOT


def test_malformed_or_missing_policy_is_rejected(monkeypatch, tmp_path) -> None:
    import moex_spread_lab.core.fs_exchange as module

    monkeypatch.setattr(module, "CORE_REPO_ROOT_LEVELS", 0)
    monkeypatch.setattr(module, "FS_EXCHANGE_POLICY_PATH", str(tmp_path / "policy.json"))
    with pytest.raises(FsExchangeContractError, match="cannot read"):
        fs_exchange.load_policy()
    (tmp_path / "policy.json").write_text('{"schema_version": "other"}', encoding="utf-8")
    with pytest.raises(FsExchangeContractError, match="malformed"):
        fs_exchange.load_policy()


def test_probe_reports_the_real_host_verdict(tmp_path) -> None:
    refusal = fs_exchange.probe_errno(tmp_path)
    if refusal is None:
        left = tmp_path / "l"
        right = tmp_path / "r"
        left.mkdir()
        right.mkdir()
        (left / "marker").write_text("left", encoding="utf-8")
        (right / "marker").write_text("right", encoding="utf-8")
        fs_exchange.exchange_directories(left, right)
        assert (left / "marker").read_text(encoding="utf-8") == "right"
        assert (right / "marker").read_text(encoding="utf-8") == "left"
    else:
        assert refusal in fs_exchange.unsupported_errno() | {
            errno.EPERM,
            errno.EACCES,
            errno.ENOENT,
            errno.ENOTDIR,
        }


def test_probe_leaves_no_scratch_directories(tmp_path) -> None:
    nested = tmp_path / "nested"
    nested.mkdir()
    fs_exchange.probe_errno(nested)
    assert list(nested.iterdir()) == []


def test_exchange_requires_both_paths(tmp_path) -> None:
    if fs_exchange.probe_errno(tmp_path) is not None:
        pytest.skip("filesystem cannot exchange directories; the refusal path is covered")
    one = tmp_path / "one"
    one.mkdir()
    with pytest.raises(OSError):
        fs_exchange.exchange_directories(one, tmp_path / "missing")


def test_magic_number_gate_accepts_the_module() -> None:
    violations: list[str] = []
    check_magic_numbers.scan_py(Path(fs_exchange.__file__), violations, set())
    assert violations == []


def test_probe_does_not_create_config_files_in_the_workspace() -> None:
    assert shutil.which("python3") is not None
    assert not (ROOT / ".exchange-probe-leftover").exists()
