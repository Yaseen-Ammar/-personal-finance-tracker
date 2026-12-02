"""Read-only tools the assistant's model can call.

Rules every tool follows:
* It takes NO user id. The user is always the signed-in user, read from
  `current_user` on the server, so the model cannot choose whose data it sees.
* It only calls existing read functions in app.services: no SQL here, and no
  writes of any kind.
* Money stays Decimal and is formatted with the app's currency helper.

Bad arguments raise ToolInputError. LangChain hands its message back to the
model ("Error: ...") so it can correct itself, instead of failing the request.
"""
import re
from datetime import date
from decimal import Decimal
from typing import Annotated, Literal

from flask_login import current_user
from langchain_core.tools import StructuredTool, ToolException
from pydantic import Field

from app.currency import format_money
from app.models import FlowType
from app.services import (
    account_service,
    analytics_service,
    budget_service,
    category_service,
    transaction_service,
)
from app.services.budget_service import BudgetLine, BudgetSummary, Status
from app.services.periods import Month, max_year, months_between, parse_month
from app.services.validation import MIN_DATE

MAX_RESULTS = 20
MAX_TREND_MONTHS = 24
ZERO = Decimal("0.00")
_MONTH_PATTERN = re.compile(r"\A(\d{4})-(\d{2})\Z", re.ASCII)

DateArg = Annotated[str, Field(description="A date in YYYY-MM-DD format.")]
MonthArg = Annotated[str, Field(description="A calendar month in YYYY-MM format.")]
Kind = Literal["expense", "income"]


class ToolInputError(ToolException):
    """The model passed a bad argument. The message is returned to the model."""


def _current_user_id() -> int:
    """The signed-in user's id. Never taken from the model's arguments."""
    if not current_user.is_authenticated:
        raise PermissionError("The assistant's tools need a signed-in user.")
    return current_user.id


# ---- argument parsing ----------------------------------------------------------------------------
def _parse_date(value: str, name: str) -> date:
    try:
        parsed = date.fromisoformat(value.strip())
    except (AttributeError, ValueError):
        raise ToolInputError(f"{name} must be a date in YYYY-MM-DD format.") from None
    latest = date(max_year(), 12, 31)
    if not MIN_DATE <= parsed <= latest:
        raise ToolInputError(f"{name} must be between {MIN_DATE.isoformat()} and {latest.isoformat()}.")
    return parsed


def _date_range(start_date: str, end_date: str) -> tuple[date, date]:
    start, end = _parse_date(start_date, "start_date"), _parse_date(end_date, "end_date")
    if start > end:
        raise ToolInputError("start_date must be on or before end_date.")
    return start, end


def _optional_date_range(start_date: str | None, end_date: str | None) -> tuple[date | None, date | None]:
    if start_date and end_date:
        return _date_range(start_date, end_date)
    return (
        _parse_date(start_date, "start_date") if start_date else None,
        _parse_date(end_date, "end_date") if end_date else None,
    )


def _parse_month(value: str, name: str) -> Month:
    match = _MONTH_PATTERN.match((value or "").strip())
    if match:
        month, valid = parse_month(match.group(1), match.group(2))
        if valid:
            return month
    raise ToolInputError(f"{name} must be a month in YYYY-MM format, for example 2026-06.")


def _category_id(user_id: int, name: str, kind: Kind | None) -> int:
    wanted = name.strip().casefold()
    matches = [
        row.category
        for row in category_service.list_categories(user_id)
        if row.category.name.casefold() == wanted and (kind is None or row.category.type.value == kind)
    ]
    if not matches:
        raise ToolInputError(f"There is no category named '{name}'. Use list_categories to see the names.")
    if len(matches) > 1:
        raise ToolInputError(f"'{name}' is both an expense and an income category. Pass kind to choose one.")
    return matches[0].id


