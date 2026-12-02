"""Optional AI monthly budget review (a LangGraph graph with a human approval step).

Shown only when the AI features are on (see app/ai/__init__.py). This module, the
routes, the form and data.py never import LangChain or LangGraph; graph.py does,
and it is loaded only when a review page is used.
"""
from app.forms_common import protected_blueprint

bp = protected_blueprint("budget_review", __name__, url_prefix="/budgets/review")

from . import routes  # noqa: E402,F401  (register routes on the blueprint)
