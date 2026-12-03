"""Read-only tools for the yearly report's analysts.

Rules every tool follows (as in app/ai/tools.py):
* It takes NO user id and NO year. Both are fixed by build_tools() on the
  server when the job starts, so the model cannot choose whose data, or which
  year, it reads.
* It only calls existing read functions in app.services: no SQL and no writes.
* Each call opens its own app context, so it gets its own database session.
  Jobs run in a background thread (there is no request or current_user), and a
  session must never be shared between threads.
* Everything a tool returns is recorded in the run's ToolLog, so the finished
  report can check that the amounts it quotes came from a tool.

Imported only when a report is written (it needs LangChain).
"""
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Annotated, Literal

from flask import Flask
from langchain_core.tools import BaseTool, StructuredTool
from pydantic import Field

from app.currency import format_money
from app.models import FlowType
from app.services import account_service, budget_service, transfer_service
from app.services.analytics_service import (
    Scope,
    build_year_analytics,
    category_totals,
    pct_change,
    period_totals,
)
from app.services.periods import Month

ZERO = Decimal("0.00")
Kind = Literal["expense", "income"]


class ToolLog:
    """Every tool result of one run, in order. Safe to use from several threads."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._outputs: tuple[str, ...] = ()

    @property
    def outputs(self) -> tuple[str, ...]:
        return self._outputs

    def add(self, text: str) -> None:
        with self._lock:
            self._outputs = (*self._outputs, text)


@dataclass(frozen=True)
class ReportTools:
    """The tools for each analyst. The report writer gets none of these."""

    trends: tuple[BaseTool, ...]
    budgets: tuple[BaseTool, ...]
    accounts: tuple[BaseTool, ...]


def _year_dates(year: int) -> tuple[date, date]:
    return date(year, 1, 1), date(year, 12, 31)


def _rate(value: Decimal | None) -> str:
    return "not available (no income)" if value is None else f"{value}%"


def _change(value: Decimal | None) -> str:
    if value is None:
        return "not comparable (nothing the year before)"
    return f"+{value}%" if value > 0 else f"{value}%"


# ---- what each tool reads (call inside an app context) -------------------------------------
def year_overview_text(user_id: int, year: int) -> str:
    analytics = build_year_analytics(user_id, year)
    totals = analytics.totals
    previous = period_totals(user_id, *_year_dates(year - 1))
    busiest = analytics.busiest_spending_month
    lines = [
        f"{year}: income {format_money(totals.income)}, expenses {format_money(totals.expenses)}, "
        f"net {format_money(totals.net)}, savings rate {_rate(totals.savings_rate)}, "
        f"{totals.count} transactions.",
        f"{year - 1}: income {format_money(previous.income)}, expenses {format_money(previous.expenses)}, "
        f"net {format_money(previous.net)}.",
        f"Change from {year - 1}: income {_change(pct_change(totals.income, previous.income))}, "
        f"expenses {_change(pct_change(totals.expenses, previous.expenses))}.",
        f"Highest spending month: {busiest.month.label} ({format_money(busiest.expenses)})."
        if busiest else "No spending was recorded.",
        "Transfers between the user's own accounts are not counted as income or expenses.",
    ]
    return "\n".join(lines)


def monthly_trend_text(user_id: int, year: int) -> str:
    rows = build_year_analytics(user_id, year).rows
    lines = [
        f"- {row.totals.month.label}: not started yet"
        if row.pending
        else f"- {row.totals.month.label}: income {format_money(row.totals.income)}, "
        f"expenses {format_money(row.totals.expenses)}, net {format_money(row.totals.net)}"
        for row in rows
    ]
    return "\n".join([f"Month by month in {year}:", *lines])


def category_breakdown_text(user_id: int, year: int, kind: Kind) -> str:
    items = category_totals(user_id, FlowType(kind), *_year_dates(year))
    if not items:
        return f"No {kind} transactions in {year}."
    total = sum((item.total for item in items), ZERO)
    lines = [f"- {item.name}: {format_money(item.total)} ({item.share}%)" for item in items]
    return "\n".join([f"{kind.capitalize()} by category in {year} (total {format_money(total)}):", *lines])


def budgets_by_month_text(user_id: int, year: int) -> str:
    lines = []
    for number in range(1, 13):
        summary = budget_service.summarize(user_id, Month(date(year, number, 1)))
        if not summary.lines:
            continue
        over = [line for line in summary.lines if line.over_by > 0]
        over_text = ", ".join(f"{line.category.name} over by {format_money(line.over_by)}" for line in over)
        lines.append(
            f"- {summary.month.label}: {format_money(summary.total_spent)} spent of "
            f"{format_money(summary.total_budgeted)} budgeted across {len(summary.lines)} budgets; "
            f"{summary.over_count} over the limit{f' ({over_text})' if over_text else ''}, "
            f"{summary.warning_count} close to it; spending without a budget "
            f"{format_money(summary.unbudgeted_total)}."
        )
    if not lines:
        return f"No budgets were set in {year}."
    return "\n".join([f"Budgets in {year}, by month (months without budgets are left out):", *lines])


def account_activity_text(user_id: int, year: int) -> str:
    start, end = _year_dates(year)
    summaries, total = account_service.summarize_accounts(user_id, include_archived=True)
    routes = transfer_service.transfer_totals(user_id, start, end)
    lines = []
    for summary in summaries:
        account = summary.account
        flows = period_totals(user_id, start, end, Scope(account_id=account.id))
        sent = sum((r.total for r in routes if r.from_account == account.name), ZERO)
        received = sum((r.total for r in routes if r.to_account == account.name), ZERO)
        archived = ", archived" if account.is_archived else ""
        lines.append(
            f"- {account.name} ({account.account_type.value.replace('_', ' ')}{archived}): "
            f"in {year} income {format_money(flows.income)}, expenses {format_money(flows.expenses)}, "
            f"transfers out {format_money(sent)}, transfers in {format_money(received)}; "
            f"balance today {format_money(summary.balance)}"
        )
    if not lines:
        return "The user has no accounts."
    header = f"Accounts (total balance of active accounts today {format_money(total)}):"
    return "\n".join([header, *lines])


def transfers_summary_text(user_id: int, year: int) -> str:
    routes = transfer_service.transfer_totals(user_id, *_year_dates(year))
    if not routes:
        return f"No transfers between the user's accounts in {year}."
    count = sum(route.count for route in routes)
    total = sum((route.total for route in routes), ZERO)
    lines = [
        f"- {route.from_account} to {route.to_account}: {route.count} "
        f"transfer{'' if route.count == 1 else 's'}, {format_money(route.total)}"
        for route in routes
    ]
    header = (
        f"Transfers between the user's own accounts in {year} ({count} "
        f"transfer{'' if count == 1 else 's'}, {format_money(total)} in total), largest first:"
    )
    return "\n".join([header, *lines])


# ---- the tools ---------------------------------------------------------------------------------
def build_tools(app: Flask, user_id: int, year: int, log: ToolLog) -> ReportTools:
    """The analysts' tools, bound to this user and year on the server."""

    def run(read: Callable[[], str]) -> str:
        with app.app_context():  # its own session, released when the call ends
            text = read()
        log.add(text)
        return text

    def year_overview() -> str:
        """The year's income, expenses, net and savings rate, compared with the year
        before, and the month with the most spending."""
        return run(lambda: year_overview_text(user_id, year))

    def monthly_trend() -> str:
        """Income, expenses and net for each month of the year."""
        return run(lambda: monthly_trend_text(user_id, year))

    def category_breakdown(
        kind: Annotated[Kind, Field(description="'expense' for spending, 'income' for money coming in.")],
    ) -> str:
        """Totals per category for the year, largest first, with each one's share."""
        return run(lambda: category_breakdown_text(user_id, year, kind))

    def budgets_by_month() -> str:
        """For each month with budgets: spent against budgeted, which budgets went over
        and by how much, and spending in categories without a budget."""
        return run(lambda: budgets_by_month_text(user_id, year))

    def account_activity() -> str:
        """Each account's income, expenses and transfers in the year, and its balance today."""
        return run(lambda: account_activity_text(user_id, year))

    def transfers_summary() -> str:
        """Money moved between the user's own accounts in the year, per route."""
        return run(lambda: transfers_summary_text(user_id, year))

    def tools(*funcs) -> tuple[BaseTool, ...]:
        return tuple(StructuredTool.from_function(func) for func in funcs)

    return ReportTools(
        trends=tools(year_overview, monthly_trend, category_breakdown),
        budgets=tools(budgets_by_month),
        accounts=tools(account_activity, transfers_summary),
    )
