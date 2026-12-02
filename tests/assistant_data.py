"""Known finances for Alice and Bob, shared by the assistant tests.

Needs no AI packages. All of Alice's activity is in June 2026:

* Checking (opening 1,000.00): salary +3,000.00, groceries -300.00, dining -150.00,
  transport -85.00, transfer -500.00 to Savings          -> balance 2,965.00
* Savings (opening 200.00): transfer +500.00               -> balance   700.00
* Budgets: Groceries 200.00 (over), Transport 100.00 (close), Dining Out 300.00 (ok)
"""
from datetime import date
from decimal import Decimal

from app.models import AccountType, FlowType
from app.services.budget_service import create_budget
from app.services.category_service import create_category
from app.services.periods import Month

from .conftest import add_account, add_transfer, add_txn, category_of

JUNE_2026 = Month(date(2026, 6, 1))

# Strings that only exist in one user's data. Case-sensitive on purpose: Bob's
# account type is "checking", Alice's account is named "Checking".
ALICE_SECRETS = (
    "Checking", "Savings", "weekly shop", "pizza night", "June salary", "bus pass",
    "AliceSideHustle", "$3,000.00", "$2,965.00", "$535.00",
)
BOB_SECRETS = ("BobBank", "bob-only-snack", "$12.34", "$37.66")

# One valid call of every tool, as (name, args).
ALL_TOOL_CALLS = (
    ("list_accounts", {}),
    ("list_categories", {}),
    ("period_summary", {"start_date": "2026-06-01", "end_date": "2026-06-30"}),
    ("category_breakdown", {"kind": "expense", "start_date": "2026-06-01", "end_date": "2026-06-30"}),
    ("monthly_trend", {"first_month": "2026-05", "last_month": "2026-06"}),
    ("budget_status", {"month": "2026-06"}),
    ("find_transactions", {}),
)


def build_alice(user) -> None:
    checking = add_account(user, "Checking", opening="1000.00")
    savings = add_account(user, "Savings", opening="200.00", kind=AccountType.SAVINGS)
    add_txn(user, checking, "Salary", "3000.00", desc="June salary")
    add_txn(user, checking, "Groceries", "300.00", desc="weekly shop")
    add_txn(user, checking, "Dining Out", "150.00", desc="pizza night")
    add_txn(user, checking, "Transport", "85.00", desc="bus pass")
    add_transfer(user, checking, savings, "500.00", desc="move to savings")
    create_category(user.id, "AliceSideHustle", FlowType.INCOME)
    for name, amount in (("Groceries", "200.00"), ("Transport", "100.00"), ("Dining Out", "300.00")):
        create_budget(user.id, JUNE_2026, category_of(user, name).id, Decimal(amount))


def build_bob(user) -> None:
    bank = add_account(user, "BobBank", opening="50.00")
    add_txn(user, bank, "Groceries", "12.34", desc="bob-only-snack")
    create_budget(user.id, JUNE_2026, category_of(user, "Groceries").id, Decimal("10.00"))
