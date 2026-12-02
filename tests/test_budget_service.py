"""Budget rules and calculations. All arithmetic is exact Decimal."""
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from werkzeug.exceptions import NotFound

from app.extensions import db
from app.models import Budget, FlowType
from app.services.account_service import archive_account
from app.services.budget_service import (
    SaveResult,
    Status,
    available_categories,
    copy_previous_month,
    create_budget,
    delete_budget,
    save_budget_amounts,
    summarize,
    update_budget,
)
from app.services.category_service import create_category, delete_category, update_category
from app.services.common import ServiceError

from .conftest import add_account, add_transfer, add_txn, category_of

D = Decimal
JUNE = pytest.importorskip("app.services.periods").Month(date(2026, 6, 1))


@pytest.fixture
def acct(seeded_user):
    return add_account(seeded_user, "Checking", opening="5000.00")


def budget(user, cat, amount, month=JUNE):
    return create_budget(user.id, month, category_of(user, cat).id, D(amount))


def spend(user, acct, cat, amount, day=10, month=6):
    return add_txn(user, acct, cat, amount, on=date(2026, month, day))


def line(user, cat, month=JUNE):
    return next(l for l in summarize(user.id, month).lines if l.category.name == cat)


# ---- Creating ----------------------------------------------------------------------------
def test_create_budget_stores_exact_amount_on_the_first_of_the_month(seeded_user):
    b = budget(seeded_user, "Groceries", "400.50")
    assert (b.amount, b.month, b.user_id) == (D("400.50"), date(2026, 6, 1), seeded_user.id)


@pytest.mark.parametrize("amount", ["0", "0.00", "-5", "abc", "NaN", "Infinity", "1.234", "1e20", "1000000000000", "", None, 1.5])
def test_invalid_amounts_rejected(seeded_user, amount):
    with pytest.raises(ServiceError):
        create_budget(seeded_user.id, JUNE, category_of(seeded_user, "Groceries").id, amount)
    assert summarize(seeded_user.id, JUNE).lines == []


def test_only_expense_categories_can_have_budgets(seeded_user):
    with pytest.raises(ServiceError, match="expense categories"):
        create_budget(seeded_user.id, JUNE, category_of(seeded_user, "Salary").id, D("100"))


def test_cannot_budget_another_users_category_or_a_missing_one(seeded_user, seeded_other):
    with pytest.raises(ServiceError, match="expense categories"):
        create_budget(seeded_user.id, JUNE, category_of(seeded_other, "Groceries").id, D("100"))
    with pytest.raises(ServiceError):
        create_budget(seeded_user.id, JUNE, 999999, D("100"))
    assert db.session.query(Budget).count() == 0


def test_one_budget_per_category_per_month(seeded_user):
    budget(seeded_user, "Groceries", "100")
    with pytest.raises(ServiceError, match="already has a budget for June 2026"):
        budget(seeded_user, "Groceries", "200")
    budget(seeded_user, "Groceries", "200", month=JUNE.shift(1))   # another month: fine
    budget(seeded_user, "Transport", "50")                          # another category: fine
    assert db.session.query(Budget).count() == 3


@pytest.mark.parametrize("year", [1999, 2999])
def test_months_outside_the_supported_range_rejected(seeded_user, year):
    from app.services.periods import Month
    with pytest.raises(ServiceError, match="between"):
        create_budget(seeded_user.id, Month(date(year, 1, 1)), category_of(seeded_user, "Groceries").id, D("1"))


def test_database_itself_rejects_duplicates_and_non_positive_limits(seeded_user):
    cat = category_of(seeded_user, "Groceries").id
    db.session.add(Budget(user_id=seeded_user.id, category_id=cat, month=date(2026, 6, 20), amount=D("10")))
    db.session.commit()
    db.session.add(Budget(user_id=seeded_user.id, category_id=cat, month=date(2026, 6, 2), amount=D("20")))
    with pytest.raises(IntegrityError):
        db.session.commit()
    db.session.rollback()
    db.session.add(Budget(user_id=seeded_user.id, category_id=cat, month=date(2026, 7, 1), amount=D("0")))
    with pytest.raises(IntegrityError):
        db.session.commit()
    db.session.rollback()


# ---- Actual spending ---------------------------------------------------------------------------
def test_spent_counts_only_this_month_this_category_and_expenses(seeded_user, acct):
    budget(seeded_user, "Groceries", "300")
    spend(seeded_user, acct, "Groceries", "40.00", day=1)
    spend(seeded_user, acct, "Groceries", "60.00", day=30)
    spend(seeded_user, acct, "Groceries", "999.00", day=15, month=5)    # previous month
    spend(seeded_user, acct, "Groceries", "888.00", day=1, month=7)     # next month
    spend(seeded_user, acct, "Transport", "77.00")                       # other category
    add_txn(seeded_user, acct, "Salary", "5000.00", on=date(2026, 6, 5))  # income is never spending
    assert line(seeded_user, "Groceries").spent == D("100.00")


