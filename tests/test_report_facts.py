"""The yearly report's plain-code parts: the facts table, transfer totals, text
cleaning, flagging unverified amounts and assembling the Markdown.

None of this needs the AI packages, an API key or a network.
"""
from datetime import date
from decimal import Decimal

import pytest

from app.ai.report.facts import build_facts, facts_json, facts_markdown
from app.ai.report.text import MAX_BODY_CHARS, Report, clean_body
from app.ai.report.verify import UNVERIFIED, find_amounts, flag_unverified, known_amounts
from app.currency import format_money
from app.models import FlowType
from app.services import account_service, budget_service, transfer_service
from app.services.analytics_service import build_year_analytics, period_totals
from app.services.periods import Month

from .conftest import add_account, add_txn
from .report_data import (
    ALICE_FACTS_2026,
    FUN_CATEGORY,
    YEAR,
    alices_data_in,
    amounts_in,
    bobs_data_in,
    build_alice,
    build_bob,
)

D = Decimal
EN_US = "en_US"


@pytest.fixture
def finances(seeded_user, seeded_other):
    build_alice(seeded_user)
    build_bob(seeded_other)
    return seeded_user, seeded_other


def as_dict(facts) -> dict[str, str]:
    return {fact.label: fact.value for fact in facts.facts}


# ---- the facts table -----------------------------------------------------------------------------
def test_alices_facts_match_the_hand_worked_figures(finances):
    alice, _ = finances
    facts = build_facts(alice.id, YEAR)
    assert facts.year == YEAR and facts.has_activity
    assert as_dict(facts) == ALICE_FACTS_2026


def test_facts_match_the_services(finances):
    """Each figure is read through the existing services, never recomputed differently."""
    alice, _ = finances
    facts = as_dict(build_facts(alice.id, YEAR))
    year = build_year_analytics(alice.id, YEAR)
    previous = period_totals(alice.id, date(YEAR - 1, 1, 1), date(YEAR - 1, 12, 31))
    summaries = [budget_service.summarize(alice.id, Month(date(YEAR, m, 1))) for m in range(1, 13)]
    routes = transfer_service.transfer_totals(alice.id, date(YEAR, 1, 1), date(YEAR, 12, 31))
    _, balance = account_service.summarize_accounts(alice.id)

    assert facts["Income"] == format_money(year.totals.income)
    assert facts["Expenses"] == format_money(year.totals.expenses)
    assert facts["Net (income minus expenses)"] == format_money(year.totals.net)
    assert facts["Savings rate"] == f"{year.totals.savings_rate}%"
    assert facts["Transactions"] == str(year.totals.count)
    assert facts["Income in 2025"] == format_money(previous.income)
    assert facts["Expenses in 2025"] == format_money(previous.expenses)
    assert facts["Budgeted in those months"] == format_money(sum(s.total_budgeted for s in summaries))
    assert facts["Spent in budgeted categories"] == format_money(sum(s.total_spent for s in summaries))
    over = sum(s.over_count for s in summaries)
    lines = sum(len(s.lines) for s in summaries)
    assert facts["Budget lines over the limit"] == f"{over} of {lines}"
    transfers_total = sum((route.total for route in routes), D("0"))
    assert facts["Transfers between your accounts"] == (
        f"{sum(route.count for route in routes)} ({format_money(transfers_total)} in total)"
    )
    assert facts["Balance of active accounts today"] == format_money(balance)


def test_facts_never_include_another_users_data(finances):
    alice, bob = finances
    alice_text = facts_markdown(build_facts(alice.id, YEAR)) + facts_json(build_facts(alice.id, YEAR))
    bob_text = facts_markdown(build_facts(bob.id, YEAR)) + facts_json(build_facts(bob.id, YEAR))
    # Each user's own figures are there, so the checks below can't pass by finding nothing.
    assert {"6,000.00", "775.50", "5,224.50", "7,724.50"} <= amounts_in(alice_text)
    assert {"4,242.42", "21.14", "4,221.28", "4,271.28"} <= amounts_in(bob_text)
    assert bobs_data_in(alice_text) == []
    assert alices_data_in(bob_text) == []
    assert as_dict(build_facts(bob.id, YEAR))["Income"] == "$4,242.42"


