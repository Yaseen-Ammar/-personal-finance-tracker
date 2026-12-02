"""Monthly category budgets.

* A budget is a spending limit for ONE expense category in ONE calendar month
  (the model enforces one per user/category/month and amount > 0).
* "Spent" is that month's expense total for the category, taken from the same
  source as the dashboard (analytics_service.category_totals): transfers are
  never included, and archived accounts' history is.
* Status uses exact Decimal comparisons, never rounded percentages.
"""
import enum
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import ROUND_DOWN, Decimal

from sqlalchemy import select

from app.extensions import db
from app.models import Budget, Category, FlowType

from .analytics_service import CategorySpend, category_totals
from .common import ServiceError, commit, get_owned_or_404
from .periods import Month, max_year
from .validation import CENT, MIN_DATE, validate_amount

ZERO = Decimal("0.00")
HUNDRED = Decimal("100")
WARN_AT = Decimal("80")  # "close to limit" from this percentage of the limit
PERCENT = Decimal("0.1")


class Status(str, enum.Enum):
    OK = "ok"
    WARNING = "warning"
    OVER = "over"


_SEVERITY = {Status.OVER: 2, Status.WARNING: 1, Status.OK: 0}


@dataclass(frozen=True)
class BudgetLine:
    budget: Budget
    category: Category
    spent: Decimal

    @property
    def limit(self) -> Decimal:
        return Decimal(self.budget.amount)

    @property
    def remaining(self) -> Decimal:
        """Negative when over budget."""
        return (self.limit - self.spent).quantize(CENT)

    @property
    def over_by(self) -> Decimal:
        return max(-self.remaining, ZERO)

    @property
    def percent(self) -> Decimal:
        # Rounded DOWN so 99.96% is never displayed as "100.0%" while still under the limit.
        return (self.spent / self.limit * HUNDRED).quantize(PERCENT, rounding=ROUND_DOWN)

    @property
    def bar_width(self) -> Decimal:
        return min(self.percent, HUNDRED)

    @property
    def status(self) -> Status:
        if self.spent > self.limit:
            return Status.OVER
        if self.spent * HUNDRED >= self.limit * WARN_AT:  # exact, no rounding
            return Status.WARNING
        return Status.OK


@dataclass(frozen=True)
class BudgetSummary:
    month: Month
    lines: list[BudgetLine]
    unbudgeted: list[CategorySpend]
    has_previous: bool  # the previous month has any budgets at all
    copyable_count: int  # previous-month budgets whose category has no budget yet this month

    @property
    def total_budgeted(self) -> Decimal:
        return sum((line.limit for line in self.lines), ZERO).quantize(CENT)

    @property
    def total_spent(self) -> Decimal:
        """Spending in budgeted categories only (so it compares like with like)."""
        return sum((line.spent for line in self.lines), ZERO).quantize(CENT)

    @property
    def remaining(self) -> Decimal:
        return (self.total_budgeted - self.total_spent).quantize(CENT)

    @property
    def percent_spent(self) -> Decimal | None:
        if self.total_budgeted <= 0:
            return None
        return (self.total_spent / self.total_budgeted * HUNDRED).quantize(PERCENT, rounding=ROUND_DOWN)

    @property
    def over_count(self) -> int:
        return sum(1 for line in self.lines if line.status is Status.OVER)

    @property
    def warning_count(self) -> int:
        return sum(1 for line in self.lines if line.status is Status.WARNING)

    @property
    def unbudgeted_total(self) -> Decimal:
        return sum((c.total for c in self.unbudgeted), ZERO).quantize(CENT)


# ---- reading -----------------------------------------------------------------------------
def _budgeted_category_ids(user_id: int, month: Month) -> set[int]:
    return set(
        db.session.execute(
            select(Budget.category_id).where(Budget.user_id == user_id, Budget.month == month.first)
        ).scalars()
    )


def summarize(user_id: int, month: Month) -> BudgetSummary:
    rows = db.session.execute(
        select(Budget, Category)
        .join(Category, Budget.category_id == Category.id)
        .where(
            Budget.user_id == user_id,
            Category.user_id == user_id,
            Budget.month == month.first,
        )
    ).all()
    spending = category_totals(user_id, FlowType.EXPENSE, month.first, month.last)
    spent_by_category = {c.category_id: c.total for c in spending}
    budgeted_ids = {category.id for _, category in rows}

    lines = [BudgetLine(b, c, spent_by_category.get(c.id, ZERO)) for b, c in rows]
    # Most at-risk first: over, then close to limit, then by how much of the limit is used.
    lines.sort(key=lambda l: (-_SEVERITY[l.status], -l.percent, l.category.name.lower()))
    previous_ids = _budgeted_category_ids(user_id, month.shift(-1))
    return BudgetSummary(
        month=month,
        lines=lines,
        unbudgeted=[c for c in spending if c.category_id not in budgeted_ids],
        has_previous=bool(previous_ids),
        copyable_count=len(previous_ids - budgeted_ids),
    )


