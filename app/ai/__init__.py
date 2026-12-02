"""Optional AI features: the assistant (questions about the signed-in user's own
finances) and the monthly budget review (app/ai/review).

They are switched on only when all of these hold:
  * AI_MODEL is configured (e.g. "google_genai:<model name>"),
  * GOOGLE_API_KEY is present in the environment (only its presence is checked
    here; the Google SDK reads the value itself), and
  * the packages in requirements-ai.txt are installed.

Otherwise the app runs as normal: the links are hidden and the pages are 404s.
This module, the routes and the forms never import LangChain or LangGraph;
agent.py, tools.py and review/graph.py do, and they are loaded only when used.
"""
import importlib.util
import os
from collections.abc import Mapping

from flask import Flask, abort, current_app

from app.forms_common import protected_blueprint

from .cooldown import Cooldown

REQUIRED_PACKAGES = ("langchain", "langchain_google_genai")
API_KEY_ENV = "GOOGLE_API_KEY"
COOLDOWN_EXTENSION = "assistant_cooldown"

bp = protected_blueprint("assistant", __name__, url_prefix="/assistant")


def packages_installed() -> bool:
    """True when every AI package can be found. Finding a package doesn't import it."""
    for name in REQUIRED_PACKAGES:
        try:
            if importlib.util.find_spec(name) is None:
                return False
        except (ImportError, ValueError):
            return False
    return True


def assistant_enabled(config: Mapping) -> bool:
    has_model = bool((config.get("AI_MODEL") or "").strip())
    has_key = bool(os.environ.get(API_KEY_ENV, "").strip())
    return has_model and has_key and packages_installed()


def require_enabled() -> None:
    """before_request for the AI pages: when the features are off, the pages don't exist.

    Register it after the login check, so signed-out visitors are still sent to sign in.
    """
    if not current_app.config.get("ASSISTANT_ENABLED"):
        abort(404)


def init_app(app: Flask) -> None:
    app.config["ASSISTANT_ENABLED"] = assistant_enabled(app.config)
    app.extensions[COOLDOWN_EXTENSION] = Cooldown(app.config["ASSISTANT_COOLDOWN_SECONDS"])


from . import routes  # noqa: E402,F401  (register routes on the blueprint)
