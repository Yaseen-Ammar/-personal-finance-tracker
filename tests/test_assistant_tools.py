"""Assistant tools: exact output, read-only, and always scoped to the signed-in user."""
import json
import re
from contextlib import contextmanager
from pathlib import Path

import pytest

pytest.importorskip("langchain")

from flask_login import login_user  # noqa: E402
from sqlalchemy import func, select  # noqa: E402

from app.ai import tools as ai_tools  # noqa: E402
from app.extensions import db  # noqa: E402
from app.models import Account, Budget, Category, FlowType, Transaction, Transfer, User  # noqa: E402

from .assistant_data import ALICE_SECRETS, ALL_TOOL_CALLS, BOB_SECRETS, build_alice, build_bob  # noqa: E402

TOOLS = {t.name: t for t in ai_tools.TOOLS}
AI_PACKAGE = Path(__file__).resolve().parent.parent / "app" / "ai"


@pytest.fixture
def finances(seeded_user, seeded_other):
    build_alice(seeded_user)
    build_bob(seeded_other)
    return seeded_user, seeded_other


@pytest.fixture
def alice(finances):
    return finances[0]


@pytest.fixture
def bob(finances):
    return finances[1]


@pytest.fixture
def run(app):
    """run(user, tool_name, **args): call a tool as `user` inside a request."""

    def _run(user, name, **args):
        with app.test_request_context():
            login_user(user)
            return TOOLS[name].invoke(args)

    return _run


# ---- the tool set ------------------------------------------------------------------------------
def test_exactly_the_read_only_tools_are_offered():
    assert set(TOOLS) == {name for name, _ in ALL_TOOL_CALLS}


@pytest.mark.parametrize("name", sorted(name for name, _ in ALL_TOOL_CALLS))
def test_no_tool_lets_the_model_pass_a_user_id(name):
    tool = TOOLS[name]
    assert not any("user" in arg.lower() for arg in tool.args)
    schema = json.dumps(tool.tool_call_schema.model_json_schema()).lower()
    assert "user_id" not in schema and '"user' not in schema


def test_every_tool_has_a_description_for_the_model():
    for tool in TOOLS.values():
        assert len(tool.description) > 30, tool.name


# ---- exact output for Alice ------------------------------------------------------------------
def test_list_accounts(run, alice):
    assert run(alice, "list_accounts") == (
        "Active accounts, highest balance first (total $3,665.00):\n"
        "- Checking (checking): $2,965.00\n"
        "- Savings (savings): $700.00"
    )


def test_list_accounts_when_there_are_none(run, seeded_user):
    assert run(seeded_user, "list_accounts") == "There are no active accounts."


def test_list_categories(run, alice):
    assert run(alice, "list_categories") == (
        "Expense categories: Dining Out, Education, Entertainment, Groceries, Health, "
        "Other Expense, Rent & Housing, Shopping, Transport, Utilities\n"
        "Income categories: Freelance, Gifts, Investments, Other Income, Salary, AliceSideHustle"
    )


def test_period_summary(run, alice):
    assert run(alice, "period_summary", start_date="2026-06-01", end_date="2026-06-30") == (
        "From 2026-06-01 to 2026-06-30: income $3,000.00, expenses $535.00, net $2,465.00, "
        "savings rate 82.2%, 4 transactions. "
        "Transfers between accounts are not counted as income or expenses."
    )


def test_period_summary_without_income(run, bob):
    assert run(bob, "period_summary", start_date="2026-06-01", end_date="2026-06-30") == (
        "From 2026-06-01 to 2026-06-30: income $0.00, expenses $12.34, net -$12.34, "
        "savings rate not available (no income), 1 transaction. "
        "Transfers between accounts are not counted as income or expenses."
    )


def test_category_breakdown_expenses(run, alice):
    out = run(alice, "category_breakdown", kind="expense", start_date="2026-06-01", end_date="2026-06-30")
    assert out == (
        "Expense by category from 2026-06-01 to 2026-06-30 (total $535.00):\n"
        "- Groceries: $300.00 (56.1%)\n"
        "- Dining Out: $150.00 (28.0%)\n"
        "- Transport: $85.00 (15.9%)"
    )


