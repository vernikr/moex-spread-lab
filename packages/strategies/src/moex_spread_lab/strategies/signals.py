"""Signal-date entry boundaries in the raw spread's own price units."""

from __future__ import annotations

from typing import Any

from moex_spread_lab.core.w0 import W0Error

from .fills import PRICE_FILLS
from .registry import discover_strategies

REFERENCE_WARNING = (
    "Справочный режим: сигнал и цена закрытия одного бара. После расчёта сигнала "
    "эта цена уже известна; результат не является проверкой исполнимой доходности."
)
ENTRY_BAND_NOTE_RU = (
    "Пороги входа по закрытию сигнального бара: покупка спреда при цене не выше "
    "нижней линии, продажа — не ниже верхней. Только при отсутствии позиции и "
    "пройденных ограничениях; выходы используют собственные правила стратегии. "
    "Это не цены фактического исполнения."
)
NON_PRICE_SIGNAL_NOTE_RU = (
    "У стратегии фондирования нет двух ценовых порогов: вход определяется историей ставок, "
    "а не пересечением цены спреда."
)

_SETTLEMENT_FILLS = ("same_day_settlement",)


def pair_fill(
    request: dict[str, Any], strategy: str, *, default_price_fill: str = "reference_same_bar"
) -> str:
    registry = discover_strategies()
    plugin = registry.get(strategy) if strategy in registry else None
    allowed: tuple[str, ...] | dict[str, Any] = (
        plugin.supported_fills
        if plugin is not None
        else (_SETTLEMENT_FILLS if strategy == "funding_only" else PRICE_FILLS)
    )
    default = _SETTLEMENT_FILLS[0] if allowed == _SETTLEMENT_FILLS else default_price_fill
    fill = request.get("fill", default)
    if not isinstance(fill, str) or fill not in allowed:
        raise W0Error("Выбранный режим исполнения не поддерживается этой стратегией.")
    return fill


def attach_entry_levels(proof: dict[str, Any]) -> None:
    """Attach two causal entry bands without changing any signal, trade or indicator."""
    selection = proof["selection"]
    fill = selection.get("fill", "reference_same_bar")
    reference = fill == "reference_same_bar"
    proof["execution_reference"] = selection["execution_reference"] = reference

    plugin = discover_strategies().get(selection["strategy"])
    if plugin.supported_fills == _SETTLEMENT_FILLS:
        proof["signal_levels"] = {
            "kind": "not_price_based",
            "note": NON_PRICE_SIGNAL_NOTE_RU,
        }
        return

    proof["signal_levels"] = {
        "kind": "entry_bands",
        "basis": "signal_bar_close",
        "note": ENTRY_BAND_NOTE_RU,
        "fill_delay_bars": 0 if reference else 1,
    }
    far_point = (
        1.0
        if proof.get("universe") == "calendar_native"
        else float(proof["instrument"]["far_point_value_rub"])
    )
    params: dict[str, Any] = dict(selection["parameters"])
    if proof.get("universe") == "calendar_native":
        params.setdefault("_asset", selection.get("asset"))
        params.setdefault("_near_expiry", proof.get("window", {}).get("near_expiry"))
    bands = plugin.compute_entry_bands(
        proof["series"],
        params,
        fill,
        far_point_value_rub=far_point,
    )
    for row, band in zip(proof["series"], bands, strict=True):
        row["buy_level"] = band.buy_level
        row["sell_level"] = band.sell_level
        row["buy_level_rel"] = band.buy_level_rel
        row["sell_level_rel"] = band.sell_level_rel


__all__ = [
    "PRICE_FILLS",
    "REFERENCE_WARNING",
    "attach_entry_levels",
    "pair_fill",
]
