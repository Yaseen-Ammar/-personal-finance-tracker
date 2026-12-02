"""Rules for the user's question, shared by the form and the agent."""
import re

from app.services.validation import clean_text

MAX_QUESTION_LENGTH = 500
_WHITESPACE = re.compile(r"\s+")


def normalise_question(value):
    """Collapse runs of whitespace (new lines and tabs included) into single spaces."""
    return _WHITESPACE.sub(" ", value).strip() if isinstance(value, str) else value


def clean_question(value) -> str:
    """The normalised question, or ServiceError with a message safe to show."""
    return clean_text(
        normalise_question(value), field="Question", max_len=MAX_QUESTION_LENGTH, required=True
    )
