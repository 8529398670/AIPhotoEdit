"""AI edits as background jobs: one record per request, from asking to done.

An AI service takes from a few seconds to a minute or two per result, so an
edit never runs inside the request. The request adds a job here (queued),
app/core/edit_queue.py runs it on a worker thread (running), and each result
becomes a version of the photo the moment it arrives, so the page shows it
before the rest are done. The page asks for the job every second or two while
it is unfinished; that is the live progress.

A job ends done (at least one result; failures lists what went wrong with any
that did not come), failed (none came: error says why, error_kind is one of
app/providers/base's FAIL_* or "photo"), or cancelled (stopped before it
started; a running job asked to stop ends done with what it had, or cancelled
if it had nothing). A server stopped mid-job leaves it running in the database:
the next start marks it failed (interrupted) and hands back the allowance its
missing results held.

Records stay KEEP_DAYS, for the page's list of recent edits.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta

from app.core import encryption
from app.core.db import BUCKET_EDITS, Record, Store
from app.models import from_iso, to_iso, utc_now

QUEUED = "queued"
RUNNING = "running"
DONE = "done"
FAILED = "failed"
CANCELLED = "cancelled"
UNFINISHED = (QUEUED, RUNNING)

# Unfinished edits one person may have at once: enough for "more like this"
# on one photo while another runs, not enough to queue up a month's allowance
# by accident.
MAX_ACTIVE = 3
KEEP_DAYS = 30
RECENT = 10

# What an edit is for, beyond its prompt (app/models/compose.py): a plain
# edit, a person added (insert), a placed person blended in, or a cutout.
MODE_PLAIN = ""
MODE_INSERT = "insert"
MODE_BLEND = "blend"
MODE_CUTOUT = "cutout"
# One face in the photo swapped for the same person's face from another
# photo (a better smile): inputs[0] is that photo, box the face to replace.
MODE_SWAP = "swap"
MODES = (MODE_PLAIN, MODE_INSERT, MODE_BLEND, MODE_CUTOUT, MODE_SWAP)
# Other photos one edit may use besides the one being edited.
MAX_INPUTS = 3

KIND_INTERRUPTED = "interrupted"
KIND_PHOTO = "photo"


class EditJobError(Exception):
    """A rule saying no. The message is shown as it is."""


class NoSuchEditError(EditJobError):
    def __init__(self) -> None:
        super().__init__("no such edit")


class TooManyEditsError(EditJobError):
    def __init__(self) -> None:
        super().__init__(f"you already have {MAX_ACTIVE} edits running: wait for one to finish")


class FinishedError(EditJobError):
    def __init__(self) -> None:
        super().__init__("that edit has already finished")


@dataclass
class Job:
    id: str
    user_id: int
    photo_id: str
    parent_id: str
    provider: str
    model: str
    prompt: str
    count: int
    created_at: datetime
    state: str = QUEUED
    preset_id: str = ""
    # Whose key it used (own, server, none) and the month its allowance came
    # from ("" when none was taken), once it has started.
    source: str = ""
    month: str = ""
    made: list[str] = field(default_factory=list)
    failures: list[str] = field(default_factory=list)
    error: str = ""
    error_kind: str = ""
    stop: bool = False
    started_at: datetime | None = None
    finished_at: datetime | None = None
    mode: str = MODE_PLAIN
    # Other versions it uses, each {"photo_id", "version_id"}: the person to
    # add. box is where they go, {"x", "y", "w", "h"} as fractions, or None.
    inputs: list[dict] = field(default_factory=list)
    box: dict | None = None
    # A person from People (app/models/people.py) being added or fixed: their
    # best faces and description go with the edit, and each result is scored
    # by how much its face there looks like them.
    person_id: str = ""

    @property
    def finished(self) -> bool:
        return self.state not in UNFINISHED

    def to_record(self) -> Record:
        return {
            "id": self.id,
            "user_id": self.user_id,
            "photo_id": self.photo_id,
            "parent_id": self.parent_id,
            "provider": self.provider,
            "model": self.model,
            "prompt": self.prompt,
            "count": self.count,
            "created_at": to_iso(self.created_at),
            "state": self.state,
            "preset_id": self.preset_id,
            "source": self.source,
            "month": self.month,
            "made": list(self.made),
            "failures": list(self.failures),
            "error": self.error,
            "error_kind": self.error_kind,
            "stop": self.stop,
            "started_at": to_iso(self.started_at),
            "finished_at": to_iso(self.finished_at),
            "mode": self.mode,
            "inputs": [dict(each) for each in self.inputs],
            "box": None if self.box is None else dict(self.box),
            "person_id": self.person_id,
        }

    @classmethod
    def from_record(cls, record: Record) -> "Job":
        return cls(
            id=record["id"],
            user_id=record["user_id"],
            photo_id=record["photo_id"],
            parent_id=record["parent_id"],
            provider=record["provider"],
            model=record["model"],
            prompt=record["prompt"],
            count=record["count"],
            created_at=from_iso(record["created_at"]),
            state=record.get("state", QUEUED),
            preset_id=record.get("preset_id", ""),
            source=record.get("source", ""),
            month=record.get("month", ""),
            made=list(record.get("made") or []),
            failures=list(record.get("failures") or []),
            error=record.get("error", ""),
            error_kind=record.get("error_kind", ""),
            stop=bool(record.get("stop")),
            started_at=from_iso(record.get("started_at")),
            finished_at=from_iso(record.get("finished_at")),
            mode=record.get("mode", MODE_PLAIN),
            inputs=[dict(each) for each in record.get("inputs") or []],
            box=record.get("box"),
            person_id=record.get("person_id", ""),
        )


def create_job(
    store: Store, user_id: int, photo_id: str, parent_id: str, provider: str, model: str, prompt: str, count: int, preset_id: str = "",
    mode: str = MODE_PLAIN, inputs: list[dict] | None = None, box: dict | None = None, person_id: str = "",
) -> Job:
    """A queued job. The count of unfinished ones is checked in the same
    transaction that adds it, so two quick requests cannot both pass."""
    job = Job(
        id=encryption.url_token(12), user_id=user_id, photo_id=photo_id, parent_id=parent_id,
        provider=provider, model=model, prompt=prompt, count=count, created_at=utc_now(), preset_id=preset_id,
        mode=mode, inputs=list(inputs or []), box=box, person_id=person_id,
    )
    with store.transaction() as transaction:
        active = sum(
            1 for _, record in transaction.all(BUCKET_EDITS)
            if record["user_id"] == user_id and record.get("state") in UNFINISHED
        )
        if active >= MAX_ACTIVE:
            raise TooManyEditsError()
        transaction.put(BUCKET_EDITS, job.id, job.to_record())
    return job


def get_job(store: Store, job_id: str) -> Job | None:
    record = store.get(BUCKET_EDITS, job_id)
    return None if record is None else Job.from_record(record)


def recent_jobs(store: Store, user_id: int, photo_id: str, limit: int = RECENT) -> list[Job]:
    """A photo's latest edits, newest first; every unfinished one is included
    however many there are."""
    jobs = [Job.from_record(record) for _, record in store.all(BUCKET_EDITS)]
    jobs = [job for job in jobs if job.user_id == user_id and job.photo_id == photo_id]
    jobs.sort(key=lambda job: job.created_at, reverse=True)
    return [job for index, job in enumerate(jobs) if index < limit or not job.finished]


def unfinished(store: Store) -> list[Job]:
    jobs = [Job.from_record(record) for _, record in store.all(BUCKET_EDITS)]
    return sorted((job for job in jobs if not job.finished), key=lambda job: job.created_at)


def _change(store: Store, job_id: str, mutate) -> Job:  # noqa: ANN001
    def apply(record: Record) -> None:
        job = Job.from_record(record)
        mutate(job)
        record.clear()
        record.update(job.to_record())

    record = store.update_value(BUCKET_EDITS, job_id, apply)
    if record is None:
        raise NoSuchEditError()
    return Job.from_record(record)


def start(store: Store, job_id: str) -> Job:
    def mutate(job: Job) -> None:
        job.state = RUNNING
        job.started_at = utc_now()

    return _change(store, job_id, mutate)


def started(store: Store, job_id: str, source: str, month: str) -> Job:
    def mutate(job: Job) -> None:
        job.source, job.month = source, month

    return _change(store, job_id, mutate)


def add_result(store: Store, job_id: str, version_id: str) -> Job:
    def mutate(job: Job) -> None:
        job.made.append(version_id)

    return _change(store, job_id, mutate)


def finish(store: Store, job_id: str, failures: list[str], error: str = "", error_kind: str = "") -> Job:
    """Done with what it made, or failed with error, or cancelled when it was
    stopped and made nothing."""

    def mutate(job: Job) -> None:
        job.failures = failures
        job.finished_at = utc_now()
        if job.made:
            # What stopped it part way is one more thing that went wrong.
            job.state = DONE
            if error:
                job.failures.append(error)
        elif job.stop and not error:
            job.state = CANCELLED
        else:
            job.state = FAILED
            job.error, job.error_kind = error or "no result came back", error_kind

    return _change(store, job_id, mutate)


def cancel(store: Store, job_id: str, user_id: int) -> Job:
    """A queued job ends now; a running one stops after the result it is
    waiting for, keeping what it has."""

    def mutate(job: Job) -> None:
        if job.user_id != user_id:
            raise NoSuchEditError()
        if job.finished:
            raise FinishedError()
        job.stop = True
        if job.state == QUEUED:
            job.state = CANCELLED
            job.finished_at = utc_now()

    return _change(store, job_id, mutate)


def stopping(store: Store, job_id: str) -> bool:
    record = store.get(BUCKET_EDITS, job_id)
    return record is None or bool(record.get("stop"))


def interrupted(store: Store, job_id: str) -> Job:
    """A job the server stopped under: ended, with nothing more to come."""

    def mutate(job: Job) -> None:
        job.finished_at = utc_now()
        job.state = DONE if job.made else FAILED
        if not job.made:
            job.error, job.error_kind = "the server restarted before it finished: try again", KIND_INTERRUPTED

    return _change(store, job_id, mutate)


def sweep_edits(store: Store) -> int:
    """Finished jobs older than KEEP_DAYS."""
    cutoff = utc_now() - timedelta(days=KEEP_DAYS)
    removed = 0
    for key, record in store.all(BUCKET_EDITS):
        finished_at = from_iso(record.get("finished_at"))
        if record.get("state") not in UNFINISHED and finished_at is not None and finished_at < cutoff:
            store.delete(BUCKET_EDITS, key)
            removed += 1
    return removed


def _register() -> None:
    from app.models.user_data import register_user_data_not_copied

    register_user_data_not_copied("ai_edits", "a log of AI requests: what they made is already in the copied photos' versions")


_register()
