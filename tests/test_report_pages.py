"""The yearly report pages, end to end with scripted fake models (no key, no network)."""
import re

import pytest

pytest.importorskip("deepagents")
pytest.importorskip("markdown_it")

from app.ai import COOLDOWN_EXTENSION  # noqa: E402
from app.ai.cooldown import Cooldown  # noqa: E402
from app.ai.errors import HTTP_OK, REPORT_BUSY_MESSAGE, REPORT_RATE_LIMIT_MESSAGE, AssistantError  # noqa: E402
from app.ai.report import agent as report_agent  # noqa: E402
from app.ai.report import jobs, runner  # noqa: E402
from app.ai.report.jobs import JobStore, Status  # noqa: E402

from .conftest import PASSWORD, login  # noqa: E402
from .fake_chat_model import (  # noqa: E402
    RoutedChatModel,
    ScriptedChatModel,
    calls_tool,
    google_rate_limit,
    reply,
)
from .report_data import YEAR, alices_data_in, amounts_in, bobs_data_in, build_alice, build_bob  # noqa: E402

URL = "/analytics/report/"
START = URL + "start"
BODY = "## Executive summary\nYou earned $6,000.00 and spent $775.50.\n\n## Suggestions\n1. Spend $42.42 less."
ANALYTICS_NAV_ACTIVE = re.compile(r'class="nav-link active"\s+aria-current="page"\s+href="/analytics/">Analytics</a>')
JOB_URL = re.compile(r"/analytics/report/([A-Za-z0-9_-]{22})$")


class InlineExecutor:
    def submit(self, fn, *args):
        fn(*args)


class ManualExecutor:
    def __init__(self):
        self.tasks = []

    def submit(self, fn, *args):
        self.tasks.append((fn, args))

    def run_all(self):
        while self.tasks:
            fn, args = self.tasks.pop(0)
            fn(*args)


@pytest.fixture
def finances(seeded_user, seeded_other):
    build_alice(seeded_user)
    build_bob(seeded_other)
    return seeded_user, seeded_other


@pytest.fixture
def enabled(app):
    app.config.update(ASSISTANT_ENABLED=True, REPORT_ENABLED=True)
    app.extensions[COOLDOWN_EXTENSION] = Cooldown(0)


@pytest.fixture
def inline_jobs(app, enabled):
    store = JobStore(runner.run_report, executor=InlineExecutor())
    app.extensions[jobs.EXTENSION] = store
    return store


@pytest.fixture
def manual_jobs(app, enabled):
    executor = ManualExecutor()
    store = JobStore(runner.run_report, executor=executor)
    app.extensions[jobs.EXTENSION] = store
    return executor


@pytest.fixture
def script(monkeypatch):
    def _script(writer) -> RoutedChatModel:
        model = RoutedChatModel(routes={"report writer": ScriptedChatModel(steps=list(writer))})
        monkeypatch.setattr(report_agent, "load_report_model", lambda _app: model)
        return model

    return _script


def writes(body: str = BODY):
    return calls_tool("write_file", file_path="/report.md", content=body)


def start(client, year=YEAR):
    return client.post(START, data={"year": str(year)})


def job_path(response) -> str:
    assert response.status_code == 303, response.status_code
    location = response.headers["Location"]
    assert JOB_URL.search(location), location
    return location


def body_of(response) -> str:
    return response.get_data(as_text=True)


# ---- switched off, login and CSRF --------------------------------------------------------------
def test_analytics_links_to_the_report_only_when_enabled(app, alice_client):
    link = f'href="{URL}?year=2025"'
    assert link not in body_of(alice_client.get("/analytics/?year=2025"))
    app.config["ASSISTANT_ENABLED"] = True  # the assistant alone isn't enough
    assert link not in body_of(alice_client.get("/analytics/?year=2025"))
    app.config["REPORT_ENABLED"] = True
    assert link in body_of(alice_client.get("/analytics/?year=2025"))


PAGES = [
    ("GET", URL),
    ("POST", START),
    ("GET", URL + "A" * 22),
    ("GET", URL + "A" * 22 + "/status"),
    ("GET", URL + "A" * 22 + "/download"),
]


@pytest.mark.parametrize(("method", "path"), PAGES)
def test_every_page_is_404_when_switched_off(app, alice_client, method, path):
    app.config["ASSISTANT_ENABLED"] = True  # the report also needs its own packages
    assert alice_client.open(path, method=method, data={"year": "2026"}).status_code == 404


@pytest.mark.parametrize("is_enabled", [False, True])
@pytest.mark.parametrize(("method", "path"), PAGES)
def test_every_page_requires_login(app, client, method, path, is_enabled):
    app.config.update(ASSISTANT_ENABLED=is_enabled, REPORT_ENABLED=is_enabled)
    response = client.open(path, method=method, data={"year": "2026"})
    assert response.status_code == 302 and "/auth/login" in response.headers["Location"]


def _csrf_client(app):
    client = app.test_client()
    app.config["WTF_CSRF_ENABLED"] = False
    login(client, password=PASSWORD)
    app.config["WTF_CSRF_ENABLED"] = True
    return client