def available_categories(user_id: int, month: Month) -> list[Category]:
    """Expense categories that don't yet have a budget this month."""
    taken = select(Budget.category_id).where(Budget.user_id == user_id, Budget.month == month.first)
    return list(
        db.session.execute(
            select(Category)
            .where(
                Category.user_id == user_id,
                Category.type == FlowType.EXPENSE,
                Category.id.not_in(taken),
            )
            .order_by(Category.name)
        ).scalars()
    )


# ---- writing -----------------------------------------------------------------------------
def _check_month(month: Month) -> None:
    if not (MIN_DATE.year <= month.year <= max_year()):
        raise ServiceError(f"Please choose a month between {MIN_DATE.year} and {max_year()}.")


def create_budget(user_id: int, month: Month, category_id: int, amount) -> Budget:
    _check_month(month)
    limit = validate_amount(amount, field="Budget amount")
    category = db.session.execute(
        select(Category).where(Category.id == category_id, Category.user_id == user_id)
    ).scalar_one_or_none()
    if category is None or category.type is not FlowType.EXPENSE:
        raise ServiceError("Please choose one of your expense categories.")
    existing = db.session.execute(
        select(Budget.id).where(
            Budget.user_id == user_id, Budget.category_id == category.id, Budget.month == month.first
        )
    ).first()
    if existing is not None:
        raise ServiceError(f"'{category.name}' already has a budget for {month.label}.")

    budget = Budget(user_id=user_id, category_id=category.id, month=month.first, amount=limit)
    db.session.add(budget)
    commit("creating a budget")
    return budget


def update_budget(user_id: int, budget_id: int, amount) -> Budget:
    budget = get_owned_or_404(Budget, budget_id, user_id)
    budget.amount = validate_amount(amount, field="Budget amount")
    commit("updating a budget")
    return budget


def delete_budget(user_id: int, budget_id: int) -> Month:
    """Delete a budget and return the month it belonged to (for redirecting back)."""
    budget = get_owned_or_404(Budget, budget_id, user_id)
    month = Month.of(budget.month)
    db.session.delete(budget)
    commit("deleting a budget")
    return month


def copy_previous_month(user_id: int, month: Month) -> int:
    """Copy last month's limits into `month` for categories without a budget yet.

    Additive and idempotent: existing budgets are never overwritten, and running
    it twice creates nothing new. Returns how many budgets were created.
    """
    _check_month(month)
    previous = month.shift(-1)
    source = db.session.execute(
        select(Budget.category_id, Budget.amount).where(
            Budget.user_id == user_id, Budget.month == previous.first
        )
    ).all()
    if not source:
        raise ServiceError(f"You have no budgets in {previous.label} to copy.")
    already = set(
        db.session.execute(
            select(Budget.category_id).where(Budget.user_id == user_id, Budget.month == month.first)
        ).scalars()
    )
    created = 0
    for category_id, amount in source:
        if category_id in already:
            continue
        db.session.add(
            Budget(user_id=user_id, category_id=category_id, month=month.first, amount=Decimal(amount))
        )
        created += 1
    if created:
        commit("copying budgets")  # one transaction: all copied, or none
    return created


@dataclass(frozen=True)
class SaveResult:
    """What save_budget_amounts did with each line it was given."""

    created: int = 0
    updated: int = 0
    skipped: int = 0  # failed the checks below, so not saved

    @property
    def saved(self) -> int:
        return self.created + self.updated


def _expense_category_ids(user_id: int, candidates: set[int]) -> set[int]:
    if not candidates:
        return set()
    return set(
        db.session.execute(
            select(Category.id).where(
                Category.user_id == user_id,
                Category.type == FlowType.EXPENSE,
                Category.id.in_(candidates),
            )
        ).scalars()
    )


def save_budget_amounts(user_id: int, month: Month, amounts: Mapping[int, object]) -> SaveResult:
    """Set `month`'s budget for each category in `amounts` (id -> amount), in ONE transaction.

    Used by the AI budget review once the user has approved its lines. Every line
    is checked again here, because data can change while a review waits: the
    category must still be one of the user's expense categories and the amount
    must pass validate_amount. Lines that fail are skipped (and counted), never
    saved. Existing budgets are updated and missing ones created; everything is
    committed together, or nothing is.
    """
    _check_month(month)
    allowed = _expense_category_ids(user_id, {key for key in amounts if type(key) is int})
    existing = {
        budget.category_id: budget
        for budget in db.session.execute(
            select(Budget).where(
                Budget.user_id == user_id, Budget.month == month.first, Budget.category_id.in_(allowed)
            )
        ).scalars()
    }

    created = updated = 0
    for category_id, raw_amount in amounts.items():
        if category_id not in allowed:
            continue
        try:
            limit = validate_amount(raw_amount, field="Budget amount")
        except ServiceError:
            continue
        if category_id in existing:
            existing[category_id].amount = limit
            updated += 1
        else:
            db.session.add(Budget(user_id=user_id, category_id=category_id, month=month.first, amount=limit))
            created += 1
    if created or updated:
        commit("saving reviewed budgets")  # one transaction: all saved, or none
    return SaveResult(created=created, updated=updated, skipped=len(amounts) - created - updated)
