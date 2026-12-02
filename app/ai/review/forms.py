"""The approval form: one line per proposal, each accepted, changed or rejected."""
from collections.abc import Iterable, Sequence

from flask_wtf import FlaskForm
from wtforms import DecimalField, FieldList, Form, FormField, HiddenField, RadioField, SubmitField
from wtforms.validators import InputRequired, StopValidation

from app.forms_common import amount_validator, choices
from app.services.validation import CENT

from .data import ACCEPT, EDIT, REJECT

EDIT_AMOUNT_MESSAGE = "Enter the new amount, or choose another option."
LINES_FIELD = "lines"


def lines_in_order(formdata: Iterable[str], count: int) -> bool:
    """Whether the posted lines are numbered lines-0 ... lines-(count - 1), as the
    page sends them. Check before building the form.

    WTForms renumbers the lines it receives, so lines posted as lines-1 and lines-2
    would be read as the first and second suggestion. It also fails outright on a
    number like "²" (str.isdigit() but not int()). Only an altered form fails this;
    extra lines after the last one are harmless (max_entries drops them).
    """
    numbers = set()
    for key in formdata:
        name, _, rest = key.partition("-")
        if name != LINES_FIELD:
            continue
        number = rest.split("-", 1)[0]
        if not (number.isascii() and number.isdigit()):
            return False
        numbers.add(int(number))
    return sorted(numbers)[:count] == list(range(count))


def _only_when_editing(form, field) -> None:
    """The amount box only matters when "Change the amount" is chosen; otherwise
    whatever is typed there is ignored, errors included."""
    if form.decision.data != EDIT:
        field.errors[:] = []
        raise StopValidation()
    if not (field.raw_data and field.raw_data[0].strip()):
        # A browser sends an empty box as "", which DecimalField reports as
        # "Not a valid decimal value"; say what to do instead.
        field.errors[:] = []
        raise StopValidation(EDIT_AMOUNT_MESSAGE)
    if field.data is None:
        raise StopValidation()  # unreadable input keeps its own error


class ReviewLineForm(Form):
    # No default: every suggestion needs an explicit choice, so pressing Save
    # without reading never approves anything.
    decision = RadioField(
        "What to do",
        choices=choices([(ACCEPT, "Accept"), (EDIT, "Change the amount"), (REJECT, "Reject")]),
        validators=[InputRequired(message="Choose what to do with this suggestion.")],
    )
    amount = DecimalField(
        "New amount",
        places=2,
        validators=[_only_when_editing, amount_validator(label="New amount")],
        render_kw={"inputmode": "decimal", "autocomplete": "off"},
    )


class ReviewForm(FlaskForm):
    review_id = HiddenField()
    submit = SubmitField("Save approved budgets")

    @classmethod
    def for_review(cls, proposal_count: int, **kwargs) -> "ReviewForm":
        """A form with exactly one line per proposal, whatever the request contains."""

        class _ReviewForm(cls):
            lines = FieldList(
                FormField(ReviewLineForm), min_entries=proposal_count, max_entries=proposal_count
            )

        return _ReviewForm(**kwargs)

    def decisions(self, proposals: Sequence[dict]) -> list[dict]:
        """One decision per proposal, matched by position (lines_in_order guards it).

        The category ids come from the server's own copy of the proposals, never
        from the submitted form, so a line can only ever be about this review.
        """
        return [
            {
                "category_id": proposal["category_id"],
                "decision": entry.form.decision.data,
                "amount": str(entry.form.amount.data.quantize(CENT))
                if entry.form.decision.data == EDIT
                else None,
            }
            for proposal, entry in zip(proposals, self.lines.entries)
        ]
