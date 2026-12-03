"""The assistant is optional. These tests need no AI packages and no API key."""
import os
import subprocess
import sys
from pathlib import Path

import pytest

import app.ai as ai
from app import create_app
from config import TestingConfig

from .conftest import PASSWORD, login

URL = "/assistant/"
FAKE_MODEL = "fake-provider:fake-model"  # deliberately not a real model name
PROJECT_ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def configured(monkeypatch):
    """A model and a (dummy) key are configured. Package detection is left real."""
    monkeypatch.setattr(TestingConfig, "AI_MODEL", FAKE_MODEL)
    monkeypatch.setenv("GOOGLE_API_KEY", "test-key-not-real")


@pytest.fixture
def packages_present(monkeypatch):
    monkeypatch.setattr(ai, "packages_installed", lambda: True)


@pytest.fixture
def packages_missing(monkeypatch):
    for name in ai.REQUIRED_PACKAGES:
        monkeypatch.setitem(sys.modules, name, None)  # makes `import name` fail


@pytest.fixture
def enabled(app):
    app.config["ASSISTANT_ENABLED"] = True


# ---- when is it on? ------------------------------------------------------------------------------
def test_tests_never_use_a_real_model_even_if_env_configures_one():
    app = create_app("testing")
    assert app.config["AI_MODEL"] == ""
    assert app.config["ASSISTANT_ENABLED"] is False


def test_enabled_with_model_key_and_packages(configured, packages_present):
    assert create_app("testing").config["ASSISTANT_ENABLED"] is True


def test_disabled_without_api_key(configured, packages_present, monkeypatch):
    monkeypatch.delenv("GOOGLE_API_KEY")
    assert create_app("testing").config["ASSISTANT_ENABLED"] is False


def test_disabled_with_blank_api_key(configured, packages_present, monkeypatch):
    monkeypatch.setenv("GOOGLE_API_KEY", "   ")
    assert create_app("testing").config["ASSISTANT_ENABLED"] is False


def test_disabled_without_model(configured, packages_present, monkeypatch):
    monkeypatch.setattr(TestingConfig, "AI_MODEL", "")
    assert create_app("testing").config["ASSISTANT_ENABLED"] is False


def test_missing_packages_are_detected(packages_missing):
    assert ai.packages_installed() is False


def test_disabled_when_packages_missing(configured, packages_missing):
    assert create_app("testing").config["ASSISTANT_ENABLED"] is False


def test_report_is_on_with_the_assistant_and_its_own_packages(configured, packages_present):
    pytest.importorskip("deepagents")
    pytest.importorskip("markdown_it")
    assert create_app("testing").config["REPORT_ENABLED"] is True


@pytest.mark.parametrize("missing", ai.REPORT_PACKAGES)
def test_report_is_off_without_its_own_packages(configured, packages_present, monkeypatch, missing):
    monkeypatch.setitem(sys.modules, missing, None)
    app = create_app("testing")
    assert app.config["ASSISTANT_ENABLED"] is True  # the assistant and review still work
    assert app.config["REPORT_ENABLED"] is False


def test_report_is_off_when_the_assistant_is_off(configured, packages_present, monkeypatch):
    monkeypatch.delenv("GOOGLE_API_KEY")
    assert create_app("testing").config["REPORT_ENABLED"] is False


def test_api_key_is_not_copied_into_app_config(configured, packages_present):
    app = create_app("testing")
    assert "test-key-not-real" not in repr(dict(app.config))


def test_default_cooldown_is_five_seconds():
    app = create_app("testing")
    assert app.config["ASSISTANT_COOLDOWN_SECONDS"] == 5
    assert app.extensions[ai.COOLDOWN_EXTENSION].seconds == 5


# ---- hidden when off ---------------------------------------------------------------------------
def test_nav_hides_assistant_when_disabled(alice_client):
    body = alice_client.get("/dashboard").get_data(as_text=True)
    assert f'href="{URL}"' not in body and ">Assistant<" not in body


def test_nav_shows_assistant_when_enabled(alice_client, enabled):
    body = alice_client.get("/dashboard").get_data(as_text=True)
    assert f'href="{URL}"' in body


@pytest.mark.parametrize("method", ["GET", "POST"])
def test_page_is_404_when_disabled(alice_client, method):
    assert alice_client.open(URL, method=method, data={"question": "hi"}).status_code == 404


