from app.forms_common import protected_blueprint

bp = protected_blueprint("budgets", __name__, url_prefix="/budgets")

from . import routes  # noqa: E402,F401