def test_starting_needs_a_csrf_token(app, finances, inline_jobs, script):
    model = script([writes(), reply("Done.")])
    client = _csrf_client(app)
    assert 'name="csrf_token"' in body_of(client.get(URL + "?year=2026"))
    assert client.post(START, data={"year": "2026"}).status_code == 400
    assert model.calls == []


# ---- the start page ----------------------------------------------------------------------------
def test_the_start_page_explains_what_happens(alice_client, enabled):
    response = alice_client.get(URL + "?year=2025")
    page = body_of(response)
    assert response.status_code == 200
    assert "<h1" in page and "2025" in page
    assert 'name="year" value="2025"' in page
    assert "Google Gemini" in page  # where the figures go
    assert "background" in page
    assert ANALYTICS_NAV_ACTIVE.search(page)
    assert response.headers["Cache-Control"] == "no-store"


def test_an_invalid_year_in_the_address_falls_back_to_this_year(alice_client, enabled):
    page = body_of(alice_client.get(URL + "?year=abc"))
    assert "That year isn&#39;t valid" in page


# ---- running a report --------------------------------------------------------------------------
def test_starting_runs_the_report_and_shows_it(alice_client, finances, inline_jobs, script):
    script([writes(), reply("Done.")])
    page_response = alice_client.get(job_path(start(alice_client)))
    page = body_of(page_response)
    assert page_response.status_code == 200
    assert "Yearly report: 2026" in page and "Report incomplete" not in page
    assert '<table class="table facts-table">' in page and "<caption" in page
    assert '<th scope="row">Income</th>' in page and "<td>$6,000.00</td>" in page
    assert "<h2>Executive summary</h2>" in page
    assert "$42.42 (unverified)" in page  # not in the facts and no tool returned it
    assert "$775.50 (unverified)" not in page
    assert "/download" in page and "data-focus-on-load" in page
    assert ANALYTICS_NAV_ACTIVE.search(page)
    assert page_response.headers["Cache-Control"] == "no-store"


def test_the_status_of_a_finished_report(alice_client, finances, inline_jobs, script):
    script([writes(), reply("Done.")])
    path = job_path(start(alice_client))
    response = alice_client.get(path + "/status")
    assert response.status_code == 200 and response.is_json
    assert response.get_json() == {"status": "done", "incomplete": False, "message": None}


def test_a_waiting_report_page_updates_itself(alice_client, finances, manual_jobs, script):
    script([writes(), reply("Done.")])
    path = job_path(start(alice_client))
    page = body_of(alice_client.get(path))
    assert 'role="status"' in page and 'aria-live="polite"' in page
    assert f'data-status-url="{path}/status"' in page
    assert "js/report_status.js" in page
    assert '<noscript><meta http-equiv="refresh" content="10"></noscript>' in page
    assert f'href="{path}">Check again</a>' in page
    assert alice_client.get(path + "/status").get_json()["status"] == "pending"
    assert alice_client.get(path + "/download").status_code == 404  # nothing to download yet

    manual_jobs.run_all()
    assert alice_client.get(path + "/status").get_json()["status"] == "done"
    assert "Yearly report: 2026" in body_of(alice_client.get(path))


def test_the_index_goes_to_the_users_report_for_that_year(alice_client, finances, manual_jobs, script):
    script([writes(), reply("Done.")])
    path = job_path(start(alice_client))
    response = alice_client.get(URL + "?year=2026")
    assert response.status_code == 302 and response.headers["Location"].endswith(path)
    assert alice_client.get(URL + "?year=2025").status_code == 200  # another year: the start page


def test_starting_while_a_report_is_being_written_goes_to_it(alice_client, finances, manual_jobs, script):
    model = script([writes(), reply("Done.")])
    first = job_path(start(alice_client))
    second = start(alice_client, 2025)
    assert second.status_code == 303 and second.headers["Location"] == first
    follow = body_of(alice_client.get(first))
    assert "already being written" in follow
    manual_jobs.run_all()
    assert len(model.routes["report writer"].calls) == 2  # only one report was written


def test_a_failed_report_says_why_and_offers_to_try_again(alice_client, finances, inline_jobs, script):
    script([google_rate_limit("900s")])
    path = job_path(start(alice_client))
    assert alice_client.get(path + "/status").get_json() == {
        "status": "failed", "incomplete": False, "message": REPORT_RATE_LIMIT_MESSAGE,
    }
    page = body_of(alice_client.get(path))
    assert "getting too many requests" in page
    assert f'action="{START}"' in page and "Try again" in page


def test_an_incomplete_report_is_clearly_marked(alice_client, finances, inline_jobs, script):
    todo = calls_tool("write_todos", todos=[{"content": "Again", "status": "in_progress"}])
    script([writes(), *[todo] * 60])
    path = job_path(start(alice_client))
    status = alice_client.get(path + "/status").get_json()
    assert status["status"] == "done" and status["incomplete"] is True
    page = body_of(alice_client.get(path))
    assert "Yearly report: 2026 (incomplete)" in page
    assert '<strong>Report incomplete.</strong>' in page and 'role="alert"' in page
    assert "Report ready" not in page
    download = alice_client.get(path + "/download").get_data(as_text=True)
    assert download.startswith("# Yearly financial report: 2026 (incomplete)")


