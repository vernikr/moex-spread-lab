"""The host-capability shim: covers only a refusal the filesystem really reports.

The shim exists so a sandbox whose filesystem refuses directory exchange still runs
the publication suites. Its own contract is narrow: install the fallback if and only
if the probe reports a refusal errno from the shared policy; never cover for a
permission failure; leave a capable filesystem untouched; expose the fallback through
the same module attribute publication uses.
"""

from __future__ import annotations

import errno
import importlib
import os
from pathlib import Path

import pytest

from moex_spread_lab.core import fs_exchange
from moex_spread_lab.data.lake import refresh_publication as publication

shim = importlib.import_module("fs_exchange_shim")


@pytest.fixture
def _restore_seam():
    original = publication.exchange_directories
    publication.exchange_directories = fs_exchange.exchange_directories
    try:
        yield
    finally:
        publication.exchange_directories = original


def test_capable_filesystem_is_left_untouched(_restore_seam) -> None:
    assert shim.install(".", probe=lambda _: None) is False
    assert publication.exchange_directories is fs_exchange.exchange_directories


def test_restore_seam_isolates_contract_checks_when_session_started_on_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(publication, "exchange_directories", fs_exchange.exchange_directories)
    assert shim.install(".", probe=lambda _: errno.EINVAL) is True
    active_fallback = publication.exchange_directories
    assert getattr(active_fallback, "is_test_fallback", False)

    # Simulate _restore_seam entering a test while the session fallback is already installed.
    publication.exchange_directories = fs_exchange.exchange_directories
    try:
        assert shim.install(".", probe=lambda _: None) is False
        assert publication.exchange_directories is fs_exchange.exchange_directories
        with pytest.raises(OSError) as raised:
            shim.install(".", probe=lambda _: errno.EPERM)
        assert raised.value.errno == errno.EPERM
    finally:
        publication.exchange_directories = active_fallback
    assert publication.exchange_directories is active_fallback


def test_policy_refusal_installs_the_fallback(_restore_seam) -> None:
    assert shim.install(".", probe=lambda _: errno.EINVAL) is True
    assert getattr(publication.exchange_directories, "is_test_fallback", False)
    assert shim.install(".", probe=lambda _: errno.EINVAL) is True  # idempotent


@pytest.mark.parametrize("failure", [errno.EPERM, errno.EACCES, errno.ENOENT])
def test_permission_and_usage_failures_are_not_papered_over(_restore_seam, failure) -> None:
    with pytest.raises(OSError) as raised:
        shim.install(".", probe=lambda _: failure)
    assert raised.value.errno == failure
    assert publication.exchange_directories is fs_exchange.exchange_directories


def test_fallback_swaps_contents_and_leaves_both_paths(tmp_path) -> None:
    left = tmp_path / "candidate"
    right = tmp_path / "live"
    left.mkdir()
    right.mkdir()
    (left / "new").write_text("candidate", encoding="utf-8")
    (right / "old").write_text("live", encoding="utf-8")
    shim._rename_exchange_fallback(left, right)
    assert (right / "new").read_text(encoding="utf-8") == "candidate"
    assert (left / "old").read_text(encoding="utf-8") == "live"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["candidate", "live"]


def test_fallback_restores_the_live_path_when_the_second_rename_fails(
    tmp_path, monkeypatch
) -> None:
    left = tmp_path / "candidate"
    right = tmp_path / "live"
    left.mkdir()
    right.mkdir()
    (right / "keep").write_text("live", encoding="utf-8")
    real_rename = os.rename
    calls: list[str] = []

    def failing_rename(source, target):
        calls.append(str(source))
        if len(calls) == 2:
            raise OSError("simulated")
        return real_rename(source, target)

    monkeypatch.setattr(os, "rename", failing_rename)
    with pytest.raises(OSError, match="simulated"):
        shim._rename_exchange_fallback(left, right)
    assert (right / "keep").read_text(encoding="utf-8") == "live"
    assert left.is_dir()


def test_report_header_states_the_mode() -> None:
    class Config:
        _fs_exchange_fallback: bool

    capable = Config()
    capable._fs_exchange_fallback = False
    degraded = Config()
    degraded._fs_exchange_fallback = True
    assert "real exchange" in shim.pytest_report_header(capable)
    assert "fallback" in shim.pytest_report_header(degraded)
    assert shim.pytest_report_header(Config()) is None


def test_shim_reads_the_policy_errno_set_from_core() -> None:
    assert shim.__file__ is not None
    source = Path(shim.__file__).read_text(encoding="utf-8")
    assert "unsupported_errno" in source
    table = fs_exchange.load_policy()["unsupported_errno"]
    assert isinstance(table, dict)
    for name in table:
        assert f"errno.{name}" not in source
