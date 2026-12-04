"""MOEX instrument (asset) metadata, contract naming, and calendar pair specs."""

from __future__ import annotations

from typing import Any

from moex_spread_lab.core.universe import CONTRACT_GROUP

QUARTER_CODES = "HMUZ"
MONTH_CODES = "FGHJKMNQUVXZ"
_ASSET_META: dict[str, dict[str, Any]] = {
    "SR": {"convergence": True, "name": "SBRF"},
    "GZ": {"convergence": True, "name": "GAZR"},
    "LK": {"name": "LKOH"},
    "RN": {"name": "ROSN"},
    "SP": {"name": "SBPR"},
    "MG": {"name": "MGNT"},
    "YD": {"name": "YDEX"},
    "AL": {"name": "ALRS"},
    "TN": {"name": "TATN"},
    "SG": {"name": "SNGP"},
    "MM": {"name": "MXI (mini IMOEX)"},
    "MX": {"name": "MIX (IMOEX)"},
    "RI": {"fx": "usd", "name": "RTS"},
    "RB": {"name": "RGBI"},
    "Si": {"name": "USD/RUB"},
    "Eu": {"name": "EUR/RUB"},
    "CR": {"name": "CNY/RUB"},
    "ED": {"fx": "usd", "name": "EUR/USD"},
    "UC": {"fx": "cny", "name": "USD/CNY"},
    "GD": {"fx": "usd", "name": "GOLD"},
    "GN": {"fx": "usd", "name": "GOLDM"},
    "PT": {"fx": "usd", "name": "PLT"},
    "SV": {"fx": "usd", "name": "SILV"},
    "BR": {"fx": "usd", "monthly": True, "name": "Brent"},
    "NG": {"fx": "usd", "monthly": True, "name": "Natural gas"},
    "WT": {"fx": "usd", "monthly": True, "name": "WTI"},
}
# The tariff group comes from the core table, so catalog and cost tariffs never drift.
ASSETS: dict[str, dict[str, Any]] = {
    root: {"group": CONTRACT_GROUP[root], **meta} for root, meta in _ASSET_META.items()
}
FX_SOURCE: dict[str, str] = {"usd": "Si", "cny": "CR"}
_CROSS = "cross_contract_same_expiry"
_TRIANGLE = "synthetic_triangle_same_expiry"
CROSS_EXPIRY_PAIRS: tuple[dict[str, str], ...] = (
    {"pair_id": "MX/MM", "near": "MX", "far": "MM", "family": _CROSS, "name": "MIX vs MXI"},
    {"pair_id": "GD/GN", "near": "GD", "far": "GN", "family": _CROSS, "name": "GOLD vs GOLDM"},
)
SYNTHETIC_TRIANGLE_PAIRS: tuple[dict[str, Any], ...] = (
    {
        "pair_id": "Si+Eu/ED",
        "legs": ("Si", "Eu", "ED"),
        "family": _TRIANGLE,
        "name": "USD/RUB + EUR/RUB vs EUR/USD",
    },
    {
        "pair_id": "Si+CR/UC",
        "legs": ("Si", "CR", "UC"),
        "family": _TRIANGLE,
        "name": "USD/RUB + CNY/RUB vs USD/CNY",
    },
)


def contract_chain(asset: str, first_year: int = 3, last_year: int = 7) -> list[str]:
    monthly = ASSETS.get(asset, {}).get("monthly", False)
    codes, last = (MONTH_CODES, "F") if monthly else (QUARTER_CODES, "H")
    chain = [f"{asset}{code}{year}" for year in range(first_year, last_year + 1) for code in codes]
    return chain[: chain.index(f"{asset}{last}{last_year}") + 1]


__all__ = [
    "ASSETS",
    "CROSS_EXPIRY_PAIRS",
    "FX_SOURCE",
    "MONTH_CODES",
    "QUARTER_CODES",
    "SYNTHETIC_TRIANGLE_PAIRS",
    "contract_chain",
]