def test_html_from_the_model_is_escaped_on_the_page(alice_client, finances, inline_jobs, script):
    attack = (
        "## Findings\n<script>alert(1)</script>\n<img src=x onerror=alert(1)>\n"
        "[bank](javascript:alert(1))\n![p](https://evil.example/p.png?b=6000)"
    )
    script([writes(attack), reply("Done.")])
    page = body_of(alice_client.get(job_path(start(alice_client))))
    report = page.split('class="report-body"', 1)[1]
    assert "<script>alert" not in report and "<img" not in report
    assert 'href="javascript' not in report and 'src="https://evil' not in report
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in report


def test_the_report_downloads_as_markdown(alice_client, finances, inline_jobs, script):
    script([writes(), reply("Done.")])
    response = alice_client.get(job_path(start(alice_client)) + "/download")
    assert response.status_code == 200
    assert response.headers["Content-Type"] == "text/markdown; charset=utf-8"
    assert response.headers["Content-Disposition"] == 'attachment; filename="ledgerly-report-2026.md"'
    assert response.headers["Cache-Control"] == "no-store"
    text = response.get_data(as_text=True)
    assert text.startswith("# Yearly financial report: 2026\n")
    assert "| Income | $6,000.00 |" in text and "$42.42 (unverified)" in text


# ---- isolation between users -------------------------------------------------------------------
def test_bob_can_never_see_alices_report(app, finances, inline_jobs, script, alice_client, bob_client):
    script([writes(), reply("Done.")])
    path = job_path(start(alice_client))
    for suffix in ("", "/status", "/download"):
        assert bob_client.get(path + suffix).status_code == 404, suffix
        assert alice_client.get(path + suffix).status_code == 200, suffix
    assert bob_client.get(URL + "?year=2026").status_code == 200  # Bob gets his own start page


def test_alice_and_bob_reports_hold_only_their_own_data(app, finances, inline_jobs, script, alice_client, bob_client):
    script([writes("## Executive summary\nShort."), reply("Done.")])
    alice_page = body_of(alice_client.get(job_path(start(alice_client))))
    script([writes("## Executive summary\nShort."), reply("Done.")])
    bob_page = body_of(bob_client.get(job_path(start(bob_client))))
    assert {"6,000.00", "775.50", "7,724.50"} <= amounts_in(alice_page)
    assert {"4,242.42", "21.14", "4,271.28"} <= amounts_in(bob_page)
    assert bobs_data_in(alice_page) == []
    assert alices_data_in(bob_page) == []


@pytest.mark.parametrize("job_id", ["nope", "A" * 21, "A" * 23, "..%2F..%2Fetc"])
def test_unknown_or_malformed_jobs_are_404(alice_client, enabled, job_id):
    assert alice_client.get(URL + job_id).status_code == 404
    assert alice_client.get(URL + job_id + "/status").status_code == 404


# ---- refusals ----------------------------------------------------------------------------------
def test_starting_uses_the_assistants_cooldown(app, alice_client, finances, inline_jobs, script):
    script([writes(), reply("Done.")])
    app.extensions[COOLDOWN_EXTENSION] = Cooldown(60)
    job_path(start(alice_client))
    response = start(alice_client)
    assert response.status_code == 429
    assert "before starting another report" in body_of(response)


def test_too_many_reports_at_once_is_friendly(app, alice_client, finances, enabled, monkeypatch):
    store = JobStore(runner.run_report, executor=ManualExecutor(), max_active=0)
    app.extensions[jobs.EXTENSION] = store
    response = start(alice_client)
    assert response.status_code == 503 and REPORT_BUSY_MESSAGE.split(".")[0] in body_of(response)


@pytest.mark.parametrize("year", ["abc", "", "1999", "2001", "3000"])
def test_years_outside_the_users_years_are_refused(alice_client, finances, inline_jobs, script, year):
    model = script([])
    response = alice_client.post(START, data={"year": year})
    assert response.status_code == 400
    assert "choose a year" in body_of(response).lower()
    assert model.calls == []


def test_nothing_to_report_is_explained_without_asking_the_model(alice_client, finances, inline_jobs, script):
    model = script([])
    response = start(alice_client, 2027)  # a year Alice can pick but has no records in
    assert response.status_code == 200
    assert "nothing to report for 2027" in body_of(response).lower()
    assert model.calls == [] and inline_jobs.latest(finances[0].id) is None


def test_a_failure_before_the_job_starts_is_friendly(app, alice_client, finances, inline_jobs, monkeypatch):
    def broken(*_args):
        raise AssistantError("Something friendly.", HTTP_OK)

    monkeypatch.setattr(inline_jobs, "_runner", broken)
    path = job_path(start(alice_client))
    assert alice_client.get(path + "/status").get_json()["status"] == Status.FAILED.value
    assert "Something friendly." in body_of(alice_client.get(path))
