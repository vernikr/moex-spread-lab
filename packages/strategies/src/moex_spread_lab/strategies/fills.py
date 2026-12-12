"""Supported price-fill modes for pair and calendar strategies."""

PRICE_FILLS: dict[str, tuple[int, str]] = {
    "next_open": (1, "open"),
    "next_close": (1, "close"),
    "reference_same_bar": (0, "close"),
}

__all__ = ["PRICE_FILLS"]