def _account_id(user_id: int, name: str) -> int:
    wanted = name.strip().casefold()
    for account in account_service.list_accounts(user_id, include_archived=True):
        if account.name.casefold() == wanted:
            return account.id
    raise ToolInputError(f"There is no account named '{name}'. Use list_accounts to see the names.")


# ---- tools ---------------------------------------------------------------------------------------
def list_accounts() -> str:
    """List the user's active accounts with their current balances, highest balance
    first, and the total across them. Use it for balance and net-worth questions."""
    summaries, total = account_service.summarize_accounts(_current_user_id())
    if not summaries:
        return "There are no active accounts."
    ranked = sorted(summaries, key=lambda s: s.balance, reverse=True)
    lines = [
        f"- {s.account.name} ({s.account.account_type.value.replace('_', ' ')}): {format_money(s.balance)}"
        for s in ranked
    ]
    return "\n".join([f"Active accounts, highest balance first (total {format_money(total)}):", *lines])


def list_categories() -> str:
    """List the names of the user's expense and income categories. Use it to find
    the exact category name before filtering transactions by category."""
    rows = category_service.list_categories(_current_user_id())
    lines = []
    for flow, label in ((FlowType.EXPENSE, "Expense"), (FlowType.INCOME, "Income")):
        names = [row.category.name for row in rows if row.category.type is flow]
        lines.append(f"{label} categories: {', '.join(names) if names else 'none'}")
    return "\n".join(lines)


def period_summary(start_date: DateArg, end_date: DateArg) -> str:
    """Total income, total expenses, net (income minus expenses) and savings rate
    between two dates, inclusive. Transfers between accounts are not counted."""
    user_id = _current_user_id()
    start, end = _date_range(start_date, end_date)
    totals = analytics_service.period_totals(user_id, start, end)
    rate = f"{totals.savings_rate}%" if totals.savings_rate is not None else "not available (no income)"
    noun = "transaction" if totals.count == 1 else "transactions"
    return (
        f"From {start} to {end}: income {format_money(totals.income)}, "
        f"expenses {format_money(totals.expenses)}, net {format_money(totals.net)}, "
        f"savings rate {rate}, {totals.count} {noun}. "
        "Transfers between accounts are not counted as income or expenses."
    )


def category_breakdown(
    kind: Annotated[Kind, Field(description="'expense' for spending, 'income' for money coming in.")],
    start_date: DateArg,
    end_date: DateArg,
) -> str:
    """Totals per category between two dates (inclusive), largest first, with each
    category's share of the total. Use it for 'how much did I spend on X' questions."""
    user_id = _current_user_id()
    start, end = _date_range(start_date, end_date)
    items = analytics_service.category_totals(user_id, FlowType(kind), start, end)
    if not items:
        return f"No {kind} transactions from {start} to {end}."
    total = sum((item.total for item in items), ZERO)
    lines = [f"- {item.name}: {format_money(item.total)} ({item.share}%)" for item in items]
    header = f"{kind.capitalize()} by category from {start} to {end} (total {format_money(total)}):"
    return "\n".join([header, *lines])


def monthly_trend(first_month: MonthArg, last_month: MonthArg) -> str:
    """Income, expenses and net for each calendar month from first_month to
    last_month, inclusive (at most 24 months). Use it for trends over time."""
    user_id = _current_user_id()
    first, last = _parse_month(first_month, "first_month"), _parse_month(last_month, "last_month")
    if first.first > last.first:
        raise ToolInputError("first_month must be on or before last_month.")
    if len(months_between(first, last)) > MAX_TREND_MONTHS:
        raise ToolInputError(f"Please ask for at most {MAX_TREND_MONTHS} months at a time.")
    rows = analytics_service.monthly_totals(user_id, first, last)
    lines = [
        f"- {row.month.label}: income {format_money(row.income)}, "
        f"expenses {format_money(row.expenses)}, net {format_money(row.net)}"
        for row in rows
    ]
    return "\n".join(["Monthly totals:", *lines])