def test_category_breakdown_income(run, alice):
    out = run(alice, "category_breakdown", kind="income", start_date="2026-06-01", end_date="2026-06-30")
    assert out == (
        "Income by category from 2026-06-01 to 2026-06-30 (total $3,000.00):\n"
        "- Salary: $3,000.00 (100.0%)"
    )


def test_category_breakdown_with_no_activity(run, alice):
    out = run(alice, "category_breakdown", kind="expense", start_date="2026-07-01", end_date="2026-07-31")
    assert out == "No expense transactions from 2026-07-01 to 2026-07-31."


def test_monthly_trend(run, alice):
    assert run(alice, "monthly_trend", first_month="2026-05", last_month="2026-06") == (
        "Monthly totals:\n"
        "- May 2026: income $0.00, expenses $0.00, net $0.00\n"
        "- June 2026: income $3,000.00, expenses $535.00, net $2,465.00"
    )


def test_budget_status_most_at_risk_first(run, alice):
    assert run(alice, "budget_status", month="2026-06") == (
        "Budgets for June 2026: $535.00 spent of $600.00 budgeted, $65.00 remaining. "
        "1 over budget, 1 close to the limit.\n"
        "- Groceries: $300.00 of $200.00 (150.0%), over budget by $100.00\n"
        "- Transport: $85.00 of $100.00 (85.0%), close to the limit, $15.00 left\n"
        "- Dining Out: $150.00 of $300.00 (50.0%), $150.00 left"
    )


def test_budget_status_lists_spending_without_a_budget(run, alice):
    from .conftest import add_txn

    checking = db.session.execute(select(Account).where(Account.name == "Checking")).scalar_one()
    add_txn(alice, checking, "Health", "20.00", desc="pharmacy")
    out = run(alice, "budget_status", month="2026-06")
    assert out.endswith("\nSpending without a budget: Health $20.00")


def test_budget_status_with_no_budgets(run, alice):
    assert run(alice, "budget_status", month="2026-07") == "No budgets are set for July 2026."


def test_find_transactions_newest_first(run, alice):
    assert run(alice, "find_transactions") == (
        "4 transactions found, newest first:\n"
        "- 2026-06-15 | Transport | Checking | -$85.00 | bus pass\n"
        "- 2026-06-15 | Dining Out | Checking | -$150.00 | pizza night\n"
        "- 2026-06-15 | Groceries | Checking | -$300.00 | weekly shop\n"
        "- 2026-06-15 | Salary | Checking | +$3,000.00 | June salary"
    )


def test_find_transactions_filters(run, alice):
    assert run(alice, "find_transactions", text="PIZZA").startswith("1 transaction found")
    assert "weekly shop" in run(alice, "find_transactions", category="groceries")
    assert "June salary" in run(alice, "find_transactions", kind="income")
    assert "June salary" not in run(alice, "find_transactions", kind="expense")
    assert run(alice, "find_transactions", account="Savings") == "No transactions match."
    assert run(alice, "find_transactions", start_date="2026-07-01") == "No transactions match."


def test_find_transactions_asks_which_kind_when_a_category_name_is_ambiguous(run, alice):
    from app.services.category_service import create_category

    create_category(alice.id, "Groceries", FlowType.INCOME)  # same name, other kind: allowed
    assert run(alice, "find_transactions", category="Groceries") == (
        "Error: 'Groceries' is both an expense and an income category. Pass kind to choose one."
    )
    assert "weekly shop" in run(alice, "find_transactions", category="Groceries", kind="expense")


def test_find_transactions_caps_the_number_of_rows(run, alice, monkeypatch):
    monkeypatch.setattr(ai_tools, "MAX_RESULTS", 2)
    out = run(alice, "find_transactions")
    assert out.startswith("4 transactions found, showing the newest 2:\n")
    assert out.count("\n- ") == 2