def test_a_year_without_records_has_no_activity(finances):
    alice, _ = finances
    facts = build_facts(alice.id, 2019)
    values = as_dict(facts)
    assert facts.has_activity is False
    assert values["Income"] == "$0.00" and values["Transactions"] == "0"
    assert values["Savings rate"] == "Not available (no income)"
    assert values["Change in expenses from 2018"] == "Not available (no expenses in 2018)"
    assert values["Highest spending month"] == "None"
    assert values["Largest spending category"] == "None"
    assert values["Largest income source"] == "None"
    assert values["Budget lines over the limit"] == "0 of 0"
    assert values["Transfers between your accounts"] == "0 ($0.00 in total)"


def test_budgets_alone_count_as_activity(seeded_user):
    budget_service.create_budget(
        seeded_user.id, Month(date(YEAR, 3, 1)), _category_id(seeded_user, "Groceries"), D("50.00")
    )
    assert build_facts(seeded_user.id, YEAR).has_activity is True


def _category_id(user, name):
    from .conftest import category_of

    return category_of(user, name).id


def test_the_markdown_table_escapes_names(seeded_user):
    from app.services.category_service import create_category

    create_category(seeded_user.id, FUN_CATEGORY, FlowType.EXPENSE)
    account = add_account(seeded_user, "Checking", opening="10.00")
    add_txn(seeded_user, account, FUN_CATEGORY, "25.50", on=date(YEAR, 7, 4))
    table = facts_markdown(build_facts(seeded_user.id, YEAR))
    row = next(line for line in table.splitlines() if line.startswith("| Largest spending category"))
    # A pipe in a name must not start a new table cell.
    assert "Fun \\| <b>Games</b> ($25.50" in row
    assert row.count(" | ") == 1


def test_the_facts_for_the_model_are_json(finances):
    import json

    alice, _ = finances
    rows = json.loads(facts_json(build_facts(alice.id, YEAR)).split("\n", 1)[1])
    assert {"figure": "Income", "value": "$6,000.00"} in rows
    assert len(rows) == len(ALICE_FACTS_2026)


# ---- transfer totals (a new read-only service) ------------------------------------------------
def test_transfer_totals_group_by_route_within_the_dates(finances):
    alice, bob = finances
    routes = transfer_service.transfer_totals(alice.id, date(YEAR, 1, 1), date(YEAR, 12, 31))
    assert [(r.from_account, r.to_account, r.count, r.total) for r in routes] == [
        ("Checking", "Savings", 2, D("750.00"))
    ]
    assert transfer_service.transfer_totals(alice.id, date(2025, 1, 1), date(2025, 12, 31))[0].total == D("99.00")
    bob_routes = transfer_service.transfer_totals(bob.id, date(YEAR, 1, 1), date(YEAR, 12, 31))
    assert [(r.from_account, r.total) for r in bob_routes] == [("BobBank", D("31.41"))]


def test_transfer_totals_are_largest_first(seeded_user):
    a, b, c = (add_account(seeded_user, name) for name in ("A", "B", "C"))
    from .conftest import add_transfer

    add_transfer(seeded_user, a, b, "10.00", on=date(YEAR, 1, 1))
    add_transfer(seeded_user, b, c, "90.00", on=date(YEAR, 1, 2))
    routes = transfer_service.transfer_totals(seeded_user.id, date(YEAR, 1, 1), date(YEAR, 12, 31))
    assert [(r.from_account, r.to_account) for r in routes] == [("B", "C"), ("A", "B")]


# ---- cleaning the model's text -----------------------------------------------------------------
def test_clean_body_removes_invisible_and_control_characters():
    text = "## Findings\r\n- Spend‮ reversed​ here\x07\x00 ok\tdone"
    assert clean_body(text) == "## Findings\n- Spend reversed here ok\tdone"


def test_clean_body_demotes_top_level_headings():
    assert clean_body("# Report\n## Executive summary\n#Not a heading") == (
        "## Report\n## Executive summary\n#Not a heading"
    )


