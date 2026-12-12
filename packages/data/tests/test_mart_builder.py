from __future__ import annotations

import json

import pytest

from moex_spread_lab.data.lake.bar_types import DataLakeError
from moex_spread_lab.data.lake.inputs_manifest import build_inputs_manifest
from moex_spread_lab.data.lake.io import atomic_write_json
from moex_spread_lab.data.lake.mart_builder import build_mart
from moex_spread_lab.data.lake.mart_manifest import MART_MANIFEST, verify_mart


def _fixture(root):
    w1 = root / "data/w1"
    candles = w1 / "candles"
    candles.mkdir(parents=True)
    instruments = []
    for secid in ("NEAR", "FAR"):
        instruments.append(
            {
                "secid": secid,
                "lot_size": 1,
                "tick_size": 0.1,
                "tick_value": 1,
                "source_vintage": "fixture",
            }
        )
        atomic_write_json(
            candles / f"{secid}_1d.json",
            {
                "schema_version": "iss-candles.v1",
                "secid": secid,
                "timeframe": "1d",
                "interval": 24,
                "rows": [
                    {
                        "begin": "2026-01-01 00:00:00",
                        "end": "2026-01-01 23:59:59",
                        "close": 10,
                        "volume": 5,
                    },
                    {
                        "begin": "2026-01-02 00:00:00",
                        "end": "2026-01-02 23:59:59",
                        "close": 11,
                        "volume": 6,
                    },
                ],
            },
        )
    atomic_write_json(w1 / "current-intake.json", {"instruments": instruments})
    atomic_write_json(w1 / "historical-contracts.json", {"instruments": []})
    pair = {"pair_id": "NEAR/FAR", "near": "NEAR", "far": "FAR"}
    manifest = build_inputs_manifest(root, registry=[pair], timeframes=["1d"], as_of="2026-01-02")
    atomic_write_json(w1 / "inputs-manifest.json", manifest)
    for name in ("spread-history-cache", "carry-history-cache", "carry-screen-history-cache"):
        (root / "data" / name).mkdir()
    benchmark = root / "data/benchmark/lqdt-lineage.json"
    benchmark.parent.mkdir()
    atomic_write_json(
        benchmark,
        {
            "schema_version": "lqdt-lineage.v1",
            "rows": [
                {
                    "date": "2026-01-01",
                    "price": 1.1,
                    "source_kind": "observed",
                    "source_ticker": "LQDT",
                }
            ],
        },
    )


def test_mart_build_is_reproducible_and_detects_corruption(tmp_path):
    _fixture(tmp_path)
    one = build_mart(tmp_path, tmp_path / "one")
    two = build_mart(tmp_path, tmp_path / "two")
    assert one == two
    assert verify_mart(tmp_path / "one") == one
    (tmp_path / "one/candles.parquet").write_bytes(b"corrupt")
    with pytest.raises(DataLakeError, match="table hash"):
        verify_mart(tmp_path / "one")


def test_mart_builder_rejects_changed_source(tmp_path):
    _fixture(tmp_path)
    candle = tmp_path / "data/w1/candles/NEAR_1d.json"
    data = json.loads(candle.read_text())
    data["rows"][0]["close"] = 15
    candle.write_text(json.dumps(data))
    with pytest.raises(DataLakeError, match="digest differs"):
        build_mart(tmp_path, tmp_path / "mart")
    assert not (tmp_path / "mart").exists()


def test_mart_builder_rejects_missing_history_directory(tmp_path):
    _fixture(tmp_path)
    (tmp_path / "data/carry-history-cache").rmdir()
    with pytest.raises(DataLakeError, match="missing history"):
        build_mart(tmp_path, tmp_path / "mart")
    assert not (tmp_path / "mart").exists()


def test_mart_builder_rejects_corrupt_history_page(tmp_path):
    _fixture(tmp_path)
    (tmp_path / "data/spread-history-cache/bad.json").write_text("broken")
    with pytest.raises(DataLakeError, match="history cache"):
        build_mart(tmp_path, tmp_path / "mart")
    assert not (tmp_path / "mart").exists()


