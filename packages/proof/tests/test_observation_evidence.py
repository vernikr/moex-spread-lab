"""Required paired observation evidence is not a whole-window volume minimum."""

import pytest

from moex_spread_lab.proof.payload_tools import has_positive_leg_observations
from moex_spread_lab.proof.proof_kernel import admission


@pytest.mark.parametrize(
    "pairs,expected",
    [
        ([], False),
        ([(None, 1), (1, None)], False),
        ([(0, 1), (1, 0)], False),
        ([(1, 1)], True),
        ([(0, 0), (1, 2), (None, None)], True),
    ],
)
def test_observation_presence_without_threshold(pairs, expected):
    assert has_positive_leg_observations(pairs) is expected
    proof = {
        "window": {"has_volume_observations": expected},
        "selection": {"strategy": "funding_only"},
    }
    reason = admission(proof)
    assert (reason is None) is expected
    if not expected:
        assert "Нет наблюдений" in reason


def test_observation_presence_stops_after_first_evidence():
    def observations():
        yield 1, 1
        raise AssertionError("an existence check must not compute whole-window extrema")

    assert has_positive_leg_observations(observations())
