"""The structured shapes the review exchanges with the model and with the person approving.

Imported only by graph.py (pydantic arrives with the AI packages).
"""
from typing import Literal

from pydantic import BaseModel, Field


class ProposedBudget(BaseModel):
    category_id: int = Field(description="The id of one category from the list.")
    amount: str = Field(
        description='The suggested monthly budget: a plain number with at most 2 decimal places, e.g. "250.00".'
    )
    reason: str = Field(description="One short plain-text sentence explaining the amount from the figures.")


class BudgetProposals(BaseModel):
    """Suggested monthly budgets, at most one per category."""

    proposals: list[ProposedBudget] = Field(description="One entry per category you suggest a budget for.")


class LineDecision(BaseModel):
    category_id: int
    decision: Literal["accept", "edit", "reject"]
    amount: str | None = None  # the user's own amount, only used with "edit"


class ReviewDecisions(BaseModel):
    """The value the paused review must be resumed with (checked by LangGraph's interrupt)."""

    review_id: str
    lines: list[LineDecision]
