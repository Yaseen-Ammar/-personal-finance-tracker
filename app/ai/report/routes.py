"""The yearly report pages.

GET  /analytics/report/?year=Y         the user's report for Y if there is one, else a start page
POST /analytics/report/start           start writing a report (form field: year)
GET  /analytics/report/<id>            waiting / finished / failed report
GET  /analytics/report/<id>/status     the same as JSON, polled by js/report_status.js
GET  /analytics/report/<id>/download   the finished report as a .md file

Every job lookup goes through JobStore.get(id, current_user.id), so another
user's job is a 404, exactly like one that doesn't exist. The year is checked
against the years the user can pick, and the model is never asked when there
is nothing to report. No AI packages are imported here; render.py (markdown-it)
is loaded only when a finished report is shown.
"""
import re

from flask import Response, abort, current_app, flash, jsonify, redirect, render_template, request, url_for
from flask_login import current_user

from app.ai import COOLDOWN_EXTENSION, require_report_enabled
from app.ai.errors import (
    HTTP_BAD_REQUEST,
    HTTP_OK,
    HTTP_TOO_MANY_REQUESTS,
    REPORT_BUSY_MESSAGE,
    REPORT_COOLDOWN_ACTION,
    cooldown_message,
    nothing_to_report_message,
)
from app.services.analytics_service import year_choices
from app.services.periods import parse_year

from . import bp
from .facts import build_facts
from .jobs import ReportBusy, Status, get_store

# When the AI features or the report's packages are missing, these pages don't exist.
bp.before_request(require_report_enabled)

HTTP_SEE_OTHER = 303
HTTP_SERVICE_UNAVAILABLE = 503
JOB_ID = re.compile(r"\A[A-Za-z0-9_-]{22}\Z")
MAX_YEAR_DIGITS = 4
POLL_FALLBACK_SECONDS = 10  # how often the waiting page reloads itself without JavaScript


def _start_page(year: int, status: int = HTTP_OK):
    page = render_template(
        "yearly_report/index.html", year=year, years=year_choices(current_user.id), active_nav="analytics"
    )
    return page, status


def _to_job(job, status: int = HTTP_SEE_OTHER):
    return redirect(url_for(".job", job_id=job.id), code=status)


def _own_job(job_id: str):
    """The signed-in user's job, or a 404 (also for someone else's job)."""
    job = get_store().get(job_id, current_user.id) if JOB_ID.match(job_id) else None
    if job is None:
        abort(404)
    return job


def _posted_year() -> int | None:
    """The year from the form, only if it's one of the years the user can pick."""
    text = (request.form.get("year") or "").strip()
    if not (text.isascii() and text.isdigit() and len(text) <= MAX_YEAR_DIGITS):
        return None
    year = int(text)
    return year if year in year_choices(current_user.id) else None


@bp.route("/")
def index():
    year, valid = parse_year(request.args.get("year"))  # starting checks the year more strictly
    if not valid:
        flash("That year isn't valid, so this year is shown.", "warning")
    latest = get_store().latest(current_user.id)
    if latest is not None and latest.year == year:
        return _to_job(latest, status=302)
    return _start_page(year)


@bp.route("/start", methods=["POST"])
def start():
    year = _posted_year()
    if year is None:
        years = year_choices(current_user.id)
        flash(f"Please choose a year from {years[0]} to {years[-1]}.", "danger")
        return _start_page(parse_year(None)[0], HTTP_BAD_REQUEST)

    store = get_store()
    latest = store.latest(current_user.id)
    if latest is not None and latest.status.active:
        flash(f"Your report for {latest.year} is already being written. You can start another when it's done.",
              "info")
        return _to_job(latest)

    wait = current_app.extensions[COOLDOWN_EXTENSION].acquire(current_user.id)
    if wait:
        flash(cooldown_message(wait, action=REPORT_COOLDOWN_ACTION), "warning")
        return _start_page(year, HTTP_TOO_MANY_REQUESTS)

    if not build_facts(current_user.id, year).has_activity:
        flash(nothing_to_report_message(year), "info")
        return _start_page(year)

    try:
        job, _created = store.start(current_app._get_current_object(), current_user.id, year)
    except ReportBusy:
        flash(REPORT_BUSY_MESSAGE, "warning")
        return _start_page(year, HTTP_SERVICE_UNAVAILABLE)
    return _to_job(job)


@bp.route("/<job_id>")
def job(job_id: str):
    found = _own_job(job_id)
    report_html = None
    if found.status is Status.DONE:
        from .render import render_markdown

        report_html = render_markdown(found.report.body)
    return render_template(
        "yearly_report/job.html",
        job=found,
        report=found.report,
        report_html=report_html,
        poll_seconds=POLL_FALLBACK_SECONDS,
        active_nav="analytics",
    )


@bp.route("/<job_id>/status")
def status(job_id: str):
    found = _own_job(job_id)
    return jsonify(
        status=found.status.value,
        incomplete=bool(found.report and found.report.incomplete),
        message=found.error,
    )


@bp.route("/<job_id>/download")
def download(job_id: str):
    found = _own_job(job_id)
    if found.status is not Status.DONE:
        abort(404)
    response = Response(found.report.markdown, mimetype="text/markdown")
    response.headers["Content-Disposition"] = f'attachment; filename="ledgerly-report-{found.year}.md"'
    return response
