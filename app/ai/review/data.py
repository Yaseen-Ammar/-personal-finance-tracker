"""The plain-code parts of the budget review. No AI packages are imported here.

* gather():             the figures the model sees, read through the existing services
* validate_proposals(): keep only the model's proposals that pass the app's own rules
* approved_amounts():   turn the user's accept / edit / reject choices into amounts

Everything returned is plain data (str, int, None, lists and dicts) because it is
kept in the LangGraph checkpoint between requests. Money is a str of a 2-dp Decimal.
"""
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from decimal import Decimal
from typing import TypedDict

from app.ai.questions import normalise_question as collapse_whitespace
from app.models import FlowType
from app.services import budget_service
from app.services.analytics_service import category_totals, monthly_totals
from app.services.common import ServiceError
from app.services.periods import Month
from app.services.validation import CENT, clean_text, validate_amount

AVERAGE_MONTHS = 3  # the average looks at up to this many full months before the reviewed one
MIN_AVERAGE_MONTHS = 1  # divide by at least this, so a user with no history never divides by zero
MAX_REASON_LENGTH = 160
ELLIPSIS = "…"
FORMAT_CATEGORY = "Cf"  # Unicode: bidi overrides, zero-width characters, BOM
CONTROL_CATEGORY = "Cc"  # Unicode: C0 and C1 control characters
ZERO = Decimal("0.00")

ACCEPT, EDIT, REJECT = "accept", "edit", "reject"


class CategoryFigures(TypedDict):
    id: int
    name: str
    budget: str | None  # this month's limit, or None when there is no budget
    spent: str  # spent in this month so far
    average: str  # average monthly spending over the average_months months below
    average_months: int  # earlier months with records the average covers (see history_months)


class Proposal(TypedDict):
    category_id: int
    name: str
    budget: str | None
    spent: str
    average: str
    average_months: int
    amount: str  # the suggested monthly budget
    reason: str


def _money(value: Decimal | None) -> str | None:
    return None if value is None else str(Decimal(value).quantize(CENT))


def history_months(user_id: int, month: Month) -> int:
    """How many of the AVERAGE_MONTHS months before `month` have any income or
    expense recorded, and at least MIN_AVERAGE_MONTHS.

    A user who started tracking recently has fewer months of history, and dividing
    by AVERAGE_MONTHS anyway would make their average look too low. Months are
    counted for the whole user, not per category: a month with records but nothing
    spent in a category still counts as a month of 0.00 for that category.
    """
    totals = monthly_totals(user_id, month.shift(-AVERAGE_MONTHS), month.shift(-1))
    with_records = sum(1 for total in totals if total.income or total.expenses)
    return max(with_records, MIN_AVERAGE_MONTHS)


def gather(user_id: int, month: Month) -> list[CategoryFigures]:
    """Figures for each of the user's expense categories that has a budget this month,
    spending this month, or spending in the previous AVERAGE_MONTHS months.

    Every number comes from the existing (user-scoped) services: budgets and this
    month's spending from budget_service.summarize, the history from
    analytics_service.category_totals. Transfers are never spending. Averages
    divide by history_months, the earlier months that have records.
    """
    months = history_months(user_id, month)
    summary = budget_service.summarize(user_id, month)
    history = category_totals(
        user_id, FlowType.EXPENSE, month.shift(-AVERAGE_MONTHS).first, month.shift(-1).last
    )
    names = {
        **{item.category_id: item.name for item in history},
        **{item.category_id: item.name for item in summary.unbudgeted},
        **{line.category.id: line.category.name for line in summary.lines},
    }
    budgets = {line.category.id: line.limit for line in summary.lines}
    spent = {
        **{item.category_id: item.total for item in summary.unbudgeted},
        **{line.category.id: line.spent for line in summary.lines},
    }
    averages = {item.category_id: item.total / months for item in history}
    figures = [
        CategoryFigures(
            id=category_id,
            name=name,
            budget=_money(budgets.get(category_id)),
            spent=_money(spent.get(category_id, ZERO)),
            average=_money(averages.get(category_id, ZERO)),
            average_months=months,
        )
        for category_id, name in names.items()
    ]
    return sorted(figures, key=lambda row: (row["name"].casefold(), row["id"]))


def _reason(value: object) -> str:
    """One line of plain text, shortened if too long. ServiceError if blank or unsafe.

    Invisible formatting characters (bidi overrides, zero-width spaces) are removed,
    so a reason can't reorder or hide text on screen. Control characters are refused.
    """
    text = collapse_whitespace(value) if isinstance(value, str) else ""
    text = "".join(char for char in text if unicodedata.category(char) != FORMAT_CATEGORY)
    if any(unicodedata.category(char) == CONTROL_CATEGORY for char in text):
        raise ServiceError("Reason contains control characters.")
    if len(text) > MAX_REASON_LENGTH:
        text = text[: MAX_REASON_LENGTH - len(ELLIPSIS)].rstrip() + ELLIPSIS
    return clean_text(text, field="Reason", max_len=MAX_REASON_LENGTH, required=True)


def _checked(item: object, figures_by_id: Mapping[int, CategoryFigures]) -> Proposal | None:
    if not isinstance(item, Mapping):
        return None
    category_id = item.get("category_id")
    if type(category_id) is not int or category_id not in figures_by_id:
        return None  # another user's, an income or an unknown category
    try:
        amount = validate_amount(item.get("amount"), field="Amount")
        reason = _reason(item.get("reason"))
    except ServiceError:
        return None
    figures = figures_by_id[category_id]
    return Proposal(
        category_id=category_id,
        name=figures["name"],
        budget=figures["budget"],
        spent=figures["spent"],
        average=figures["average"],
        average_months=figures["average_months"],
        amount=str(amount),
        reason=reason,
    )


def validate_proposals(
    raw: Iterable[object], figures: Sequence[CategoryFigures]
) -> tuple[list[Proposal], int]:
    """The usable proposals, in the model's order, and how many were dropped.

    A proposal is kept only if its category is one of `figures` (which gather()
    read for this user, so another user's or an income category never gets
    through), its amount passes validate_amount (exact Decimal, > 0, at most
    2 dp, no floats), its reason is usable, and its category wasn't proposed already.
    """
    figures_by_id = {row["id"]: row for row in figures}
    items = list(raw)
    kept: list[Proposal] = []
    for item in items:
        proposal = _checked(item, figures_by_id)
        if proposal is not None and all(p["category_id"] != proposal["category_id"] for p in kept):
            kept = [*kept, proposal]
    return kept, len(items) - len(kept)


def approved_amounts(
    proposals: Sequence[Mapping], lines: Iterable[Mapping]
) -> list[dict]:
    """[{category_id, amount}] to save, from the user's decision on each proposal.

    accept -> the proposed amount; edit -> the user's amount (validated again when
    saved); reject -> nothing. Only categories that were proposed count, and only
    the first decision for each.
    """
    proposed = {p["category_id"]: p["amount"] for p in proposals}
    decided: set[int] = set()
    approved: list[dict] = []
    for line in lines:
        category_id = line.get("category_id")
        if type(category_id) is not int or category_id not in proposed or category_id in decided:
            continue
        decided = decided | {category_id}
        decision = line.get("decision")
        if decision == ACCEPT:
            approved = [*approved, {"category_id": category_id, "amount": proposed[category_id]}]
        elif decision == EDIT:
            approved = [*approved, {"category_id": category_id, "amount": line.get("amount")}]
    return approved
