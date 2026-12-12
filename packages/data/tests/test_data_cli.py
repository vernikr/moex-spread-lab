"""Smoke tests for the data package CLI command registration and dispatch."""

from __future__ import annotations

import argparse
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest

from moex_spread_lab.core.w0 import W0Error
from moex_spread_lab.data import cli
from moex_spread_lab.data.cli import run

RETAINED = (
    "build-mart",
    "data-inventory",
    "storage-budget",
    "data-archive",
    "data-import-candles",
    "data-verify",
    "data-compact",
    "iss-intake",
    "iss-candles",
    "benchmark-lineage",
)

RETIRED = (
    "data-refresh",
    "data-h1-stage",
    "data-h1-archive",
    "data-archive-candidates",
    "archive-catalog",
    "iss-timeframe-inventory",
    "iss-candle-pair-check",
    "data-pin-raw",
    "data-gc",
)

_NO_ARG_COMMANDS = ("build-mart", "data-inventory", "storage-budget", "data-verify", "data-compact")


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers(dest="command", required=True)
    cli.register(subparsers)
    return parser


def test_retained_commands_register():
    parser = _build_parser()
    for command in _NO_ARG_COMMANDS:
        namespace = parser.parse_args([command])
        assert namespace.command == command


def test_retired_commands_are_not_registered():
    parser = _build_parser()
    for command in RETIRED:
        with pytest.raises(SystemExit):
            parser.parse_args([command])


def test_dispatch_table_matches_retained_commands():
    assert set(cli._DISPATCH) == set(RETAINED)


def test_run_dispatches_handler_and_falls_through():
    captured: dict[str, str] = {}

    def handler(args: Any) -> int:
        captured["command"] = args.command
        return 0

    with patch.dict(cli._DISPATCH, {"smoke-probe": handler}):
        assert run(SimpleNamespace(command="smoke-probe")) == 0
        assert captured["command"] == "smoke-probe"
    assert run(SimpleNamespace(command="no-such-command")) == 2


def test_candle_page_cache_under_generation_requires_a_dedicated_cache_directory(tmp_path):
    with pytest.raises(W0Error, match="dedicated"):
        cli._protect_candle_cache(tmp_path / "data/w1", tmp_path)
    with pytest.raises(W0Error, match="page cache"):
        cli._protect_candle_cache(tmp_path / "data/w1/candles", tmp_path)
    cli._protect_candle_cache(tmp_path / "data/w1/candles-cache", tmp_path)


def test_standalone_intake_outputs_cannot_bypass_generation_publication(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli, "fetch_iss_catalog", lambda **_kwargs: pytest.fail("network called"))
    parser = _build_parser()

    catalog = parser.parse_args(["iss-intake", "--output", "data/w1/current-intake.json"])
    with pytest.raises(W0Error, match="outside data/w1"):
        run(catalog)

    candles = parser.parse_args(
        [
            "iss-candles",
            "--secid",
            "TEST",
            "--interval",
            "60",
            "--from-date",
            "2026-01-01",
            "--till-date",
            "2026-01-02",
            "--output-dir",
            "data/w1/candles",
        ]
    )
    with pytest.raises(W0Error, match="outside data/w1"):
        run(candles)

    candles.output_dir = tmp_path / "scratch/candles"
    candles.cache_dir = tmp_path / "data/w1/candles"
    with pytest.raises(W0Error, match="page cache"):
        run(candles)

    candles.cache_dir = tmp_path / "data/w1"
    with pytest.raises(W0Error, match="dedicated"):
        run(candles)

    benchmark = parser.parse_args(
        [
            "benchmark-lineage",
            "--till-date",
            "2026-01-02",
            "--output",
            "scratch/lineage.json",
            "--cache-dir",
            "data/w1/benchmark-cache",
        ]
    )
    monkeypatch.setattr(
        cli, "collect_benchmark_sources", lambda *_args, **_kwargs: pytest.fail("network called")
    )
    with pytest.raises(W0Error, match="outside data/w1"):
        run(benchmark)


def test_reports_and_lake_writers_cannot_target_active_generation(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    parser = _build_parser()
    cases = (
        ("data-inventory", ["--output", "data/w1/report.json"]),
        ("storage-budget", ["--output", "data/w1/report.json"]),
        ("data-verify", ["--lake-root", "data/w1"]),
        ("data-compact", ["--lake-root", "data/w1"]),
        (
            "data-import-candles",
            ["--legacy", "data/w1/candles/X_1d.json", "--lake-root", "data/w1"],
        ),
    )
    for command, options in cases:
        args = parser.parse_args([command, "--root", str(tmp_path), *options])
        with pytest.raises(W0Error, match="outside data/w1"):
            run(args)