def budget_status(month: MonthArg) -> str:
    """Budgets for one calendar month: amount spent against each limit, most at risk
    first, and spending in categories without a budget. Use it for 'am I over budget?'."""
    user_id = _current_user_id()
    target = _parse_month(month, "month")
    summary = budget_service.summarize(user_id, target)
    lines = [_budget_headline(summary)] if summary.lines else [f"No budgets are set for {target.label}."]
    lines += [_budget_line(line) for line in summary.lines]
    if summary.unbudgeted:
        spent = ", ".join(f"{item.name} {format_money(item.total)}" for item in summary.unbudgeted)
        lines.append(f"Spending without a budget: {spent}")
    return "\n".join(lines)


def _budget_headline(summary: BudgetSummary) -> str:
    remaining = summary.remaining
    left = f"{format_money(remaining)} remaining" if remaining >= 0 else f"over by {format_money(-remaining)}"
    return (
        f"Budgets for {summary.month.label}: {format_money(summary.total_spent)} spent of "
        f"{format_money(summary.total_budgeted)} budgeted, {left}. "
        f"{summary.over_count} over budget, {summary.warning_count} close to the limit."
    )


def _budget_line(line: BudgetLine) -> str:
    head = (
        f"- {line.category.name}: {format_money(line.spent)} of {format_money(line.limit)} "
        f"({line.percent}%)"
    )
    if line.status is Status.OVER:
        return f"{head}, over budget by {format_money(line.over_by)}"
    if line.status is Status.WARNING:
        return f"{head}, close to the limit, {format_money(line.remaining)} left"
    return f"{head}, {format_money(line.remaining)} left"


def find_transactions(
    text: Annotated[str | None, Field(description="Words to look for in the description.")] = None,
    start_date: Annotated[str | None, Field(description="Earliest date, YYYY-MM-DD.")] = None,
    end_date: Annotated[str | None, Field(description="Latest date, YYYY-MM-DD.")] = None,
    category: Annotated[str | None, Field(description="Exact category name.")] = None,
    account: Annotated[str | None, Field(description="Exact account name.")] = None,
    kind: Annotated[Kind | None, Field(description="'expense' or 'income'.")] = None,
) -> str:
    """Search the user's individual transactions, newest first (at most 20 rows).
    Every filter is optional; filters are combined. Transfers are not included."""
    user_id = _current_user_id()
    date_from, date_to = _optional_date_range(start_date, end_date)
    filters = transaction_service.TransactionFilters(
        q=(text or "").strip(),
        type=FlowType(kind) if kind else None,
        category_id=_category_id(user_id, category, kind) if category else None,
        account_id=_account_id(user_id, account) if account else None,
        date_from=date_from,
        date_to=date_to,
    )
    page = transaction_service.search_transactions(user_id, filters, page=1, per_page=MAX_RESULTS)
    if not page.total:
        return "No transactions match."
    shown = len(page.items)
    if page.total > shown:
        header = f"{page.total} transactions found, showing the newest {shown}:"
    else:
        header = f"{page.total} transaction{'' if page.total == 1 else 's'} found, newest first:"
    return "\n".join([header, *(_transaction_line(txn) for txn in page.items)])


def _transaction_line(txn) -> str:
    signed = f"+{format_money(txn.amount)}" if txn.type is FlowType.INCOME else format_money(-txn.amount)
    description = txn.description or "(no description)"
    return (
        f"- {txn.transaction_date.isoformat()} | {txn.category.name} | {txn.account.name} | "
        f"{signed} | {description}"
    )


def _error_for_model(error: ToolException) -> str:
    return f"Error: {error}"


TOOLS = [
    StructuredTool.from_function(func, handle_tool_error=_error_for_model)
    for func in (
        list_accounts,
        list_categories,
        period_summary,
        category_breakdown,
        monthly_trend,
        budget_status,
        find_transactions,
    )
]