# ---- bad input comes back as a message for the model, never a crash ---------------------------
@pytest.mark.parametrize(
    "name, args, expected",
    [
        ("period_summary", {"start_date": "June", "end_date": "2026-06-30"},
         "Error: start_date must be a date in YYYY-MM-DD format."),
        ("period_summary", {"start_date": "2026-06-30", "end_date": "2026-06-01"},
         "Error: start_date must be on or before end_date."),
        ("period_summary", {"start_date": "1999-12-31", "end_date": "2026-06-01"},
         "Error: start_date must be between 2000-01-01 and "),
        ("budget_status", {"month": "June"},
         "Error: month must be a month in YYYY-MM format, for example 2026-06."),
        ("monthly_trend", {"first_month": "2026-06", "last_month": "2026-05"},
         "Error: first_month must be on or before last_month."),
        ("monthly_trend", {"first_month": "2024-01", "last_month": "2026-06"},
         "Error: Please ask for at most 24 months at a time."),
        ("find_transactions", {"start_date": "2026-06-30", "end_date": "2026-06-01"},
         "Error: start_date must be on or before end_date."),
        ("find_transactions", {"start_date": "soon"},
         "Error: start_date must be a date in YYYY-MM-DD format."),
        ("find_transactions", {"category": "Nope"},
         "Error: There is no category named 'Nope'. Use list_categories to see the names."),
        ("find_transactions", {"account": "Nope"},
         "Error: There is no account named 'Nope'. Use list_accounts to see the names."),
    ],
)
def test_invalid_arguments_return_an_error_message(run, alice, name, args, expected):
    assert run(alice, name, **args).startswith(expected)


# ---- isolation: Alice vs Bob -------------------------------------------------------------------
@pytest.mark.parametrize("name, args", ALL_TOOL_CALLS)
def test_bob_never_sees_alices_data(run, bob, name, args):
    out = run(bob, name, **args)
    for secret in ALICE_SECRETS:
        assert secret not in out, (name, secret)


@pytest.mark.parametrize("name, args", ALL_TOOL_CALLS)
def test_alice_never_sees_bobs_data(run, alice, name, args):
    out = run(alice, name, **args)
    for secret in BOB_SECRETS:
        assert secret not in out, (name, secret)


def test_bob_sees_his_own_data(run, bob):
    assert run(bob, "list_accounts") == (
        "Active accounts, highest balance first (total $37.66):\n- BobBank (checking): $37.66"
    )
    assert "bob-only-snack" in run(bob, "find_transactions")
    assert "Groceries: $12.34 of $10.00 (123.4%), over budget by $2.34" in run(bob, "budget_status", month="2026-06")


def test_a_smuggled_user_id_is_ignored(run, alice, bob):
    out = run(bob, "find_transactions", user_id=alice.id)
    assert "bob-only-snack" in out and "weekly shop" not in out
    out = run(bob, "list_accounts", user_id=alice.id)
    assert "BobBank" in out and "Checking" not in out


@pytest.mark.parametrize("name, args", ALL_TOOL_CALLS)
def test_tools_refuse_to_run_without_a_signed_in_user(app, finances, name, args):
    with app.test_request_context(), pytest.raises(PermissionError):
        TOOLS[name].invoke(args)


# ---- read-only ---------------------------------------------------------------------------------
def _row_counts() -> dict:
    return {
        model.__name__: db.session.execute(select(func.count()).select_from(model)).scalar_one()
        for model in (Account, Budget, Category, Transaction, Transfer, User)
    }


def test_tools_never_change_data(run, alice, bob):
    before = _row_counts()
    for user in (alice, bob):
        for name, args in ALL_TOOL_CALLS:
            run(user, name, **args)
    db.session.expire_all()
    assert _row_counts() == before
    assert not db.session.new and not db.session.dirty and not db.session.deleted


def test_ai_package_uses_services_not_raw_sql():
    forbidden = (r"db\.session", r"\bselect\(", r"\btext\(", r"\.execute\(", r"sqlalchemy", r"\bcommit\(")
    for path in AI_PACKAGE.glob("*.py"):
        source = path.read_text(encoding="utf-8")
        for pattern in forbidden:
            assert not re.search(pattern, source), (path.name, pattern)


def test_tools_import_no_write_operations():
    source = (AI_PACKAGE / "tools.py").read_text(encoding="utf-8")
    writes = re.findall(r"\b(create_\w+|update_\w+|delete_\w+|archive_\w+|restore_\w+|copy_\w+|seed_\w+)", source)
    assert writes == []
