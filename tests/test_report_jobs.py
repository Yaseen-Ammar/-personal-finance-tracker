"""The in-memory background jobs behind the yearly report. No AI packages needed:
the job runner is replaced by a plain function."""
import logging
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import date

import pytest

from app.ai.errors import HTTP_OK, REPORT_UNAVAILABLE_MESSAGE, AssistantError
from app.ai.report import jobs
from app.ai.report.jobs import JobStore, ReportBusy, Status
from app.ai.report.text import Report

ALICE, BOB, CAROL = 1, 2, 3
YEAR = 2026


class ManualExecutor:
    """Holds submitted work until the test runs it, so every status can be seen."""

    def __init__(self):
        self.tasks = []

    def submit(self, fn, *args):
        self.tasks.append((fn, args))

    def run_next(self):
        fn, args = self.tasks.pop(0)
        fn(*args)


class Clock:
    def __init__(self, now: float = 1_000.0):
        self.now = now

    def __call__(self) -> float:
        return self.now


def a_report(year: int = YEAR) -> Report:
    return Report(year=year, facts=(), body="## Executive summary\nFine.", unverified=(), incomplete=None,
                  written_on=date(2026, 12, 2))


@pytest.fixture
def calls():
    return []


@pytest.fixture
def store(calls):
    def runner(app, user_id, year):
        calls.append((user_id, year))
        return a_report(year)

    return JobStore(runner, executor=ManualExecutor(), clock=Clock(), max_active=3, max_age=3600)


def test_a_job_goes_from_pending_to_running_to_done(app, store):
    seen = []

    def runner(_app, user_id, year):
        seen.append(store.get(job.id, user_id).status)
        return a_report(year)

    store._runner = runner
    job, created = store.start(app, ALICE, YEAR)
    assert created and job.status is Status.PENDING and job.year == YEAR
    store._executor.run_next()
    finished = store.get(job.id, ALICE)
    assert seen == [Status.RUNNING]
    assert finished.status is Status.DONE and finished.report == a_report()
    assert finished.error is None and finished.finished_at is not None


def test_jobs_are_immutable_snapshots(app, store):
    job, _ = store.start(app, ALICE, YEAR)
    store._executor.run_next()
    assert job.status is Status.PENDING  # the object handed out earlier never changes


def test_a_friendly_failure_keeps_its_message(app, store):
    def runner(_app, _user, _year):
        raise AssistantError("Nothing to report for 2026.", HTTP_OK)

    store._runner = runner
    job, _ = store.start(app, ALICE, YEAR)
    store._executor.run_next()
    failed = store.get(job.id, ALICE)
    assert failed.status is Status.FAILED and failed.error == "Nothing to report for 2026."
    assert failed.report is None


def test_an_unexpected_failure_never_shows_or_logs_its_details(app, store, caplog):
    def runner(_app, _user, _year):
        raise RuntimeError("secret balance 1234.56")

    store._runner = runner
    job, _ = store.start(app, ALICE, YEAR)
    with caplog.at_level(logging.ERROR):
        store._executor.run_next()
    failed = store.get(job.id, ALICE)
    assert failed.status is Status.FAILED and failed.error == REPORT_UNAVAILABLE_MESSAGE
    assert "1234.56" not in caplog.text and "RuntimeError" in caplog.text


# ---- isolation between users -------------------------------------------------------------------
def test_bob_can_never_see_alices_job(app, store):
    job, _ = store.start(app, ALICE, YEAR)
    store._executor.run_next()
    assert store.get(job.id, ALICE) is not None
    assert store.get(job.id, BOB) is None
    assert store.latest(BOB) is None
    assert store.latest(ALICE).id == job.id


def test_alice_and_bob_each_get_their_own_job(app, store, calls):
    alice_job, _ = store.start(app, ALICE, YEAR)
    bob_job, _ = store.start(app, BOB, 2025)
    assert alice_job.id != bob_job.id
    store._executor.run_next()
    store._executor.run_next()
    assert calls == [(ALICE, YEAR), (BOB, 2025)]
    assert store.get(bob_job.id, BOB).report.year == 2025
    assert store.get(alice_job.id, BOB) is None and store.get(bob_job.id, ALICE) is None


def test_job_ids_are_random_and_url_safe(app, calls):
    store = JobStore(lambda *_: a_report(), executor=ManualExecutor(), max_active=100)
    ids = {store.start(app, user, YEAR)[0].id for user in range(1, 51)}
    assert len(ids) == 50
    assert all(re.fullmatch(r"[A-Za-z0-9_-]{22}", job_id) for job_id in ids)


@pytest.mark.parametrize("job_id", ["", "nope", "../../etc", None, 42])
def test_unknown_or_odd_job_ids_find_nothing(app, store, job_id):
    store.start(app, ALICE, YEAR)
    assert store.get(job_id, ALICE) is None


# ---- one job at a time, and a global limit ----------------------------------------------------
def test_starting_again_while_one_is_active_returns_it(app, store, calls):
    first, _ = store.start(app, ALICE, YEAR)
    again, created = store.start(app, ALICE, 2025)
    assert again.id == first.id and not created
    assert len(store._executor.tasks) == 1


def test_a_finished_job_is_replaced_by_a_new_one(app, store):
    first, _ = store.start(app, ALICE, YEAR)
    store._executor.run_next()
    second, created = store.start(app, ALICE, 2025)
    assert created and second.id != first.id
    assert store.get(first.id, ALICE) is None
    assert store.latest(ALICE).id == second.id


def test_too_many_active_jobs_means_busy(app, store):
    for user in (ALICE, BOB, CAROL):
        store.start(app, user, YEAR)
    with pytest.raises(ReportBusy):
        store.start(app, 4, YEAR)
    store._executor.run_next()  # one finishes, so there is room again
    job, created = store.start(app, 4, YEAR)
    assert created and job.status is Status.PENDING


# ---- forgetting --------------------------------------------------------------------------------
def test_a_finished_job_is_forgotten_after_max_age(app, store):
    job, _ = store.start(app, ALICE, YEAR)
    store._executor.run_next()
    store._clock.now += 3600 - 1
    assert store.get(job.id, ALICE) is not None
    store._clock.now += 2
    assert store.get(job.id, ALICE) is None
    assert store.latest(ALICE) is None


def test_an_active_job_is_never_forgotten(app, store):
    job, _ = store.start(app, ALICE, YEAR)
    store._clock.now += 10 * 3600
    assert store.get(job.id, ALICE).status is Status.PENDING


# ---- the real thread pool ------------------------------------------------------------------------
def test_jobs_run_in_a_background_thread_with_an_app_context(app):
    seen = {}
    done = threading.Event()

    def runner(the_app, user_id, year):
        with the_app.app_context():
            from flask import current_app

            seen["app"] = current_app.name
        seen["thread"] = threading.current_thread().name
        done.set()
        return a_report(year)

    executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="yearly-report")
    store = JobStore(runner, executor=executor)
    job, _ = store.start(app, ALICE, YEAR)
    assert done.wait(10)
    executor.shutdown(wait=True)
    assert store.get(job.id, ALICE).status is Status.DONE
    assert seen["thread"].startswith("yearly-report") and seen["app"] == app.name


def test_each_app_has_one_store(app):
    with app.app_context():
        assert jobs.get_store() is jobs.get_store()
