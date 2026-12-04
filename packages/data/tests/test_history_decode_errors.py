"""History intake purges pages only on typed structural errors and keeps diagnostics honest."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from moex_spread_lab.data import universe
from moex_spread_lab.data.iss import iss_http
from moex_spread_lab.data.iss.iss_http import (
    IssHistoryError,
    IssHistoryStructureError,
    fetch_history,
)
from moex_spread_lab.data.lake import history_refresh
from moex_spread_lab.data.lake.history_reuse import find_equivalent_history
from moex_spread_lab.data.lake.inputs_manifest import coverage_health, write_inputs_manifest

QUERY = {
    "folder": "spread-history-cache",
    "secid": "GLDRUBF",
    "from": "2025-01-01",
    "till": "2025-02-01",
    "funding": True,
}


def _retained_page(directory: Path) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    page = directory / f"GLDRUBF-{QUERY['from']}-{QUERY['till']}-0.json"
    page.write_text("{}", encoding="utf-8")
    return page


def _obtain_failing_with(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: Exception
) -> Path:
    directory = tmp_path / "staging"
    page = _retained_page(directory)

    def unverified(*_args: Any) -> dict[str, Any]:
        raise ValueError("no verified local copy")

    def fail(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        raise failure

    monkeypatch.setattr(history_refresh, "_seed", lambda *_args: None)
    monkeypatch.setattr(history_refresh, "_verified", unverified)
    monkeypatch.setattr(history_refresh, "_discard_invalid_pages", lambda *_args: None)
    monkeypatch.setattr(history_refresh, "find_equivalent_history", lambda *_args: None)
    monkeypatch.setattr(history_refresh, "_read", fail)
    with pytest.raises(type(failure)):
        history_refresh._obtain(tmp_path, directory, QUERY, lambda *_a: None, lambda: None, [])
    return page


@pytest.mark.parametrize(
    "message",
    [
        "history request failed: https://iss/x: invalid cursor state",
        "history request failed: https://iss/x: [Errno 104] columns reset",
    ],
)
def test_transport_failure_never_purges_retained_pages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, message: str
) -> None:
    assert _obtain_failing_with(tmp_path, monkeypatch, IssHistoryError(message)).exists()


def test_structural_failure_purges_retained_pages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    failure = IssHistoryStructureError("ISS history cursor total changed for GLDRUBF at 100")
    assert not _obtain_failing_with(tmp_path, monkeypatch, failure).exists()


def test_fetch_history_types_transport_and_incomplete_responses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(iss_http.time, "sleep", lambda _s: None)

    def offline(_url: Any, **_kwargs: Any) -> Any:
        raise OSError("invalid cursor")

    with pytest.raises(IssHistoryError) as transport:
        fetch_history("GLDRUBF", "2025-01-01", "2025-02-01", opener=offline, delay_seconds=0)
    assert not isinstance(transport.value, IssHistoryStructureError)

    class Response:
        def __init__(self, body: dict[str, Any]) -> None:
            self.raw = json.dumps(body).encode()

        def __enter__(self) -> Response:
            return self

        def __exit__(self, *_exc: object) -> None:
            return None

        def read(self) -> bytes:
            return self.raw

    columns = list(iss_http.HISTORY_FIELDS)
    short = {
        "history": {"columns": columns, "data": [["RFUD", "2025-01-02"]]},
        "history.cursor": {"columns": ["INDEX", "TOTAL", "PAGESIZE"], "data": [[0, 1, 100]]},
    }
    with pytest.raises(IssHistoryStructureError, match="invalid width"):
        fetch_history(
            "GLDRUBF",
            "2025-01-01",
            "2025-02-01",
            opener=lambda *_a, **_k: Response(short),
            delay_seconds=0,
        )


def test_equivalent_history_records_candidate_rejections(tmp_path: Path) -> None:
    folder = tmp_path / "data/spread-history-cache"
    folder.mkdir(parents=True)
    (folder / "GLDRUBF-2024-01-01-2025-12-31-0.json").write_text("[]", encoding="utf-8")
    rejections: list[dict[str, str]] = []
    assert find_equivalent_history(tmp_path, QUERY, rejections) is None
    assert rejections == [
        {
            "candidate": "spread-history-cache/GLDRUBF-2024-01-01-2025-12-31-0.json",
            "reason": "DataLakeError: invalid source page",
        }
    ]
    assert find_equivalent_history(tmp_path, QUERY) is None


def test_coverage_health_marks_an_unpublished_preview(tmp_path: Path) -> None:
    pair = universe.PAIRS[0]
    intake = tmp_path / "data/w1/current-intake.json"
    intake.parent.mkdir(parents=True)
    intake.write_text(
        json.dumps({"instruments": [{"secid": pair["far"], "expiry": "2024-01-01"}]}),
        encoding="utf-8",
    )
    preview = coverage_health(tmp_path)
    assert preview["published"] is False
    assert preview["manifest_sha256"] is None
    published = write_inputs_manifest(tmp_path)
    health = coverage_health(tmp_path)
    assert health["published"] is True
    assert health["manifest_sha256"] == published["manifest_sha256"]
