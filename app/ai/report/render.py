"""Turn the AI's Markdown into HTML that is safe to put on the page.

markdown-it-py with raw HTML switched off: any tag the model writes is shown
as text (escaped), never run. Links and images are switched off too, so they
stay as plain text: a prompt injection hidden in a transaction description
could otherwise get the model to write an image whose URL leaks the user's
figures to another site as soon as the page loads, or a convincing phishing
link. Imported only when a report is shown (it needs markdown-it-py).
"""
from functools import lru_cache

from markdown_it import MarkdownIt
from markupsafe import Markup

_DISABLED_RULES = ["link", "image", "autolink", "html_inline", "html_block"]


@lru_cache(maxsize=1)
def _parser() -> MarkdownIt:
    parser = MarkdownIt("commonmark", {"html": False, "linkify": False, "typographer": False})
    return parser.enable("table").disable(_DISABLED_RULES)


def render_markdown(text: str) -> Markup:
    """Safe HTML for `text`. Everything the model wrote is escaped by the parser."""
    return Markup(_parser().render(text or ""))
