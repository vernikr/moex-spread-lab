"""Generic universe identifiers.

The concrete MOEX catalogs live in ``moex_spread_lab.data.universe``; callers must
import them there (the migration is complete and the legacy ``core.universe`` shim
is gone). Keep this module dependency-free so it stays safe to import from Layer 0.
"""

from __future__ import annotations

from .settings import (
    DEFAULT_INITIAL_CAPITAL_RUB,
    MAX_QUANTITY,
    MIN_DAILY_VOLUME,
)

PAIR_UNIVERSE = "pair_screen"
CALENDAR_UNIVERSE = "calendar_native"

# Base instrument code -> MOEX exchange-fee (tariff) group: the single source for
# the calendar asset catalog (data), cost tariffs (accounting) and strategy
# profiles. Dated codes are roots without the expiry suffix, so a new quarterly
# series (SiH7, EuH7, MMH7, S2H7) never needs a code change; perpetuals keep
# their full code.
CONTRACT_GROUP: dict[str, str] = {
    "SR": "stock",
    "GZ": "stock",
    "LK": "stock",
    "RN": "stock",
    "SP": "stock",
    "MG": "stock",
    "YD": "stock",
    "AL": "stock",
    "TN": "stock",
    "SG": "stock",
    "SBERF": "perpetual_stock",
    "GAZPF": "perpetual_stock",
    "IMOEXF": "index",
    # MOEX contract-code specification s205: MX (MIX) is the index contract and
    # MM (MXI) its mini; https://www.moex.com/s205
    "MM": "index",
    "MX": "index",
    "RI": "index",
    "RGBIF": "interest",
    "RB": "interest",
    "CNYRUBF": "currency",
    "USDRUBF": "currency",
    "EURRUBF": "currency",
    "Si": "currency",
    "Eu": "currency",
    "CR": "currency",
    "ED": "currency",
    "UC": "currency",
    "GLDRUBF": "commodity",
    "SLVRUBF": "commodity",
    "GL": "commodity",
    # s205: GD (GOLD) and GN (GOLDM) are commodity contracts;
    # GOLDM specification: https://www.moex.com/n97643
    "GD": "commodity",
    "GN": "commodity",
    "PT": "commodity",
    "SV": "commodity",
    "S2": "commodity",
    "BR": "commodity",
    "NG": "commodity",
    "WT": "commodity",
    "BTCUSDF": "digital",
    "BT": "digital",
}

__all__ = [
    "CALENDAR_UNIVERSE",
    "CONTRACT_GROUP",
    "DEFAULT_INITIAL_CAPITAL_RUB",
    "MAX_QUANTITY",
    "MIN_DAILY_VOLUME",
    "PAIR_UNIVERSE",
]
