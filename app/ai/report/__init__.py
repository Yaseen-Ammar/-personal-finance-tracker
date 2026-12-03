"""Optional AI yearly financial report, written by a Deep Agents agent in the background.

Shown only when the AI features are on and the report's own packages are
installed (see app/ai/__init__.py). The blueprint, routes, facts, verify, text,
jobs and runner modules never import LangChain, LangGraph or deepagents; tools,
limits and agent do, and render needs markdown-it-py. Those are loaded only
when a report is written or shown.
"""
from app.forms_common import protected_blueprint

bp = protected_blueprint("yearly_report", __name__, url_prefix="/analytics/report")

from . import routes  # noqa: E402,F401  (register routes on the blueprint)
