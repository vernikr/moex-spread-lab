from __future__ import annotations

import json

import pytest

from moex_spread_lab.data.lake.bar_types import DataLakeError
from moex_spread_lab.data.lake.mart_benchmark import benchmark_marks, benchmark_table


def test_benchmark_observed_and_proxy_marks(tmp_path):
    path = tmp_path / "lqdt-lineage.json"
    rows = [
        {
            "date": "2010-01-11",
            "price": 0.49,
            "source_kind": "synthetic_proxy",
            "source_ticker": "CBR_RUONIA",
        },
        {"date": "2026-10-27", "price": 2.11, "source_kind": "observed", "source_ticker": "LQDT"},
    ]
    path.write_text(json.dumps({"schema_version": "lqdt-lineage.v1", "rows": rows}))
    digest, table = benchmark_table(path)
    assert len(digest) == 64
    assert table.to_pylist() == rows
    assert benchmark_marks(table) == (
        [row["date"] for row in rows],
        {row["date"]: row["price"] for row in rows},
    )


@pytest.mark.parametrize("price", [0, None, -1, True, float("nan")])
def test_benchmark_invalid_prices_fail_closed(tmp_path, price):
    path = tmp_path / "lqdt-lineage.json"
    path.write_text(
        json.dumps(
            {
                "schema_version": "lqdt-lineage.v1",
                "rows": [
                    {
                        "date": "2026-01-01",
                        "price": price,
                        "source_kind": "observed",
                        "source_ticker": "LQDT",
                    }
                ],
            }
        )
    )
    with pytest.raises(DataLakeError):
        benchmark_table(path)
