"""Bitcoin amount units, parsing and display.

Every amount in the engine is an ``int`` number of millisatoshis (msat).
No floats anywhere: floats cannot represent 0.1 exactly and would drift.

    1 BTC = 100,000,000 sat        (1 sat  = 10^-8  BTC)
    1 sat = 1,000 msat             (1 msat = 10^-11 BTC)
    1 BTC = 100,000,000,000 msat

Spec fix: the source document says "satoshi = 10^-11 BTC". That is the
millisatoshi. A satoshi is 10^-8 BTC.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from enum import Enum

MSAT_PER_SAT = 1_000
SAT_PER_BTC = 100_000_000
MSAT_PER_BTC = MSAT_PER_SAT * SAT_PER_BTC  # 10^11

# 21M BTC hard cap, in msat. Fits easily in a signed 64-bit integer
# (2.1e18 < 9.22e18), so a BIGINT column holds any real balance.
MAX_SUPPLY_MSAT = 21_000_000 * MSAT_PER_BTC


class Unit(str, Enum):
    BTC = "btc"
    SAT = "sat"
    MSAT = "msat"


_MSAT_PER_UNIT = {Unit.BTC: MSAT_PER_BTC, Unit.SAT: MSAT_PER_SAT, Unit.MSAT: 1}


class AmountError(ValueError):
    pass


def to_msat(value: int | str | Decimal, unit: Unit | str = Unit.SAT) -> int:
    """Convert a BTC / sat / msat quantity to integer msat, exactly.

    ``value`` may be an int, a Decimal or a decimal string ("0.00002847",
    "1,234.5"). Floats are refused on purpose. Raises AmountError if the
    value has more precision than 1 msat (e.g. 12 BTC decimal places).
    """
    unit = Unit(unit)
    if isinstance(value, bool) or isinstance(value, float):
        raise AmountError("use int, str or Decimal for amounts, never float")
    if isinstance(value, int):
        return value * _MSAT_PER_UNIT[unit]
    if isinstance(value, str):
        cleaned = value.strip().replace(",", "").replace("_", "")
        try:
            value = Decimal(cleaned)
        except InvalidOperation as exc:
            raise AmountError(f"not a number: {value!r}") from exc
    if not isinstance(value, Decimal) or not value.is_finite():
        raise AmountError(f"not a finite amount: {value!r}")
    msat = value * _MSAT_PER_UNIT[unit]
    if msat != msat.to_integral_value():
        raise AmountError(f"{value} {unit.value} is finer than 1 msat")
    return int(msat)


def sat(n: int | str | Decimal) -> int:
    return to_msat(n, Unit.SAT)


def btc(n: int | str | Decimal) -> int:
    return to_msat(n, Unit.BTC)


def msat(n: int | str | Decimal) -> int:
    return to_msat(n, Unit.MSAT)


def is_whole_sat(amount_msat: int) -> bool:
    return amount_msat % MSAT_PER_SAT == 0


@dataclass(frozen=True)
class DisplayPrefs:
    """User display settings. Default per spec: sats.

    ``symbol`` overrides the unit label ("₿", "sats", "丰" ...). ``symbol_first``
    puts it before the number (₿0.00000324) instead of after (324 sats).
    """

    unit: Unit = Unit.SAT
    symbol: str | None = None
    symbol_first: bool | None = None
    thousands_sep: bool = True


_DEFAULT_SYMBOL = {Unit.BTC: "BTC", Unit.SAT: "sats", Unit.MSAT: "msats"}


def _group(int_part: str, sep: bool) -> str:
    return f"{int(int_part):,}" if sep else int_part


def format_amount(amount_msat: int, prefs: DisplayPrefs | None = None) -> str:
    """Render an msat amount for people. Exact, never rounds.

    BTC always shows 8 decimals (11 if there are sub-sat msats).
    Sats show a fractional part only when the amount is not a whole sat
    (e.g. "1,234.567 sats"). [GUESS] The spec does not say how to show
    sub-sat amounts in sats mode; showing them exactly beats hiding them.
    """
    p = prefs or DisplayPrefs()
    neg = amount_msat < 0
    a = abs(amount_msat)

    if p.unit is Unit.MSAT:
        body = _group(str(a), p.thousands_sep)
    elif p.unit is Unit.SAT:
        whole, frac = divmod(a, MSAT_PER_SAT)
        body = _group(str(whole), p.thousands_sep)
        if frac:
            body += "." + f"{frac:03d}".rstrip("0")
    else:  # BTC
        whole, frac = divmod(a, MSAT_PER_BTC)
        frac_str = f"{frac:011d}"
        if frac_str.endswith("000"):
            frac_str = frac_str[:8]
        # BTC is conventionally not thousands-grouped in the fraction.
        body = _group(str(whole), p.thousands_sep) + "." + frac_str

    symbol = p.symbol if p.symbol is not None else _DEFAULT_SYMBOL[p.unit]
    symbol_first = p.symbol_first if p.symbol_first is not None else len(symbol) == 1
    sign = "-" if neg else ""
    if not symbol:
        return sign + body
    if symbol_first:
        return f"{sign}{symbol}{body}"
    return f"{sign}{body} {symbol}"


def to_decimal_btc(amount_msat: int) -> Decimal:
    """Exact BTC Decimal with 11 places, for export or a NUMERIC column."""
    return (Decimal(amount_msat) / MSAT_PER_BTC).quantize(Decimal("1e-11"))
