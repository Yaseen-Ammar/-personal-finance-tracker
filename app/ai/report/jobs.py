"""Background jobs for the yearly report, kept in this process's memory.

A report takes a minute or more, so the page starts a job and then polls its
status: pending (queued) -> running -> done or failed.

* Every job belongs to one user. Lookups need the job id AND the signed-in
  user's id, so nobody can see another user's job; a wrong pair looks exactly
  like a job that doesn't exist. Ids are random (128 bits).
* Each user has at most one job. Starting again while it is pending or running
  returns that job; starting after it finished replaces it.
* A small thread pool runs the jobs, and a global limit on active jobs keeps a
  burst of users from queueing up minutes of model calls.
* Finished jobs are forgotten after MAX_AGE_SECONDS. Like the budget review,
  nothing survives a restart and nothing is shared between worker processes,
  so the app must run as a single process for this page (see the README).

Jobs are frozen snapshots: an update replaces the stored job, never changes it.
No AI packages are imported here.
"""
import enum
import logging
import secrets
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace

from flask import Flask, current_app

from app.ai.errors import REPORT_FEATURE, REPORT_UNAVAILABLE_MESSAGE, AssistantError

from .text import Report

logger = logging.getLogger(__name__)

EXTENSION = "yearly_report_jobs"
WORKERS = 2  # reports written at the same time; more wait as "pending"
MAX_ACTIVE_JOBS = 6  # pending + running, across all users
MAX_AGE_SECONDS = 60 * 60  # a finished report is kept for an hour
ID_BYTES = 16

Runner = Callable[[Flask, int, int], Report]


class Status(str, enum.Enum):
    PENDING = "pending"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"

    @property
    def active(self) -> bool:
        return self in (Status.PENDING, Status.RUNNING)


class ReportBusy(Exception):
    """Too many reports are being written right now."""


@dataclass(frozen=True)
class Job:
    id: str
    user_id: int
    year: int
    status: Status
    created_at: float
    finished_at: float | None = None
    report: Report | None = None
    error: str | None = None  # safe to show


class JobStore:
    def __init__(
        self,
        runner: Runner,
        *,
        executor=None,
        workers: int = WORKERS,
        max_active: int = MAX_ACTIVE_JOBS,
        max_age: float = MAX_AGE_SECONDS,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._runner = runner
        self._executor = executor
        self._workers = workers
        self._max_active = max_active
        self._max_age = max_age
        self._clock = clock
        self._lock = threading.Lock()
        self._jobs: dict[str, Job] = {}
        self._by_user: dict[int, str] = {}

    # ---- reading -----------------------------------------------------------------------------
    def get(self, job_id: object, user_id: int) -> Job | None:
        """The job, only if it belongs to `user_id` and hasn't expired."""
        if not isinstance(job_id, str):
            return None
        with self._lock:
            self._forget_expired()
            job = self._jobs.get(job_id)
        return job if job is not None and job.user_id == user_id else None

    def latest(self, user_id: int) -> Job | None:
        with self._lock:
            self._forget_expired()
            job_id = self._by_user.get(user_id)
            return self._jobs.get(job_id) if job_id else None

    # ---- starting ----------------------------------------------------------------------------
    def start(self, app: Flask, user_id: int, year: int) -> tuple[Job, bool]:
        """(job, created). A job already pending or running for the user is returned
        as it is (created=False). Raises ReportBusy when too many are active."""
        with self._lock:
            self._forget_expired()
            current = self._jobs.get(self._by_user.get(user_id, ""))
            if current is not None and current.status.active:
                return current, False
            if sum(1 for job in self._jobs.values() if job.status.active) >= self._max_active:
                raise ReportBusy
            if current is not None:
                del self._jobs[current.id]
            job = Job(
                id=secrets.token_urlsafe(ID_BYTES),
                user_id=user_id,
                year=year,
                status=Status.PENDING,
                created_at=self._clock(),
            )
            self._jobs = {**self._jobs, job.id: job}
            self._by_user = {**self._by_user, user_id: job.id}
        self._pool().submit(self._run, app, job.id)
        return job, True

    # ---- running -----------------------------------------------------------------------------
    def _run(self, app: Flask, job_id: str) -> None:
        job = self._update(job_id, status=Status.RUNNING)
        try:
            report = self._runner(app, job.user_id, job.year)
        except AssistantError as exc:
            self._finish(job_id, error=exc.message)
        except Exception as exc:  # never show or log the details: they can hold financial data
            logger.error("%s job failed (%s.%s)", REPORT_FEATURE, type(exc).__module__, type(exc).__qualname__)
            self._finish(job_id, error=REPORT_UNAVAILABLE_MESSAGE)
        else:
            self._finish(job_id, report=report)

    def _finish(self, job_id: str, *, report: Report | None = None, error: str | None = None) -> None:
        status = Status.DONE if report is not None else Status.FAILED
        self._update(job_id, status=status, report=report, error=error, finished_at=self._clock())

    def _update(self, job_id: str, **changes) -> Job:
        with self._lock:
            job = replace(self._jobs[job_id], **changes)
            self._jobs = {**self._jobs, job_id: job}
            return job

    def _forget_expired(self) -> None:
        """Call with the lock held. Active jobs are never forgotten."""
        now = self._clock()
        expired = {
            job.id
            for job in self._jobs.values()
            if job.finished_at is not None and now - job.finished_at > self._max_age
        }
        if expired:
            self._jobs = {key: job for key, job in self._jobs.items() if key not in expired}
            self._by_user = {user: key for user, key in self._by_user.items() if key not in expired}

    def _pool(self):
        with self._lock:
            if self._executor is None:
                self._executor = ThreadPoolExecutor(max_workers=self._workers, thread_name_prefix="yearly-report")
            return self._executor


def get_store() -> JobStore:
    """This app's job store, created on first use."""
    store = current_app.extensions.get(EXTENSION)
    if store is None:
        from .runner import run_report

        store = current_app.extensions.setdefault(EXTENSION, JobStore(run_report))
    return store
