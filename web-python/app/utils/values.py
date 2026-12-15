import re
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from unicodedata import normalize


DECIMAL_PATTERN = re.compile(r"-?[0-9]{1,12}(?:\.[0-9]{1,6})?")


def normalize_code(value: str) -> str:
    return normalize("NFC", value.strip().upper())


def decimal_string(value: object, *, unsigned: bool = False) -> str | None:
    if isinstance(value, str) and DECIMAL_PATTERN.fullmatch(value) and not (unsigned and value.startswith("-")):
        return value
    return None


def clean_input_decimal(value: object, *, unsigned: bool = False) -> str | None:
    if isinstance(value, (str, int, float, Decimal)) and not isinstance(value, bool):
        return decimal_string(str(value).strip().replace(",", "."), unsigned=unsigned)
    return None


def display_decimal(value: object) -> str:
    if not isinstance(value, (str, int, float, Decimal)) or isinstance(value, bool) or value == "":
        return "—"
    if isinstance(value, str) and value.strip() in frozenset("-‐‑‒–—−"):
        value = 0
    try:
        number = Decimal(str(value))
        if number.is_finite():
            rounded = number.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            return format(rounded if rounded else abs(rounded), ".2f").replace(".", ",")
    except InvalidOperation:
        pass
    return str(value)
