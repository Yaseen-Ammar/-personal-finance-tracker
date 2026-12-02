from flask_wtf import FlaskForm
from wtforms import SubmitField, TextAreaField
from wtforms.validators import DataRequired, ValidationError

from app.services.common import ServiceError

from .questions import MAX_QUESTION_LENGTH, clean_question, normalise_question


def _valid_question(_form, field) -> None:
    try:
        clean_question(field.data)
    except ServiceError as exc:
        raise ValidationError(str(exc)) from None


class AskForm(FlaskForm):
    question = TextAreaField(
        "Your question",
        filters=[normalise_question],
        validators=[DataRequired(message="Please type a question."), _valid_question],
        render_kw={"rows": 3, "maxlength": MAX_QUESTION_LENGTH},
    )
    submit = SubmitField("Ask")
