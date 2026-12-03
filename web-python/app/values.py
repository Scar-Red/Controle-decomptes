import re
from decimal import Decimal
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
