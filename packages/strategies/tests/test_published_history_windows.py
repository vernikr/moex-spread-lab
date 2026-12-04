"""#459: offline funding readers use the window published with the active generation."""

from __future__ import annotations

from types import SimpleNamespace

from moex_spread_lab.core.w0 import canonical_bytes
from moex_spread_lab.data import universe
from moex_spread_lab.data.lake.history_windows import HISTORY_REQUIREMENTS, REQUIREMENTS_SCHEMA
from moex_spread_lab.strategies.funding_carry.proof_funding import ProofFunding
from moex_spread_lab.strategies.pair_data import history_source

PAIR_ID = "CNYRUBF/CRZ6"
FIRST = universe.HISTORY_WINDOWS[PAIR_ID][0]
HORIZON = "2026-12-04"


def _publish(root, till):
    folder = universe.pair_history_folder(PAIR_ID)
    queries = [
        {
            "folder": folder,
            "secid": secid,
            "from": FIRST,
            "till": till,
            "funding": secid == "CNYRUBF",
        }
        for secid in ("CNYRUBF", "CRZ6")
    ]
    path = root / HISTORY_REQUIREMENTS
    path.parent.mkdir(parents=True, exist_ok=True)
    document = {"schema_version": REQUIREMENTS_SCHEMA, "queries": queries}
    path.write_bytes(canonical_bytes({**document, "windows": {PAIR_ID: [FIRST, till]}}))


def test_history_source_and_proof_funding_follow_the_published_window(tmp_path):
    seen = []

    def capture(secid, start, end, **_kwargs):
        seen.append((secid, start, end))
        return {"rows": []}

    # No published windows (pre-#459 generation): the static window is used.
    history_source(tmp_path, PAIR_ID, "CNYRUBF", fetch_fn=capture)
    assert seen[-1] == ("CNYRUBF", *universe.HISTORY_WINDOWS[PAIR_ID])

    _publish(tmp_path, HORIZON)
    history_source(tmp_path, PAIR_ID, "CNYRUBF", fetch_fn=capture)
    assert seen[-1] == ("CNYRUBF", FIRST, HORIZON)

    funding = ProofFunding(SimpleNamespace(root=tmp_path))
    assert funding.window(PAIR_ID) == (FIRST, HORIZON)
    _publish(tmp_path, "2026-12-11")  # a request keeps its snapshot
    assert funding.window(PAIR_ID) == (FIRST, HORIZON)
    assert ProofFunding(SimpleNamespace(root=tmp_path)).window(PAIR_ID) == (FIRST, "2026-12-11")