# ---- login, page structure and CSRF ------------------------------------------------------------
@pytest.mark.parametrize("is_enabled", [False, True])
@pytest.mark.parametrize("method", ["GET", "POST"])
def test_page_requires_login(app, client, method, is_enabled):
    app.config["ASSISTANT_ENABLED"] = is_enabled
    response = client.open(URL, method=method, data={"question": "hi"})
    assert response.status_code == 302
    assert "/auth/login" in response.headers["Location"]
    assert "next=%2Fassistant%2F" in response.headers["Location"]


def test_page_renders_an_accessible_form(alice_client, enabled):
    response = alice_client.get(URL)
    body = response.get_data(as_text=True)
    assert response.status_code == 200
    assert '<label for="question"' in body
    assert 'maxlength="500"' in body
    assert 'aria-describedby="question-hint"' in body and 'id="question-hint"' in body
    assert 'role="status"' in body
    assert "Google Gemini" in body  # users are told where their question goes
    assert 'class="nav-link active"' in body and 'aria-current="page"' in body
    assert "js/assistant.js" in body
    assert response.headers["Cache-Control"] == "no-store"


def _csrf_client(app):
    """Logged-in client with CSRF protection switched ON."""
    client = app.test_client()
    app.config["WTF_CSRF_ENABLED"] = False
    login(client, password=PASSWORD)
    app.config["WTF_CSRF_ENABLED"] = True
    return client


def test_form_carries_a_csrf_token(app, seeded_user, enabled):
    body = _csrf_client(app).get(URL).get_data(as_text=True)
    assert 'name="csrf_token"' in body


def test_post_without_csrf_token_is_rejected(app, seeded_user, enabled):
    assert _csrf_client(app).post(URL, data={"question": "hi"}).status_code == 400


# ---- the whole app without the AI packages -----------------------------------------------------
NO_AI_SCRIPT = r'''
import importlib.abc
import sys

BLOCKED = (
    "langchain", "langchain_core", "langchain_google_genai", "langgraph", "langsmith",
    "deepagents", "markdown_it",
)


class BlockAIPackages(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path=None, target=None):
        if name.split(".")[0] in BLOCKED:
            raise ImportError(f"{name} is blocked for this test")
        return None


sys.meta_path.insert(0, BlockAIPackages())

import config

config.TestingConfig.AI_MODEL = "fake-provider:fake-model"

from app import create_app
from app.extensions import db
from tests.conftest import login, make_user

app = create_app("testing")
assert app.config["ASSISTANT_ENABLED"] is False
with app.app_context():
    db.create_all()
    make_user()
    client = app.test_client()
    login(client)
    page = client.get("/dashboard")
    assert page.status_code == 200, page.status_code
    assert b'href="/assistant/"' not in page.data
    assert client.get("/assistant/").status_code == 404
    assert client.post("/assistant/", data={"question": "hi"}).status_code == 404
    budgets = client.get("/budgets/")
    assert budgets.status_code == 200, budgets.status_code
    assert b"/budgets/review/" not in budgets.data
    assert client.get("/budgets/review/").status_code == 404
    for path in ("/budgets/review/start", "/budgets/review/apply", "/budgets/review/discard"):
        assert client.post(path).status_code == 404, path
    assert app.config["REPORT_ENABLED"] is False
    analytics = client.get("/analytics/?year=2026")
    assert analytics.status_code == 200, analytics.status_code
    assert b"/analytics/report/" not in analytics.data
    job = "/analytics/report/" + "A" * 22
    for path in ("/analytics/report/", job, job + "/status", job + "/download"):
        assert client.get(path).status_code == 404, path
    assert client.post("/analytics/report/start", data={"year": "2026"}).status_code == 404
assert not [m for m in sys.modules if m.split(".")[0] in BLOCKED]
print("assistant-off-ok")
'''


def test_app_works_without_the_ai_packages():
    """A fresh interpreter where importing any AI package fails, with a model and key configured."""
    env = {**os.environ, "GOOGLE_API_KEY": "test-key-not-real"}
    result = subprocess.run(
        [sys.executable, "-c", NO_AI_SCRIPT],
        cwd=PROJECT_ROOT, env=env, capture_output=True, text=True, timeout=180,
    )
    assert result.returncode == 0, result.stderr[-3000:]
    assert "assistant-off-ok" in result.stdout
