"""Known 2025-2026 records for Alice and Bob, shared by the yearly report tests.

Needs no AI packages. Alice's report covers 2026:

* Income: two 3,000.00 salaries (January and June) = 6,000.00
* Expenses: groceries 300.00 (January) and 450.00 (June), and 25.50 in her own
  category "Fun | <b>Games</b>" (July) = 775.50; net 5,224.50; savings rate 87.1%
* 2025: a 2,000.00 salary and 500.00 of groceries, so expenses rose 55.1%
* June 2026 budgets: Groceries 400.00 (450.00 spent, over by 50.00), Transport 100.00
* Transfers in 2026: Checking -> Savings 500.00 and 250.00. A 99.00 transfer in
  December 2025 is outside the year.
* Balances today: Checking 6,875.50 and Savings 849.00, 7,724.50 in total

Bob has his own accounts, categories and amounts. The isolation tests check
for amounts only one of them has, matched as whole amounts (so "50.00" is not
found inside "450.00"), plus names that can't be confused with the app's own
wording. Generic names such as "Savings" are deliberately not used as markers:
"Savings rate" is in every report, so they would fail for the wrong reason, and
dropping them to make a test pass could hide a real leak.
"""
import re
from datetime import date
from decimal import Decimal

from app.models import AccountType, FlowType
from app.services.budget_service import create_budget
from app.services.category_service import create_category
from app.services.periods import Month

from .conftest import add_account, add_transfer, add_txn, category_of

YEAR = 2026
JUNE_2026 = Month(date(2026, 6, 1))
FUN_CATEGORY = "Fun | <b>Games</b>"

# What the facts table should show for Alice's 2026 report (en_US, USD).
ALICE_FACTS_2026 = {
    "Income": "$6,000.00",
    "Expenses": "$775.50",
    "Net (income minus expenses)": "$5,224.50",
    "Savings rate": "87.1%",
    "Transactions": "5",
    "Income in 2025": "$2,000.00",
    "Expenses in 2025": "$500.00",
    "Change in expenses from 2025": "+55.1%",
    "Highest spending month": "June 2026 ($450.00)",
    "Largest spending category": "Groceries ($750.00, 96.7% of expenses)",
    "Largest income source": "Salary ($6,000.00, 100.0% of income)",
    "Months with budgets": "1",
    "Budgeted in those months": "$500.00",
    "Spent in budgeted categories": "$450.00",
    "Budget lines over the limit": "1 of 2",
    "Transfers between your accounts": "2 ($750.00 in total)",
    "Balance of active accounts today": "$7,724.50",
}

BOB_ACCOUNT, BOB_SAVINGS, BOB_CATEGORY = "BobBank", "BobReserve", "BobOnlyCategory"
BOB_SALARY, BOB_GROCERIES, BOB_OWN_SPEND, BOB_TRANSFER = "4242.42", "13.37", "7.77", "31.41"
# A money amount, whole: not part of a longer number or a percentage.
_MONEY = re.compile(r"(?<![\d.,])\d{1,3}(?:,\d{3})*\.\d{2}(?![\d%])")

# Amounts that exist only in Alice's records, or in totals built from them.
ALICE_ONLY_AMOUNTS = frozenset({
    "6,000.00", "3,000.00", "2,000.00", "775.50", "5,224.50", "7,724.50", "750.00", "450.00", "300.00", "25.50",
})
# The same for Bob: his transactions and transfer, his expenses (21.14) and net
# (4,221.28) for 2026, and his balances today (BobBank 4,239.87, 4,271.28 in total).
BOB_ONLY_AMOUNTS = frozenset({
    "4,242.42", "13.37", "7.77", "31.41", "21.14", "4,221.28", "4,239.87", "4,271.28",
})
ALICE_ONLY_NAMES = (FUN_CATEGORY,)
BOB_ONLY_NAMES = (BOB_ACCOUNT, BOB_SAVINGS, BOB_CATEGORY)


def amounts_in(text: str) -> frozenset[str]:
    """Every money amount in `text`, without its currency symbol."""
    return frozenset(_MONEY.findall(text))


def alices_data_in(text: str) -> list[str]:
    """Anything of Alice's that appears in `text`: should be empty for Bob."""
    return sorted(amounts_in(text) & ALICE_ONLY_AMOUNTS) + [name for name in ALICE_ONLY_NAMES if name in text]


def bobs_data_in(text: str) -> list[str]:
    """Anything of Bob's that appears in `text`: should be empty for Alice."""
    return sorted(amounts_in(text) & BOB_ONLY_AMOUNTS) + [name for name in BOB_ONLY_NAMES if name in text]


def build_alice(user) -> None:
    checking = add_account(user, "Checking", opening="1000.00")
    savings = add_account(user, "Savings", kind=AccountType.SAVINGS)
    create_category(user.id, FUN_CATEGORY, FlowType.EXPENSE)
    add_txn(user, checking, "Salary", "2000.00", on=date(2025, 12, 1))
    add_txn(user, checking, "Groceries", "500.00", on=date(2025, 11, 10))
    add_transfer(user, checking, savings, "99.00", on=date(2025, 12, 15))
    add_txn(user, checking, "Salary", "3000.00", on=date(2026, 1, 5))
    add_txn(user, checking, "Salary", "3000.00", on=date(2026, 6, 5))
    add_txn(user, checking, "Groceries", "300.00", on=date(2026, 1, 12))
    add_txn(user, checking, "Groceries", "450.00", on=date(2026, 6, 12))
    add_txn(user, checking, FUN_CATEGORY, "25.50", on=date(2026, 7, 4))
    add_transfer(user, checking, savings, "500.00", on=date(2026, 3, 1))
    add_transfer(user, checking, savings, "250.00", on=date(2026, 9, 1))
    create_budget(user.id, JUNE_2026, category_of(user, "Groceries").id, Decimal("400.00"))
    create_budget(user.id, JUNE_2026, category_of(user, "Transport").id, Decimal("100.00"))


def build_bob(user) -> None:
    bank = add_account(user, BOB_ACCOUNT, opening="50.00")
    savings = add_account(user, BOB_SAVINGS, kind=AccountType.SAVINGS)
    create_category(user.id, BOB_CATEGORY, FlowType.EXPENSE)
    add_txn(user, bank, "Salary", BOB_SALARY, on=date(2026, 3, 3))
    add_txn(user, bank, "Groceries", BOB_GROCERIES, on=date(2026, 6, 2))
    add_txn(user, bank, BOB_CATEGORY, BOB_OWN_SPEND, on=date(2026, 6, 3))
    add_transfer(user, bank, savings, BOB_TRANSFER, on=date(2026, 4, 4))
    create_budget(user.id, JUNE_2026, category_of(user, "Groceries").id, Decimal("10.00"))
