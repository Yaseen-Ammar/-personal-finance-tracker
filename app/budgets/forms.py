from flask_wtf import FlaskForm
from wtforms import DecimalField, SelectField, SubmitField
from wtforms.validators import DataRequired, InputRequired

from app.forms_common import amount_validator, choices
from app.services.budget_service import available_categories
from app.services.periods import Month


class BudgetAmountForm(FlaskForm):
    amount = DecimalField(
        "Monthly limit",
        places=2,
        validators=[InputRequired(), amount_validator(label="Budget amount")],
        render_kw={"inputmode": "decimal"},
    )
    submit = SubmitField("Save budget")


class BudgetCreateForm(BudgetAmountForm):
    category_id = SelectField("Expense category", coerce=int, validators=[DataRequired()])

    @classmethod
    def for_user(cls, user_id: int, month: Month, **kwargs) -> "BudgetCreateForm":
        """Offer only YOUR expense categories that have no budget this month.

        An id outside this list (someone else's category, an income category, one
        that already has a budget) fails WTForms' "Not a valid choice" check before
        the service even runs; the service then re-checks ownership and type itself.
        """
        form = cls(**kwargs)
        form.category_id.choices = choices(
            (c.id, c.name) for c in available_categories(user_id, month)
        )
        return form
