"""Layer 0 (`msl-core`): canonical hashing (`w0`), settings, timeframes,
universe IDs, strategy contracts, derived cache, and the optional C99 `_fastcore`."""

from . import code_digest, contracts, settings, timeframes, universe, w0
from ._fastcore_loader import load_fastcore
from .code_digest import math_code_digest

__all__ = [
    "code_digest",
    "contracts",
    "load_fastcore",
    "math_code_digest",
    "settings",
    "timeframes",
    "universe",
    "w0",
]
