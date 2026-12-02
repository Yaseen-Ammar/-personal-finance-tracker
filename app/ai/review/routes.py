"""The budget review pages. Nothing is saved until the user approves the suggestions.

GET  /budgets/review/          the waiting review, or a page to start one
POST /budgets/review/start     ask the model (uses the assistant's per-user cooldown)
POST /budgets/review/apply     save the approved lines
POST /budgets/review/discard   forget the review

The month comes from ?year=&month= as on the Budgets page. The review is always
the signed-in user's own: graph.py builds its id from current_user.id.
LangGraph is imported only when a page is used (_graph), so this module loads
without the AI packages.
"""
import importlib
from types import ModuleType

from flask import current_app, flash, redirect, render_template, request, url_for
from flask_login import current_user

from app.ai import COOLDOWN_EXTENSION, require_enabled
from app.ai.errors import (
    HTTP_BAD_REQUEST,
    HTTP_OK,
    HTTP_TOO_MANY_REQUESTS,
    REVIEW_COOLDOWN_ACTION,
    REVIEW_FEATURE,
    REVIEW_UNAVAILABLE_MESSAGE,
    AssistantError,
    InvalidDecisions,
    ReviewNotFound,
    StaleReview,
    cooldown_message,
    from_exception,
)
from app.services.budget_service import SaveResult
from app.services.common import ServiceError
from app.services.periods import Month, parse_month

from . import bp
from .data import AVERAGE_MONTHS
from .forms import ReviewForm, lines_in_order

# When the AI features are off (no key, model or packages) these pages don't exist.
bp.before_request(require_enabled)

CHANGED_MESSAGE = "These suggestions changed while you were reviewing them. Please check them again."


def _nothing_waiting(month: Month) -> str:
    return f"There is no budget review waiting for approval for {month.label}."


def _graph() -> ModuleType:
    try:
        return importlib.import_module(f"{__package__}.graph")
    except ImportError as exc:
        raise from_exception(exc, unavailable=REVIEW_UNAVAILABLE_MESSAGE, feature=REVIEW_FEATURE) from None


def _month_from_args() -> Month:
    month, valid = parse_month(request.args.get("year"), request.args.get("month"))
    if not valid:
        flash("That month isn't valid, so the current month is shown.", "warning")
    return month


def _to_review(month: Month):
    return redirect(url_for("budget_review.index", year=month.year, month=month.number))


def _to_budgets(month: Month):
    return redirect(url_for("budgets.index", year=month.year, month=month.number))


def _flash_error(exc: AssistantError) -> None:
    if exc.status == HTTP_OK:
        flash(exc.message, "info")
    else:
        flash(exc.message, "warning" if exc.status == HTTP_TOO_MANY_REQUESTS else "danger")


def _render(month: Month, *, pending=None, form: ReviewForm | None = None, status: int = HTTP_OK):
    rows = list(zip(pending.proposals, form.lines.entries)) if pending and form else []
    page = render_template(
        "budget_review/index.html",
        month=month,
        pending=pending,
        form=form,
        rows=rows,
        average_months=AVERAGE_MONTHS,
        active_nav="budgets",
    )
    return page, status


@bp.route("/")
def index():
    month = _month_from_args()
    try:
        pending = _graph().pending_review(current_user.id, month)
    except AssistantError as exc:
        _flash_error(exc)
        return _render(month, status=exc.status)
    if pending is None:
        return _render(month)
    form = ReviewForm.for_review(len(pending.proposals), data={"review_id": pending.review_id})
    return _render(month, pending=pending, form=form)


@bp.route("/start", methods=["POST"])
def start():
    month = _month_from_args()
    wait = current_app.extensions[COOLDOWN_EXTENSION].acquire(current_user.id)
    if wait:
        flash(cooldown_message(wait, action=REVIEW_COOLDOWN_ACTION), "warning")
        return _render(month, status=HTTP_TOO_MANY_REQUESTS)
    try:
        _graph().start_review(current_user.id, month)
    except AssistantError as exc:
        _flash_error(exc)
        return _render(month, status=exc.status)
    return _to_review(month)


@bp.route("/apply", methods=["POST"])
def apply():
    month = _month_from_args()
    try:
        graph = _graph()
        pending = graph.pending_review(current_user.id, month)
    except AssistantError as exc:
        _flash_error(exc)
        return _to_budgets(month)
    if pending is None:
        flash(_nothing_waiting(month), "info")
        return _to_budgets(month)

    if not lines_in_order(request.form, len(pending.proposals)):
        flash(CHANGED_MESSAGE, "warning")
        return _to_review(month)
    form = ReviewForm.for_review(len(pending.proposals))
    if not form.validate_on_submit():
        flash("Please check the suggestions marked below.", "danger")
        return _render(month, pending=pending, form=form, status=HTTP_BAD_REQUEST)
    try:
        result = graph.resume_review(
            current_user.id, month, form.review_id.data, form.decisions(pending.proposals)
        )
    except ReviewNotFound:  # another request (a second tab) finished or replaced it meanwhile
        flash(_nothing_waiting(month), "info")
        return _to_budgets(month)
    except (StaleReview, InvalidDecisions):
        flash(CHANGED_MESSAGE, "warning")
        return _to_review(month)
    except ServiceError as exc:
        flash(str(exc), "danger")
        return _to_budgets(month)
    except AssistantError as exc:
        _flash_error(exc)
        return _to_budgets(month)
    flash(saved_message(result, month), "success" if result.saved else "info")
    return _to_budgets(month)


@bp.route("/discard", methods=["POST"])
def discard():
    month = _month_from_args()
    try:
        discarded = _graph().discard_review(current_user.id, month)
    except AssistantError as exc:
        _flash_error(exc)
        return _to_budgets(month)
    if discarded:
        flash(f"The budget review for {month.label} was discarded. Nothing was changed.", "info")
    else:
        flash(_nothing_waiting(month), "info")
    return _to_budgets(month)


def _plural(count: int, word: str) -> str:
    return f"{count} {word}{'' if count == 1 else 's'}"


def saved_message(result: SaveResult, month: Month) -> str:
    if not result.saved and not result.skipped:
        return f"No budgets were changed for {month.label}."
    parts = []
    if result.saved:
        parts.append(
            f"Saved {_plural(result.saved, 'budget')} for {month.label} "
            f"({result.created} new, {result.updated} updated)."
        )
    if result.skipped:
        verb = "was" if result.skipped == 1 else "were"
        parts.append(
            f"{_plural(result.skipped, 'line')} {verb} skipped because the category or amount "
            "is no longer valid."
        )
    return " ".join(parts)
