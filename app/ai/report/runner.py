"""One background job: gather the facts, run the agent, check and assemble the report.

Runs in a worker thread, so it opens its own app context for the database and
settings. The agent (and with it LangChain, LangGraph and deepagents) is
imported only here, when a report is actually written. No AI packages are
imported at module level.
"""
import importlib
from datetime import date

from flask import Flask

from app.ai.errors import (
    HTTP_OK,
    REPORT_EMPTY_MESSAGE,
    REPORT_FEATURE,
    REPORT_UNAVAILABLE_MESSAGE,
    AssistantError,
    from_exception,
    nothing_to_report_message,
)
from app.currency import currency_symbol

from .facts import YearFacts, build_facts, facts_markdown
from .text import Report, clean_body
from .verify import flag_unverified, known_amounts

AGENT_MODULE = f"{__package__}.agent"


def _agent():
    try:
        return importlib.import_module(AGENT_MODULE)
    except ImportError as exc:
        raise from_exception(exc, unavailable=REPORT_UNAVAILABLE_MESSAGE, feature=REPORT_FEATURE) from None


def run_report(app: Flask, user_id: int, year: int) -> Report:
    """Write `user_id`'s report for `year`. Raises AssistantError (safe to show)."""
    with app.app_context():
        facts = build_facts(user_id, year)
    if not facts.has_activity:
        raise AssistantError(nothing_to_report_message(year), HTTP_OK)

    outcome = _agent().write_report(app, user_id, year, facts)
    body = clean_body(outcome.text)
    if not body and outcome.stopped is None:
        raise AssistantError(REPORT_EMPTY_MESSAGE)
    with app.app_context():
        return finish(facts, body, outcome.tool_outputs, outcome.stop_message, app.config["CURRENCY_LOCALE"])


def finish(
    facts: YearFacts,
    body: str,
    tool_outputs: tuple[str, ...],
    incomplete: str | None,
    locale: str,
    written_on: date | None = None,
) -> Report:
    """Flag the body's unverified amounts and wrap it up as a Report. Needs an app context.

    The same steps run whether the text came from /report.md or, as a fallback,
    from the agent's final message, so both are cleaned, checked and shown alike.
    """
    known = known_amounts([facts_markdown(facts), *tool_outputs], locale)
    flagged, unverified = flag_unverified(body, known, locale, currency_symbol())
    return Report(
        year=facts.year,
        facts=facts.facts,
        body=flagged,
        unverified=unverified,
        incomplete=incomplete,
        written_on=written_on or date.today(),
    )
