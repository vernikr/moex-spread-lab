"""Generic universe identifiers; concrete MOEX catalogs live in ``moex_spread_lab.data.universe``.

Keep this module dependency-free so it stays safe to import from Layer 0.
"""

from __future__ import annotations

from .settings import DEFAULT_INITIAL_CAPITAL_RUB, MAX_QUANTITY, MIN_DAILY_VOLUME

PAIR_UNIVERSE = "pair_screen"
CALENDAR_UNIVERSE = "calendar_native"

# Base instrument code -> MOEX exchange-fee (tariff) group: the single source for
# the calendar asset catalog (data), cost tariffs (accounting) and strategy
# profiles. Dated codes are roots without the expiry suffix, so a new quarterly
# series (SiH7, EuH7, MMH7, S2H7) never needs a code change; perpetuals keep
# their full code.
CONTRACT_GROUP: dict[str, str] = {
    **dict.fromkeys(("SR", "GZ", "LK", "RN", "SP", "MG", "YD", "AL", "TN", "SG"), "stock"),
    **dict.fromkeys(("SBERF", "GAZPF"), "perpetual_stock"),
    **dict.fromkeys(("IMOEXF", "MM", "MX", "RI"), "index"),
    **dict.fromkeys(("RGBIF", "RB"), "interest"),
    **dict.fromkeys(("CNYRUBF", "USDRUBF", "EURRUBF", "Si", "Eu", "CR", "ED", "UC"), "currency"),
    **dict.fromkeys(
        ("GLDRUBF", "SLVRUBF", "GL", "GD", "GN", "PT", "SV", "S2", "BR", "NG", "WT"),
        "commodity",
    ),
    **dict.fromkeys(("BTCUSDF", "BT"), "digital"),
}

__all__ = [
    "CALENDAR_UNIVERSE",
    "CONTRACT_GROUP",
    "DEFAULT_INITIAL_CAPITAL_RUB",
    "MAX_QUANTITY",
    "MIN_DAILY_VOLUME",
    "PAIR_UNIVERSE",
]
