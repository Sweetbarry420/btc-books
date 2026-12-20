"""Units and money.

All bitcoin quantities are stored as integer millisatoshis (msat).
1 BTC = 100,000,000 sat = 100,000,000,000 msat.

Note: the spec says "satoshi = 10^-11 BTC". That is a typo: a satoshi is
10^-8 BTC and a millisatoshi is 10^-11 BTC. Integer msat gives the spec's
decimal(18,11) precision with no floating point anywhere.

Fiat amounts are Decimal, rounded to cents only at the edges.
"""
from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP, InvalidOperation

MSAT_PER_SAT = 1_000
SAT_PER_BTC = 100_000_000
MSAT_PER_BTC = SAT_PER_BTC * MSAT_PER_SAT  # 10^11

CENT = Decimal("0.01")


def btc(value: str | int | Decimal) -> int:
    """Parse a BTC amount (e.g. "0.00012345") into integer msat. Exact or error."""
    try:
        d = Decimal(str(value))
    except InvalidOperation as e:
        raise ValueError(f"not a number: {value!r}") from e
    msat = d * MSAT_PER_BTC
    if msat != msat.to_integral_value():
        raise ValueError(f"{value} BTC is finer than 1 msat")
    return int(msat)


def sats(value: int | str) -> int:
    """Whole or fractional sats to msat. sats(1) == 1000."""
    d = Decimal(str(value)) * MSAT_PER_SAT
    if d != d.to_integral_value():
        raise ValueError(f"{value} sats is finer than 1 msat")
    return int(d)


def fmt_btc(msat: int) -> str:
    """8 decimals when the amount is whole sats, 11 when it carries msat."""
    places = 8 if msat % MSAT_PER_SAT == 0 else 11
    q = Decimal(msat) / MSAT_PER_BTC
    return f"{q:.{places}f}"


def fmt_sats(msat: int) -> str:
    if msat % MSAT_PER_SAT == 0:
        return f"{msat // MSAT_PER_SAT:,} sats"
    return f"{Decimal(msat) / MSAT_PER_SAT:,} sats"


def usd(value: str | int | Decimal) -> Decimal:
    return Decimal(str(value)).quantize(CENT, rounding=ROUND_HALF_UP)


def value_usd(msat: int, usd_per_btc: Decimal | str) -> Decimal:
    """Fair market value in USD of msat at a USD/BTC rate, rounded to cents."""
    return usd(Decimal(msat) * Decimal(str(usd_per_btc)) / MSAT_PER_BTC)


def prorate(total: Decimal, part: int, whole: int) -> Decimal:
    """Share of a USD total for part/whole, rounded to cents."""
    if whole == 0:
        return usd(0)
    if part == whole:
        return usd(total)
    return usd(Decimal(total) * part / whole)


def split_cents(total: Decimal, weights: list[int]) -> list[Decimal]:
    """Split a USD total across weights so the pieces sum to the total exactly
    (largest-remainder method, in cents)."""
    total_c = int(usd(total) * 100)
    wsum = sum(weights)
    if wsum == 0:
        return [usd(0)] * len(weights)
    raw = [Decimal(total_c) * w / wsum for w in weights]
    floors = [int(r) if r >= 0 else -int(-r) for r in raw]
    # Rounds toward zero; hand out the leftover cents by largest remainder.
    left = total_c - sum(floors)
    step = 1 if left >= 0 else -1
    order = sorted(range(len(weights)), key=lambda i: abs(raw[i] - floors[i]), reverse=True)
    for i in order[: abs(left)]:
        floors[i] += step
    return [Decimal(c) / 100 for c in floors]
