from __future__ import annotations

import json


def add_mart_support(root, secids=()):
    w1 = root / "data/w1"
    w1.mkdir(parents=True, exist_ok=True)
    current = w1 / "current-intake.json"
    if not current.exists():
        current.write_text(
            json.dumps(
                {
                    "instruments": [
                        {
                            "secid": secid,
                            "lot_size": 1,
                            "tick_size": 1,
                            "tick_value": 1,
                            "source_vintage": "fixture",
                        }
                        for secid in sorted(secids)
                    ]
                }
            )
        )
    (w1 / "historical-contracts.json").write_text('{"instruments": []}')
    for name in ("spread-history-cache", "carry-history-cache", "carry-screen-history-cache"):
        (root / "data" / name).mkdir(parents=True, exist_ok=True)
    benchmark = root / "data/benchmark/lqdt-lineage.json"
    benchmark.parent.mkdir(parents=True, exist_ok=True)
    benchmark.write_text(
        json.dumps(
            {
                "schema_version": "lqdt-lineage.v1",
                "rows": [
                    {
                        "date": "2026-01-01",
                        "price": 1.0,
                        "source_kind": "observed",
                        "source_ticker": "LQDT",
                    }
                ],
            }
        )
    )
