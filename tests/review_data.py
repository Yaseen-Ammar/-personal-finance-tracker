"""Known budget history for Alice and Bob, shared by the budget review tests.

Needs no AI packages. Alice reviews June 2026, so her averages use March to May:

* Groceries: 300.00, 330.00 and 270.00 in March-May (average 300.00), 120.00 so far
  in June, and a June budget of 250.00
* Dining Out: 100.01 in April only (average 33.34), nothing in June, no budget
* Transport: a June budget of 80.00 and no spending
* Not counted: a 999.00 grocery shop in February (before the window), a 500.00
  transfer to savings in May, and a 3,000.00 salary in June

Alice has records in all of March to May, so her averages divide by 3.

Bob has 12.34 of groceries in June with a 10.00 budget, and his own category. He has
no records before June, so his averages are 0.00 over the minimum of 1 month.
"""
from datetime import date
from decimal import Decimal

from sqlalchemy import select

from app.extensions import db
from app.models import AccountType, Budget, FlowType
from app.services.budget_service import create_budget
from app.services.category_service import create_category
from app.services.periods import Month

from .conftest import add_account, add_transfer, add_txn, category_of

JUNE_2026 = Month(date(2026, 6, 1))
QUERY = {"year": "2026", "month": "6"}

# What gather() should report for Alice in June 2026, ordered by name.
ALICE_FIGURES = [
    {"name": "Dining Out", "budget": None, "spent": "0.00", "average": "33.34", "average_months": 3},
    {"name": "Groceries", "budget": "250.00", "spent": "120.00", "average": "300.00", "average_months": 3},
    {"name": "Transport", "budget": "80.00", "spent": "0.00", "average": "0.00", "average_months": 3},
]
BOB_ONLY_CATEGORY = "BobOnlyCategory"


def build_alice(user) -> None:
    checking = add_account(user, "Checking", opening="5000.00")
    savings = add_account(user, "Savings", kind=AccountType.SAVINGS)
    for month, amount in ((3, "300.00"), (4, "330.00"), (5, "270.00"), (6, "120.00")):
        add_txn(user, checking, "Groceries", amount, on=date(2026, month, 10))
    add_txn(user, checking, "Groceries", "999.00", on=date(2026, 2, 10))
    add_txn(user, checking, "Dining Out", "100.01", on=date(2026, 4, 3))
    add_txn(user, checking, "Salary", "3000.00", on=date(2026, 6, 1))
    add_transfer(user, checking, savings, "500.00", on=date(2026, 5, 20))
    create_budget(user.id, JUNE_2026, category_of(user, "Groceries").id, Decimal("250.00"))
    create_budget(user.id, JUNE_2026, category_of(user, "Transport").id, Decimal("80.00"))


def build_bob(user) -> None:
    bank = add_account(user, "BobBank", opening="50.00")
    add_txn(user, bank, "Groceries", "12.34", on=date(2026, 6, 2))
    create_budget(user.id, JUNE_2026, category_of(user, "Groceries").id, Decimal("10.00"))
    create_category(user.id, BOB_ONLY_CATEGORY, FlowType.EXPENSE)
    add_txn(user, bank, BOB_ONLY_CATEGORY, "7.00", on=date(2026, 6, 3))


def cid(user, name: str) -> int:
    return category_of(user, name).id


def budgets_of(user, month: Month = JUNE_2026) -> dict[str, Decimal]:
    """{category name: limit} for one user and month, read fresh from the database."""
    db.session.expire_all()
    rows = db.session.execute(
        select(Budget).where(Budget.user_id == user.id, Budget.month == month.first)
    ).scalars()
    return {budget.category.name: Decimal(budget.amount) for budget in rows}


ALICE_BUDGETS_BEFORE = {"Groceries": Decimal("250.00"), "Transport": Decimal("80.00")}
BOB_BUDGETS_BEFORE = {"Groceries": Decimal("10.00")}
