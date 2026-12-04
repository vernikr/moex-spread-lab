"""Reuse, staging and the manifest judge local candle files with one rule (#463)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from moex_spread_lab.data.lake.bar_types import DataLakeError
from moex_spread_lab.data.lake.candle_verification import prove_candle_file
from moex_spread_lab.data.lake.iss_refresh import _covers
from moex_spread_lab.data.lake.legacy_series import LegacyCandleSeries, read_legacy_series
from moex_spread_lab.data.lake.refresh_staging import _verified_scope
from test_candle_inventory import fixture_payload

WINDOW = ("2022-11-01", "2022-12-06")


def _staged(tmp_path: Path, payload: dict) -> tuple[str, LegacyCandleSeries, bytes]:
    path = tmp_path / "data/w1/candles/CRU3_1h.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = json.dumps(payload).encode()
    path.write_bytes(raw)
    return "data/w1/candles/CRU3_1h.json", read_legacy_series(path, raw=raw), raw


def _staging_accepts(tmp_path: Path, payload: dict) -> bool:
    rel, series, raw = _staged(tmp_path, payload)
    try:
        start, end = _verified_scope(rel, series, raw, {})
    except DataLakeError:
        return False
    return start <= WINDOW[0] <= WINDOW[1] <= end


def test_valid_file_is_accepted_by_reuse_and_staging(tmp_path: Path) -> None:
    payload = fixture_payload()
    proof = prove_candle_file(payload, secid="CRU3", timeframe="1h")
    assert proof.covers(*WINDOW) and proof.sessions is None
    assert _covers(payload, *WINDOW, secid="CRU3", timeframe="1h")
    assert _staging_accepts(tmp_path, payload)


@pytest.mark.parametrize("mutation", ["schema", "price", "query_scope", "no_inventory"])
def test_reuse_and_staging_reject_the_same_tampered_file(tmp_path: Path, mutation: str) -> None:
    payload = fixture_payload()
    if mutation == "schema":
        payload["schema_version"] = "iss-candles.v0"
    elif mutation == "price":
        payload["rows"][-1]["close"] = 2
    elif mutation == "query_scope":
        payload["candle_inventory"]["query"]["till"] = "2022-12-31"
    else:
        payload.pop("candle_inventory")
    assert not _covers(payload, *WINDOW, secid="CRU3", timeframe="1h")
    if mutation != "schema":  # the legacy reader already refuses a foreign schema
        assert not _staging_accepts(tmp_path, payload)


@pytest.mark.parametrize(("secid", "timeframe"), [("CRZ3", "1h"), ("CRU3", "1d")])
def test_reuse_rejects_a_file_for_another_identity(secid: str, timeframe: str) -> None:
    payload = fixture_payload()
    assert not _covers(payload, *WINDOW, secid=secid, timeframe=timeframe)
    with pytest.raises(DataLakeError, match="candle_retrieval_unverified"):
        prove_candle_file(payload, secid=secid, timeframe=timeframe)