def test_transfers_are_never_spending(seeded_user, acct):
    other = add_account(seeded_user, "Savings")
    budget(seeded_user, "Groceries", "300")
    add_transfer(seeded_user, acct, other, "250.00", on=date(2026, 6, 9), desc="Groceries money")
    assert line(seeded_user, "Groceries").spent == D("0.00")


def test_archived_accounts_history_still_counts(seeded_user, acct):
    old = add_account(seeded_user, "Old card")
    budget(seeded_user, "Groceries", "300")
    add_txn(seeded_user, old, "Salary", "30.00", on=date(2026, 6, 2))
    spend(seeded_user, old, "Groceries", "30.00")
    archive_account(seeded_user.id, old.id)
    assert line(seeded_user, "Groceries").spent == D("30.00")


def test_other_users_spending_and_budgets_are_invisible(seeded_user, seeded_other, acct):
    theirs = add_account(seeded_other, "Theirs")
    budget(seeded_user, "Groceries", "100")
    budget(seeded_other, "Groceries", "50")
    spend(seeded_other, theirs, "Groceries", "49.00")
    mine = summarize(seeded_user.id, JUNE)
    assert [(l.category.name, l.limit, l.spent) for l in mine.lines] == [("Groceries", D("100.00"), D("0.00"))]
    assert summarize(seeded_other.id, JUNE).lines[0].spent == D("49.00")


# ---- Status thresholds (exact) ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "spent, status, percent, remaining",
    [
        ("0.00", Status.OK, "0.0", "100.00"),
        ("79.99", Status.OK, "79.9", "20.01"),        # one cent under 80%: still fine
        ("80.00", Status.WARNING, "80.0", "20.00"),   # exactly 80%
        ("99.99", Status.WARNING, "99.9", "0.01"),    # displayed 99.9, never rounded up to 100
        ("100.00", Status.WARNING, "100.0", "0.00"),  # AT the limit is not over it
        ("100.01", Status.OVER, "100.0", "-0.01"),    # one cent over
        ("150.00", Status.OVER, "150.0", "-50.00"),
    ],
)
def test_status_boundaries(seeded_user, acct, spent, status, percent, remaining):
    budget(seeded_user, "Groceries", "100.00")
    if D(spent):
        spend(seeded_user, acct, "Groceries", spent)
    l = line(seeded_user, "Groceries")
    assert (l.status, l.percent, l.remaining) == (status, D(percent), D(remaining))


def test_over_budget_details(seeded_user, acct):
    budget(seeded_user, "Groceries", "100.00")
    spend(seeded_user, acct, "Groceries", "132.55")
    l = line(seeded_user, "Groceries")
    assert (l.over_by, l.percent, l.bar_width) == (D("32.55"), D("132.5"), D("100.0"))  # bar capped, label honest


def test_float_artifacts_cannot_flip_the_status(seeded_user, acct):
    budget(seeded_user, "Groceries", "0.30")
    for _ in range(3):
        spend(seeded_user, acct, "Groceries", "0.10")      # 0.1 + 0.1 + 0.1 is 0.30000000000000004 in floats
    l = line(seeded_user, "Groceries")
    assert l.spent == D("0.30") and l.status is Status.WARNING and l.over_by == D("0.00")


# ---- Summary ----------------------------------------------------------------------------------------------
def test_summary_totals_ordering_and_unbudgeted(seeded_user, acct):
    budget(seeded_user, "Groceries", "100.00")       # 130 spent -> over
    budget(seeded_user, "Transport", "100.00")       # 85 spent  -> close
    budget(seeded_user, "Health", "100.00")          # 10 spent  -> ok
    spend(seeded_user, acct, "Groceries", "130.00")
    spend(seeded_user, acct, "Transport", "85.00")
    spend(seeded_user, acct, "Health", "10.00")
    spend(seeded_user, acct, "Dining Out", "40.00")  # no budget
    spend(seeded_user, acct, "Shopping", "60.00")    # no budget
    s = summarize(seeded_user.id, JUNE)
    assert [l.category.name for l in s.lines] == ["Groceries", "Transport", "Health"]   # most at risk first
    assert (s.total_budgeted, s.total_spent, s.remaining) == (D("300.00"), D("225.00"), D("75.00"))
    assert (s.over_count, s.warning_count, s.percent_spent) == (1, 1, D("75.0"))
    assert [(c.name, c.total) for c in s.unbudgeted] == [("Shopping", D("60.00")), ("Dining Out", D("40.00"))]
    assert s.unbudgeted_total == D("100.00")


