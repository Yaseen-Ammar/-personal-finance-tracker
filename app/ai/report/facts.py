"""The key figures for one year, built by plain code from the existing services.

The model is given these figures and told to use them; the app shows them in a
table beside the AI's text, so every number in that table comes from the
user's own records. No AI packages are imported here.
"""
import json
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from app.currency import format_money
from app.services import account_service, budget_service, transfer_service
from app.services.analytics_service import (
    CategorySpend,
    PeriodTotals,
    build_year_analytics,
    pct_change,
    period_totals,
)
from app.services.periods import Month

ZERO = Decimal("0.00")
MONTHS_IN_YEAR = 12


@dataclass(frozen=True)
class Fact:
    label: str
    value: str


@dataclass(frozen=True)
class YearFacts:
    year: int
    facts: tuple[Fact, ...]
    has_activity: bool  # any transaction, budget or transfer in the year


@dataclass(frozen=True)
class _Budgets:
    months: int
    budgeted: Decimal
    spent: Decimal
    over: int
    lines: int


def _budgets(user_id: int, year: int) -> _Budgets:
    summaries = [
        budget_service.summarize(user_id, Month(date(year, number, 1)))
        for number in range(1, MONTHS_IN_YEAR + 1)
    ]
    with_budgets = [summary for summary in summaries if summary.lines]
    return _Budgets(
        months=len(with_budgets),
        budgeted=sum((s.total_budgeted for s in with_budgets), ZERO),
        spent=sum((s.total_spent for s in with_budgets), ZERO),
        over=sum(s.over_count for s in with_budgets),
        lines=sum(len(s.lines) for s in with_budgets),
    )


def _percent(value: Decimal | None, missing: str) -> str:
    return missing if value is None else f"{value}%"


def _change(value: Decimal | None, missing: str) -> str:
    if value is None:
        return missing
    return f"+{value}%" if value > 0 else f"{value}%"


def _largest(items: list[CategorySpend], of_what: str) -> str:
    if not items:
        return "None"
    top = items[0]
    return f"{top.name} ({format_money(top.total)}, {top.share}% of {of_what})"


def _savings_rate(totals: PeriodTotals) -> str:
    return _percent(totals.savings_rate, "Not available (no income)")


def build_facts(user_id: int, year: int, today: date | None = None) -> YearFacts:
    """The year's key figures for `user_id`, read only through the services."""
    analytics = build_year_analytics(user_id, year, today=today)
    totals = analytics.totals
    previous = period_totals(user_id, date(year - 1, 1, 1), date(year - 1, 12, 31))
    budgets = _budgets(user_id, year)
    routes = transfer_service.transfer_totals(user_id, date(year, 1, 1), date(year, 12, 31))
    transfer_count = sum(route.count for route in routes)
    transfer_total = sum((route.total for route in routes), ZERO)
    _, balance = account_service.summarize_accounts(user_id)
    busiest = analytics.busiest_spending_month
    prior = year - 1

    facts = (
        Fact("Income", format_money(totals.income)),
        Fact("Expenses", format_money(totals.expenses)),
        Fact("Net (income minus expenses)", format_money(totals.net)),
        Fact("Savings rate", _savings_rate(totals)),
        Fact("Transactions", str(totals.count)),
        Fact(f"Income in {prior}", format_money(previous.income)),
        Fact(f"Expenses in {prior}", format_money(previous.expenses)),
        Fact(
            f"Change in expenses from {prior}",
            _change(pct_change(totals.expenses, previous.expenses), f"Not available (no expenses in {prior})"),
        ),
        Fact(
            "Highest spending month",
            f"{busiest.month.label} ({format_money(busiest.expenses)})" if busiest else "None",
        ),
        Fact("Largest spending category", _largest(analytics.spending, "expenses")),
        Fact("Largest income source", _largest(analytics.income_sources, "income")),
        Fact("Months with budgets", str(budgets.months)),
        Fact("Budgeted in those months", format_money(budgets.budgeted)),
        Fact("Spent in budgeted categories", format_money(budgets.spent)),
        Fact("Budget lines over the limit", f"{budgets.over} of {budgets.lines}"),
        Fact("Transfers between your accounts", f"{transfer_count} ({format_money(transfer_total)} in total)"),
        Fact("Balance of active accounts today", format_money(balance)),
    )
    has_activity = totals.count > 0 or budgets.lines > 0 or transfer_count > 0
    return YearFacts(year=year, facts=facts, has_activity=has_activity)


def _cell(text: str) -> str:
    """A Markdown table cell: a pipe in a name must not start a new cell."""
    return " ".join(text.split()).replace("\\", "\\\\").replace("|", "\\|")


def facts_markdown(facts: YearFacts) -> str:
    rows = [f"| {_cell(fact.label)} | {_cell(fact.value)} |" for fact in facts.facts]
    return "\n".join(["| Figure | Value |", "| --- | --- |", *rows])


def facts_json(facts: YearFacts) -> str:
    """The figures for the model, as JSON so a name can never break out of its field."""
    rows = [{"figure": fact.label, "value": fact.value} for fact in facts.facts]
    return f"Key figures for {facts.year}, from the user's records (JSON):\n" + json.dumps(
        rows, ensure_ascii=False
    )
