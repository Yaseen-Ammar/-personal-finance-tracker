"""Flag money amounts in the AI's text that don't come from the user's records.

An amount counts as verified when the same value appears in the facts table or
in any tool result the agents received during the run. Anything else (a guess,
a sum the model worked out itself, a typo) is marked "(unverified)".

Money is recognised as a number with exactly two decimals in the configured
locale's format (1,234.50 for en_US, 1.234,50 for de_DE). Percentages, years,
dates and counts never have two decimals in the app's output, so they are left
alone. No AI packages are imported here.
"""
import re
from collections.abc import Iterable
from decimal import Decimal, InvalidOperation
from functools import lru_cache

from babel.numbers import get_decimal_symbol, get_group_symbol

UNVERIFIED = "(unverified)"


@lru_cache(maxsize=16)
def _amount_pattern(locale: str) -> re.Pattern:
    decimal, group = re.escape(get_decimal_symbol(locale)), re.escape(get_group_symbol(locale))
    # Not inside a longer number, and not a percentage.
    return re.compile(
        rf"(?<![\d{decimal}{group}])(\d{{1,3}}(?:{group}\d{{3}})+|\d+){decimal}(\d{{2}})(?![\d%]|\s%)",
    )


def find_amounts(text: str, locale: str) -> list[tuple[re.Match, Decimal]]:
    """Every money-looking number in `text` with its value (always positive)."""
    found = []
    for match in _amount_pattern(locale).finditer(text):
        digits = re.sub(r"\D", "", match.group(1))
        try:
            found.append((match, Decimal(f"{digits}.{match.group(2)}")))
        except InvalidOperation:  # pragma: no cover - the pattern only matches digits
            continue
    return found


def known_amounts(sources: Iterable[str], locale: str) -> frozenset[Decimal]:
    """The values of every amount in the facts table and the tool results."""
    return frozenset(value for text in sources for _, value in find_amounts(text, locale))


def _with_symbol(text: str, start: int, end: int, symbol: str) -> tuple[int, int]:
    """Widen an amount to include a currency symbol written before or after it."""
    if symbol:
        before = text[max(0, start - len(symbol) - 1):start]
        if before.endswith(symbol):
            start -= len(symbol)
        after = text[end:end + len(symbol) + 1]
        if after.startswith(symbol):
            end += len(symbol)
        elif after[:1].isspace() and after[1:].startswith(symbol):
            end += len(symbol) + 1
    return start, end


def flag_unverified(
    text: str, known: frozenset[Decimal], locale: str, symbol: str
) -> tuple[str, tuple[str, ...]]:
    """`text` with " (unverified)" after each amount not in `known`, and those amounts."""
    pieces: list[str] = []
    flagged: list[str] = []
    position = 0
    for match, value in find_amounts(text, locale):
        if value in known:
            continue
        start, end = _with_symbol(text, match.start(), match.end(), symbol)
        flagged.append(text[start:end])
        pieces.append(f"{text[position:end]} {UNVERIFIED}")
        position = end
    pieces.append(text[position:])
    return "".join(pieces), tuple(flagged)