def test_clean_body_caps_the_length():
    cleaned = clean_body("x" * (MAX_BODY_CHARS + 500))
    assert len(cleaned) < MAX_BODY_CHARS + 200
    assert cleaned.endswith("_(The rest of the AI's text was cut off because it was too long.)_")


@pytest.mark.parametrize("value", [None, 42, ""])
def test_clean_body_of_nothing_is_empty(value):
    assert clean_body(value) == ""


# ---- unverified amounts --------------------------------------------------------------------------
def test_find_amounts_reads_money_with_two_decimals_only():
    text = "Spent $1,234.50 and -$40.00, saved 12.5% (or 25.00%), in 2026 on 2026-06-15, 3 times, 7.25."
    assert [value for _, value in find_amounts(text, EN_US)] == [D("1234.50"), D("40.00"), D("7.25")]


def test_find_amounts_follows_the_locale():
    assert [value for _, value in find_amounts("Es waren 1.234,50 € und 3,00 €.", "de_DE")] == [
        D("1234.50"),
        D("3.00"),
    ]


def test_known_amounts_come_from_the_facts_and_tool_results():
    known = known_amounts(["| Income | $6,000.00 |", "Groceries: $750.00 (96.7%)"], EN_US)
    assert known == frozenset({D("6000.00"), D("750.00")})


def test_amounts_not_in_the_facts_or_tool_results_are_flagged():
    known = frozenset({D("6000.00"), D("40.00")})
    text = "Income was $6,000.00. You could save $9,999.99 a year, or -$40.00 less, plus $1.50."
    flagged, unverified = flag_unverified(text, known, EN_US, "$")
    assert flagged == (
        f"Income was $6,000.00. You could save $9,999.99 {UNVERIFIED} a year, or -$40.00 less, "
        f"plus $1.50 {UNVERIFIED}."
    )
    assert unverified == ("$9,999.99", "$1.50")


def test_flagging_keeps_a_trailing_currency_symbol_with_its_amount():
    flagged, unverified = flag_unverified("Es fehlen 12,34 € im Mai.", frozenset(), "de_DE", "€")
    assert flagged == f"Es fehlen 12,34 € {UNVERIFIED} im Mai."
    assert unverified == ("12,34 €",)


def test_nothing_is_flagged_when_every_amount_is_known():
    text = "Income $6,000.00."
    assert flag_unverified(text, frozenset({D("6000.00")}), EN_US, "$") == (text, ())


# ---- the assembled Markdown ---------------------------------------------------------------------
def _report(**changes) -> Report:
    from app.ai.report.facts import Fact

    values = {
        "year": YEAR,
        "facts": (Fact("Income", "$6,000.00"), Fact("Largest spending category", "A | B")),
        "body": "## Executive summary\nAll good.",
        "unverified": (),
        "incomplete": None,
        "written_on": date(2026, 12, 2),
    }
    return Report(**{**values, **changes})


def test_a_finished_report_has_the_title_facts_and_body(app):
    markdown = _report().markdown
    assert markdown.startswith("# Yearly financial report: 2026\n")
    assert "Written by AI on 2 December 2026" in markdown
    assert "## Key figures for 2026" in markdown
    assert "| Income | $6,000.00 |" in markdown
    assert markdown.rstrip().endswith("## Executive summary\nAll good.")
    assert "Report incomplete" not in markdown


def test_an_incomplete_report_says_so_before_anything_else(app):
    markdown = _report(incomplete="The AI ran out of time.").markdown
    lines = markdown.splitlines()
    assert lines[0] == "# Yearly financial report: 2026 (incomplete)"
    assert lines[2] == "> **Report incomplete.** The AI ran out of time."


def test_an_incomplete_report_without_text_still_has_the_facts(app):
    markdown = _report(incomplete="Stopped.", body="").markdown
    assert "| Income | $6,000.00 |" in markdown
    assert "The AI was stopped before it wrote its findings." in markdown


def test_unverified_amounts_are_explained(app):
    markdown = _report(unverified=("$9,999.99",)).markdown
    assert '1 amount in the AI\'s text couldn\'t be matched to your records and is marked "(unverified)".' in markdown
    two = _report(unverified=("$1.00", "$2.00")).markdown
    assert "2 amounts in the AI's text couldn't be matched to your records and are marked" in two