def test_publication_plan_is_bound_before_the_candidate_is_verified(tmp_path, monkeypatch):
    from moex_spread_lab.data.lake import mart_builder

    _fixture(tmp_path)
    verified: list[bytes] = []
    real = mart_builder.verify_mart

    def capture(destination):
        verified.append((destination / MART_MANIFEST).read_bytes())
        return real(destination)

    monkeypatch.setattr(mart_builder, "verify_mart", capture)
    plan = "ab" * 32
    bound = build_mart(tmp_path, tmp_path / "bound", publication_plan_sha256=plan)
    assert bound["publication_plan_sha256"] == plan
    assert verified == [(tmp_path / "bound" / MART_MANIFEST).read_bytes()]
    assert verify_mart(tmp_path / "bound") == bound
    plain = build_mart(tmp_path, tmp_path / "plain")
    assert "publication_plan_sha256" not in plain
    assert {
        k: v for k, v in bound.items() if k not in {"publication_plan_sha256", "mart_sha256"}
    } == {k: v for k, v in plain.items() if k != "mart_sha256"}


def test_candle_paths_keep_one_copy_per_series_in_reader_precedence(tmp_path):
    """#462: a series mirrored across folders enters the mart once, as readers resolve it."""
    from moex_spread_lab.data.lake.bar_types import resolve_h1_source
    from moex_spread_lab.data.lake.inputs_manifest import resolve_candle_source
    from moex_spread_lab.data.lake.mart_builder import _candle_paths

    w1 = tmp_path / "data/w1"
    layout = {
        "candles": ("A_1d.json", "A_1h.json", "B_1d.json", "C_1h.json"),
        "candles-screen": ("A_1d.json", "A_1h.json"),
        "candles/1h": ("A_1h.json", "C_1h.json", "D_1h.json"),
    }
    for folder, names in layout.items():
        (w1 / folder).mkdir(parents=True, exist_ok=True)
        for name in names:
            (w1 / folder / name).write_text("{}")
    paths = _candle_paths(tmp_path)
    assert sorted(p.relative_to(w1).as_posix() for p in paths) == [
        "candles-screen/A_1d.json",
        "candles-screen/A_1h.json",
        "candles/1h/D_1h.json",
        "candles/B_1d.json",
        "candles/C_1h.json",
    ]
    assert len({p.name for p in paths}) == len(paths)
    for secid in "AC":
        assert resolve_h1_source(tmp_path, secid)[0] in paths
    for secid in "AB":
        assert resolve_candle_source(tmp_path, secid, "1d") in paths


@pytest.mark.parametrize(
    "available",
    [
        (),
        ("candles-screen",),
        ("candles",),
        ("candles/1h",),
        ("candles-screen", "candles"),
        ("candles-screen", "candles/1h"),
        ("candles", "candles/1h"),
        ("candles-screen", "candles", "candles/1h"),
    ],
)
def test_h1_source_resolution_parity_for_every_available_layout(tmp_path, available):
    from moex_spread_lab.data.lake.bar_types import resolve_h1_source
    from moex_spread_lab.data.lake.inputs_manifest import resolve_candle_source
    from moex_spread_lab.data.lake.mart_builder import _candle_paths
    from moex_spread_lab.data.lake.mart_reader import MartReader

    _fixture(tmp_path)
    secid = "H1TEST"
    for folder in available:
        atomic_write_json(
            tmp_path / f"data/w1/{folder}/{secid}_1h.json",
            {
                "schema_version": "iss-candles.v1",
                "secid": secid,
                "interval": 60,
                "timeframe": "1h",
                "rows": [
                    {
                        "begin": "2026-01-01 10:00:00",
                        "end": "2026-01-01 10:59:59",
                        "open": 10,
                        "close": 11,
                        "volume": 2,
                    }
                ],
            },
        )
    expected_folder = next(
        (folder for folder in ("candles-screen", "candles", "candles/1h") if folder in available),
        None,
    )
    expected_path = (
        tmp_path.resolve() / f"data/w1/{expected_folder}/{secid}_1h.json"
        if expected_folder is not None
        else None
    )

    legacy_path, legacy_provenance = resolve_h1_source(tmp_path, secid)
    assert legacy_path == expected_path
    assert resolve_candle_source(tmp_path, secid, "1h") == expected_path
    selected = [path for path in _candle_paths(tmp_path) if path.name == f"{secid}_1h.json"]
    assert selected == ([expected_path] if expected_path is not None else [])

    mart_path = tmp_path / "mart"
    build_mart(tmp_path, mart_path)
    reader_path, mart_provenance = MartReader(tmp_path, mart_path).resolve_h1(secid)
    assert reader_path == expected_path
    assert mart_provenance == legacy_provenance
