"""A verified file checksum is not proof that a paginated query is complete."""

from types import SimpleNamespace

import pytest

from moex_spread_lab.data.iss import iss_http
from moex_spread_lab.strategies import mart_sources as ms


def _read(counts, totals, *, missing_cursor=False, bad_index=False):
    query = ms._HistoryQuery(
        "TEST",
        "2026-01-01",
        "2026-02-01",
        iss_http.HISTORY_FIELDS,
        True,
        iss_http.IssHistoryError,
    )
    pages, rows = {}, {}
    for page, count in enumerate(counts):
        start = page * iss_http.HISTORY_PAGE_SIZE
        name = f"TEST-2026-01-01-2026-02-01-{start}.json"
        pages[name] = {
            "eligible": True,
            "url": iss_http.history_url(query.secid, query.from_date, query.till_date, start),
            "page": name,
            "cursor_total": None if missing_cursor else totals[page],
            "cursor_index": start + int(bad_index),
        }
        rows[name] = [{"TRADEDATE": "2026-01-01"}] * count
    index = SimpleNamespace(reader=SimpleNamespace(history_rows=rows.__getitem__))
    return ms._paginate_mart_history(index, pages, query)


@pytest.mark.parametrize("counts,total", [([0], 0), ([2], 2), ([100], 100), ([100, 1], 101)])
def test_complete_queries(counts, total):
    assert len(_read(counts, [total] * len(counts))[0]) == total


def test_missing_later_page_is_not_end_of_history():
    with pytest.raises(iss_http.IssHistoryError, match="missing or unverified"):
        _read([100], [101])


@pytest.mark.parametrize("counts,total", [([1], 2), ([2], 1), ([0], 1)])
def test_short_or_excess_response_fails(counts, total):
    with pytest.raises(iss_http.IssHistoryError, match="Incomplete"):
        _read(counts, [total])


def test_changing_total_fails():
    with pytest.raises(iss_http.IssHistoryError, match="total changed"):
        _read([100, 1], [101, 102])


@pytest.mark.parametrize("options", [{"missing_cursor": True}, {"bad_index": True}])
def test_unverified_legacy_or_wrong_index_fails(options):
    with pytest.raises(iss_http.IssHistoryError, match="completeness evidence"):
        _read([1], [1], **options)
