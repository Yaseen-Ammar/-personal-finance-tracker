"""Cleaning the AI's text and assembling the finished report as Markdown.

The AI writes only the body (summary, findings, suggestions). The title, the
"incomplete" and "unverified" notices and the key-figures table are added here
by plain code, so they can never be left out or reworded by the model.
No AI packages are imported here.
"""
import re
import unicodedata
from dataclasses import dataclass
from datetime import date

from .facts import Fact, YearFacts, facts_markdown

MAX_BODY_CHARS = 20_000
TRUNCATED_NOTE = "_(The rest of the AI's text was cut off because it was too long.)_"
NO_BODY_NOTE = "_The AI was stopped before it wrote its findings._"
FORMAT_CATEGORY = "Cf"  # Unicode: bidi overrides, zero-width characters, BOM
CONTROL_CATEGORY = "Cc"  # Unicode: C0 and C1 control characters
KEPT_CONTROLS = {"\n", "\t"}
_TOP_HEADING = re.compile(r"^#(?=\s)", re.MULTILINE)  # "# Title" -> "## Title"; the app owns the h1


def _visible(char: str) -> bool:
    category = unicodedata.category(char)
    if category == FORMAT_CATEGORY:
        return False
    return category != CONTROL_CATEGORY or char in KEPT_CONTROLS


def clean_body(text: object) -> str:
    """The model's Markdown, made safe to store and show.

    Invisible formatting and control characters are removed (they could reorder
    or hide text), top-level headings become second-level, and very long text
    is cut. HTML is not touched here: render.py shows it as text.
    """
    if not isinstance(text, str):
        return ""
    normalised = text.replace("\r\n", "\n").replace("\r", "\n")
    visible = "".join(char for char in normalised if _visible(char)).strip()
    demoted = _TOP_HEADING.sub("##", visible)
    if len(demoted) > MAX_BODY_CHARS:
        return f"{demoted[:MAX_BODY_CHARS].rstrip()}\n\n{TRUNCATED_NOTE}"
    return demoted


def _plural(count: int, word: str) -> str:
    return f"{count} {word}{'' if count == 1 else 's'}"


@dataclass(frozen=True)
class Report:
    """A finished (or stopped) report. Plain values only: it is kept in memory."""

    year: int
    facts: tuple[Fact, ...]
    body: str  # cleaned, with unverified amounts flagged
    unverified: tuple[str, ...]  # the flagged amounts, as written
    incomplete: str | None  # why the AI was stopped early; None when it finished
    written_on: date

    @property
    def title(self) -> str:
        suffix = " (incomplete)" if self.incomplete else ""
        return f"Yearly financial report: {self.year}{suffix}"

    @property
    def unverified_note(self) -> str | None:
        if not self.unverified:
            return None
        count = len(self.unverified)
        verb = "is" if count == 1 else "are"
        return (
            f"{_plural(count, 'amount')} in the AI's text couldn't be matched to your records "
            f'and {verb} marked "(unverified)".'
        )

    @property
    def markdown(self) -> str:
        """The whole report, as offered for download."""
        written = f"{self.written_on.day} {self.written_on:%B %Y}"
        parts = [f"# {self.title}"]
        if self.incomplete:
            parts.append(f"> **Report incomplete.** {self.incomplete}")
        parts.append(
            f"_Written by AI on {written} from your Ledgerly records. "
            "AI can make mistakes, so check its findings against the key figures._"
        )
        if self.unverified_note:
            parts.append(f"> {self.unverified_note}")
        parts.append(f"## Key figures for {self.year}")
        parts.append(facts_markdown(YearFacts(self.year, self.facts, has_activity=True)))
        parts.append(self.body or NO_BODY_NOTE)
        return "\n\n".join(parts) + "\n"
