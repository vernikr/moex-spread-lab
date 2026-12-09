"""C99 `#define` thresholds must equal their Python twins (#487).

`_fastcore.c` cannot import the Python registry, so each shared threshold is
declared twice. A silent drift would break bit-for-bit parity only on the rare
inputs that sit between the two values, so the values are locked here instead.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from moex_spread_lab.accounting.costs import SHORTFALL_TOLERANCE
from moex_spread_lab.core.constants import ROLLING_Z_O1_PRODUCT, SIZING_QUANTITY_CEILING

_FASTCORE = Path(__file__).resolve().parents[2] / "core/src/moex_spread_lab/core/_fastcore.c"


def _c_define(name: str) -> float:
    match = re.search(rf"^#define {name} (\S+)$", _FASTCORE.read_text(), re.MULTILINE)
    assert match, f"{name} is not defined in _fastcore.c"
    return float(match.group(1))


@pytest.mark.parametrize(
    ("name", "python_value"),
    [
        ("SHORTFALL_TOLERANCE", SHORTFALL_TOLERANCE),
        ("SIZING_QUANTITY_CEILING", SIZING_QUANTITY_CEILING),
        ("ROLLING_Z_O1_PRODUCT", ROLLING_Z_O1_PRODUCT),
    ],
)
def test_c_threshold_matches_python(name: str, python_value: float) -> None:
    assert _c_define(name) == python_value