def test_summary_of_an_empty_month(seeded_user):
    s = summarize(seeded_user.id, JUNE)
    assert (s.lines, s.unbudgeted, s.has_previous, s.total_budgeted, s.percent_spent, s.over_count) == ([], [], False, D("0.00"), None, 0)


def test_overall_remaining_can_be_negative(seeded_user, acct):
    budget(seeded_user, "Groceries", "50.00")
    spend(seeded_user, acct, "Groceries", "80.00")
    assert summarize(seeded_user.id, JUNE).remaining == D("-30.00")


def test_available_categories_excludes_budgeted_income_and_foreign(seeded_user, seeded_other):
    budget(seeded_user, "Groceries", "10")
    names = [c.name for c in available_categories(seeded_user.id, JUNE)]
    assert "Groceries" not in names and "Salary" not in names and "Transport" in names
    assert len(names) == 9                                                        # 10 expense defaults - 1 budgeted
    assert "Groceries" in [c.name for c in available_categories(seeded_user.id, JUNE.shift(1))]


# ---- Update / delete ----------------------------------------------------------------------------------------
def test_update_changes_only_the_amount(seeded_user):
    b = budget(seeded_user, "Groceries", "100")
    update_budget(seeded_user.id, b.id, D("250.25"))
    db.session.expire_all()
    fresh = db.session.get(Budget, b.id)
    assert (fresh.amount, fresh.month, fresh.category_id) == (D("250.25"), date(2026, 6, 1), b.category_id)


@pytest.mark.parametrize("amount", ["0", "-1", "abc", "1.005"])
def test_update_rejects_bad_amounts(seeded_user, amount):
    b = budget(seeded_user, "Groceries", "100")
    with pytest.raises(ServiceError):
        update_budget(seeded_user.id, b.id, amount)
    db.session.expire_all()
    assert db.session.get(Budget, b.id).amount == D("100.00")


def test_update_and_delete_are_owner_only(seeded_user, seeded_other):
    b = budget(seeded_user, "Groceries", "100")
    with pytest.raises(NotFound):
        update_budget(seeded_other.id, b.id, D("1"))
    with pytest.raises(NotFound):
        delete_budget(seeded_other.id, b.id)
    assert db.session.get(Budget, b.id) is not None


def test_delete_returns_the_month_and_leaves_transactions_alone(seeded_user, acct):
    b = budget(seeded_user, "Groceries", "100", month=JUNE.shift(2))
    spend(seeded_user, acct, "Groceries", "5.00", month=8)
    assert delete_budget(seeded_user.id, b.id) == JUNE.shift(2)
    assert db.session.query(Budget).count() == 0
    from app.models import Transaction
    assert db.session.query(Transaction).count() == 1


# ---- Copy previous month ----------------------------------------------------------------------------------------
def test_copy_creates_missing_budgets_and_never_overwrites(seeded_user):
    may = JUNE.shift(-1)
    budget(seeded_user, "Groceries", "100", month=may)
    budget(seeded_user, "Transport", "60", month=may)
    budget(seeded_user, "Transport", "75", month=JUNE)       # already set in June: must survive
    assert copy_previous_month(seeded_user.id, JUNE) == 1
    amounts = {l.category.name: l.limit for l in summarize(seeded_user.id, JUNE).lines}
    assert amounts == {"Groceries": D("100.00"), "Transport": D("75.00")}


def test_copy_is_idempotent(seeded_user):
    budget(seeded_user, "Groceries", "100", month=JUNE.shift(-1))
    assert copy_previous_month(seeded_user.id, JUNE) == 1
    assert copy_previous_month(seeded_user.id, JUNE) == 0
    assert db.session.query(Budget).count() == 2


def test_copy_with_nothing_to_copy_explains_why(seeded_user):
    with pytest.raises(ServiceError, match="no budgets in May 2026"):
        copy_previous_month(seeded_user.id, JUNE)


def test_copy_crosses_the_year_boundary_and_ignores_other_users(seeded_user, seeded_other):
    from app.services.periods import Month
    dec, jan = Month(date(2025, 12, 1)), Month(date(2026, 1, 1))
    budget(seeded_user, "Groceries", "100", month=dec)
    budget(seeded_other, "Transport", "999", month=dec)
    assert copy_previous_month(seeded_user.id, jan) == 1
    assert [(l.category.name, l.limit) for l in summarize(seeded_user.id, jan).lines] == [("Groceries", D("100.00"))]
    assert summarize(seeded_other.id, jan).lines == []
    after = summarize(seeded_user.id, jan)
    assert after.has_previous is True and after.copyable_count == 0     # nothing left to copy


