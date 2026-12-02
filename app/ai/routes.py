"""The assistant page: one question in, one answer out. Nothing is stored."""
from flask import current_app, flash, render_template
from flask_login import current_user

from . import COOLDOWN_EXTENSION, bp, require_enabled
from .errors import HTTP_TOO_MANY_REQUESTS, AssistantError, cooldown_message, from_exception
from .forms import AskForm
from .questions import MAX_QUESTION_LENGTH

# When the assistant is off (no key, model or packages) the page doesn't exist.
bp.before_request(require_enabled)


@bp.route("/", methods=["GET", "POST"])
def index():
    form = AskForm()
    if not form.validate_on_submit():
        return _render(form)

    question = form.question.data
    wait = current_app.extensions[COOLDOWN_EXTENSION].acquire(current_user.id)
    if wait:
        flash(cooldown_message(wait), "warning")
        return _render(form, status=HTTP_TOO_MANY_REQUESTS)

    try:
        answer = _answer(question)
    except AssistantError as exc:
        flash(exc.message, "warning" if exc.status == HTTP_TOO_MANY_REQUESTS else "danger")
        return _render(form, status=exc.status)  # the question stays in the box for a retry
    return _render(AskForm(formdata=None), question=question, answer=answer)


def _answer(question: str) -> str:
    try:
        from .agent import ask  # LangChain is imported only when a question is asked
    except ImportError as exc:
        raise from_exception(exc) from None
    return ask(question)


def _render(form: AskForm, *, status: int = 200, question: str | None = None, answer: str | None = None):
    return (
        render_template(
            "assistant/index.html",
            form=form,
            question=question,
            answer=answer,
            max_length=MAX_QUESTION_LENGTH,
        ),
        status,
    )
