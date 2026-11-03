from flask import flash, redirect, render_template, request, url_for
from flask_login import current_user

from app.models import Budget
from app.services.analytics_service import year_choices
from app.services.budget_service import (
    available_categories,
    copy_previous_month,
    create_budget,
    delete_budget,
    summarize,
    update_budget,
)
from app.services.common import ServiceError, get_owned_or_404
from app.services.periods import Month, parse_month

from . import bp
from .forms import BudgetAmountForm, BudgetCreateForm


def _month_from_args() -> Month:
    month, valid = parse_month(request.args.get("year"), request.args.get("month"))
    if not valid:
        flash("That month isn't valid, so the current month is shown.", "warning")
    return month


def _back(month: Month):
    return redirect(url_for("budgets.index", year=month.year, month=month.number))


@bp.route("/")
def index():
    month = _month_from_args()
    return render_template(
        "budgets/index.html",
        summary=summarize(current_user.id, month),
        years=year_choices(current_user.id),
    )


@bp.route("/new", methods=["GET", "POST"])
def new():
    month = _month_from_args()
    if not available_categories(current_user.id, month):
        flash(f"Every expense category already has a budget for {month.label}.", "info")
        return _back(month)

    preselect = request.args.get("category", type=int)
    form = BudgetCreateForm.for_user(
        current_user.id, month, data={"category_id": preselect} if preselect else None
    )
    if form.validate_on_submit():
        try:
            create_budget(current_user.id, month, form.category_id.data, form.amount.data)
        except ServiceError as exc:
            flash(str(exc), "danger")
        else:
            flash("Budget created.", "success")
            return _back(month)
    return render_template("budgets/form.html", form=form, month=month, budget=None)


@bp.route("/<int:budget_id>/edit", methods=["GET", "POST"])
def edit(budget_id: int):
    budget = get_owned_or_404(Budget, budget_id, current_user.id)
    month = Month.of(budget.month)
    form = BudgetAmountForm(data={"amount": budget.amount})
    if form.validate_on_submit():
        try:
            update_budget(current_user.id, budget.id, form.amount.data)
        except ServiceError as exc:
            flash(str(exc), "danger")
        else:
            flash("Budget updated.", "success")
            return _back(month)
    return render_template("budgets/form.html", form=form, month=month, budget=budget)


@bp.route("/<int:budget_id>/delete", methods=["POST"])
def delete(budget_id: int):
    try:
        month = delete_budget(current_user.id, budget_id)
    except ServiceError as exc:
        flash(str(exc), "danger")
        return redirect(url_for("budgets.index"))
    flash("Budget deleted.", "success")
    return _back(month)


@bp.route("/copy", methods=["POST"])
def copy():
    month = _month_from_args()
    try:
        created = copy_previous_month(current_user.id, month)
    except ServiceError as exc:
        flash(str(exc), "warning")
    else:
        previous = month.shift(-1)
        if created:
            flash(f"Copied {created} budget{'' if created == 1 else 's'} from {previous.label}.", "success")
        else:
            flash(f"Nothing to copy: every budget from {previous.label} already exists here.", "info")
    return _back(month)