# ---- Interaction with categories ---------------------------------------------------------------------------------------
def test_category_with_budgets_cannot_be_retyped(seeded_user):
    cat = create_category(seeded_user.id, "Pets", FlowType.EXPENSE)
    create_budget(seeded_user.id, JUNE, cat.id, D("30"))
    with pytest.raises(ServiceError, match="1 budget"):
        update_category(seeded_user.id, cat.id, "Pets", FlowType.INCOME)
    update_category(seeded_user.id, cat.id, "Pet care", FlowType.EXPENSE)     # renaming is still fine
    assert category_of(seeded_user, "Pet care").type is FlowType.EXPENSE


def test_deleting_a_category_removes_its_budgets(seeded_user):
    """Regression guard: SQLAlchemy must leave this to the database's ON DELETE CASCADE
    instead of trying to NULL out budgets.category_id (which would raise)."""
    cat = create_category(seeded_user.id, "Pets", FlowType.EXPENSE)
    create_budget(seeded_user.id, JUNE, cat.id, D("30"))
    create_budget(seeded_user.id, JUNE.shift(1), cat.id, D("30"))
    keep = budget(seeded_user, "Groceries", "100")
    delete_category(seeded_user.id, cat.id)
    db.session.expire_all()
    assert [b.id for b in db.session.execute(select(Budget)).scalars()] == [keep.id]


# ---- Saving reviewed amounts (the AI budget review) -----------------------------------------------------------------
def limits(user, month=JUNE):
    db.session.expire_all()
    return {l.category.name: l.limit for l in summarize(user.id, month).lines}


def test_save_budget_amounts_creates_and_updates(seeded_user):
    groceries = budget(seeded_user, "Groceries", "100")
    result = save_budget_amounts(
        seeded_user.id, JUNE, {groceries.category_id: "250.00", category_of(seeded_user, "Transport").id: D("80")}
    )
    assert result == SaveResult(created=1, updated=1, skipped=0)
    assert result.saved == 2
    assert limits(seeded_user) == {"Groceries": D("250.00"), "Transport": D("80.00")}


def test_save_budget_amounts_rechecks_every_line(seeded_user, seeded_other):
    cat = lambda name: category_of(seeded_user, name).id  # noqa: E731
    amounts = {
        cat("Groceries"): "50",
        category_of(seeded_other, "Groceries").id: "50",   # Bob's category
        cat("Salary"): "50",                                # an income category
        999999: "50",                                       # no such category
        cat("Transport"): "0",
        cat("Dining Out"): 12.5,                            # floats are never money
        cat("Health"): "1.234",
        cat("Shopping"): None,
        str(cat("Utilities")): "50",                        # ids must be ints
    }
    assert save_budget_amounts(seeded_user.id, JUNE, amounts) == SaveResult(created=1, updated=0, skipped=8)
    assert limits(seeded_user) == {"Groceries": D("50.00")}
    assert limits(seeded_other) == {}


def test_save_budget_amounts_commits_once(seeded_user, monkeypatch):
    commits = []
    real_commit = db.session.commit
    monkeypatch.setattr(db.session, "commit", lambda: commits.append(1) or real_commit())
    names = ("Groceries", "Transport", "Dining Out")
    save_budget_amounts(seeded_user.id, JUNE, {category_of(seeded_user, n).id: "10" for n in names})
    assert len(commits) == 1


def test_a_failed_save_changes_nothing(seeded_user, monkeypatch):
    groceries = budget(seeded_user, "Groceries", "100")

    def failing_commit():
        raise SQLAlchemyError("disk full")

    monkeypatch.setattr(db.session, "commit", failing_commit)
    with pytest.raises(ServiceError, match="Something went wrong"):
        save_budget_amounts(
            seeded_user.id, JUNE, {groceries.category_id: "300", category_of(seeded_user, "Transport").id: "80"}
        )
    monkeypatch.undo()
    assert limits(seeded_user) == {"Groceries": D("100.00")}


def test_nothing_to_save_means_no_commit(seeded_user, monkeypatch):
    commits = []
    monkeypatch.setattr(db.session, "commit", lambda: commits.append(1))
    assert save_budget_amounts(seeded_user.id, JUNE, {}) == SaveResult()
    assert save_budget_amounts(seeded_user.id, JUNE, {999999: "10"}) == SaveResult(skipped=1)
    assert commits == []


def test_save_budget_amounts_checks_the_month(seeded_user):
    from app.services.periods import Month

    with pytest.raises(ServiceError, match="between"):
        save_budget_amounts(seeded_user.id, Month(date(1999, 12, 1)), {category_of(seeded_user, "Groceries").id: "10"})
