"""AI edits of a photo: ask for one, watch it run, stop it.

Asking only checks and queues (app/models/edits.py); app/core/edit_queue.py
runs it, and every result becomes a version of the photo as it arrives. So
the reply is the job, and the page asks GET /api/edits/{edit_id} until its
state is no longer queued or running.

Everything that can be known up front is checked here, so a request that
cannot run is a 4xx at once rather than a failed job a moment later: the
photo and version are yours, the service and model exist, the prompt fits,
there is a key, and the allowance covers it. The allowance is only taken
when the job starts, so the check here can be beaten by edits running at the
same moment, and then the job fails with the same words.
"""
from __future__ import annotations

from typing import Annotated, ClassVar, Literal

import msgspec
from msgspec import Meta
from starlette.requests import Request

from app.apidocs import PATH, Reply, route
from app.apidocs import Request as RequestType
from app.core.logs import KIND_ADMIN
from app.core.security import actor_from
from app.models import ai_keys, compose, edits, people, presets, to_iso
from app.models import photos as photo_models
from app.providers import run as ai_run
from app.routes.helpers import DateTime, Refused, get_store
from app.routes.logs import audit
from app.routes.mcp_tools import files_on
from app.routes.photos import Box, InputRef, PhotoPath, _mine, source_version


class EditJob(Reply):
    api_name: ClassVar[str] = "EditJob"
    id: str
    photo_id: str
    parent_id: Annotated[str, Meta(description="The version the edit starts from; every result is a child of it.")]
    provider: str
    model: str
    prompt: str
    count: Annotated[int, Meta(description="Results asked for.")]
    preset_id: Annotated[str, Meta(description="The preset its prompt came from, or empty.")]
    state: Annotated[
        Literal["queued", "running", "done", "failed", "cancelled"],
        Meta(description="done: at least one result came; failed: none did (error says why); cancelled: stopped before any."),
    ]
    made: Annotated[list[str], Meta(description="The versions made so far, in order.")]
    failures: Annotated[list[str], Meta(description="What went wrong with results that did not come, one line each.")]
    error: Annotated[str, Meta(description="Why it failed; empty unless state is failed.")]
    error_kind: Annotated[
        str,
        Meta(description="key, billing, refused, busy, failed, photo, interrupted, or empty. refused means the service would not make that picture."),
    ]
    source: Annotated[Literal["own", "server", "none", ""], Meta(description="Whose key it used: yours, the shared one (counted), none needed; empty before it starts.")]
    stopping: Annotated[bool, Meta(description="Asked to stop: it ends after the result it is waiting for.")]
    mode: Annotated[str, Meta(description="Empty for a plain edit; insert, blend or cutout (see photos_edit).")]
    inputs: list[InputRef]
    box: Box | None
    person_id: str
    created_at: DateTime
    started_at: DateTime | None
    finished_at: DateTime | None


def job_row(job: edits.Job) -> EditJob:
    return EditJob(
        id=job.id,
        photo_id=job.photo_id,
        parent_id=job.parent_id,
        provider=job.provider,
        model=job.model,
        prompt=job.prompt,
        count=job.count,
        preset_id=job.preset_id,
        state=job.state,  # type: ignore[arg-type]
        made=job.made,
        failures=job.failures,
        error=job.error,
        error_kind=job.error_kind,
        source=job.source,  # type: ignore[arg-type]
        stopping=job.stop and not job.finished,
        mode=job.mode,
        inputs=[msgspec.convert(each, InputRef) for each in job.inputs],
        box=None if job.box is None else msgspec.convert(job.box, Box),
        person_id=job.person_id,
        created_at=to_iso(job.created_at),
        started_at=to_iso(job.started_at),
        finished_at=to_iso(job.finished_at),
    )


class StartEdit(PhotoPath):
    version_id: Annotated[str, Meta(min_length=1, max_length=64, description="The version to edit from (photos_get lists them).")]
    provider: Annotated[str, Meta(min_length=1, max_length=40, description="A service id from GET /api/ai (ai_services).")]
    model: Annotated[str, Meta(min_length=1, max_length=120, description="One of that service's model ids.")]
    prompt: Annotated[str, Meta(max_length=ai_run.PROMPT_MAX, description="What to change, in plain words. PhotoCraft's fixes take none.")] = ""
    count: Annotated[int, Meta(ge=1, le=ai_run.RESULTS_MAX, description="How many results to make side by side, each its own version.")] = 1
    preset_id: Annotated[str, Meta(max_length=64, description="The preset the prompt came from, to remember it; optional.")] = ""
    mode: Annotated[
        Literal["", "insert", "blend", "cutout", "swap"],
        Meta(description="insert: add the person in inputs[0] inside box (prompt is optional extra words); blend: match "
             "the lighting of a person placed by hand inside box; cutout: remove the background (a cutout model, no "
             "prompt); swap: replace the face inside box with the same person's face from inputs[0]. Empty for a plain edit."),
    ] = ""
    inputs: Annotated[
        list[InputRef], Meta(max_length=edits.MAX_INPUTS, description="Other versions of your photos to use: for insert, the person."),
    ] = []
    box: Annotated[Box | None, Meta(description="For insert and blend: where the person goes or is.")] = None
    person_id: Annotated[str, Meta(max_length=64, description="For insert and swap: who it is, from GET /api/people. Their best faces and description go with the edit, and each result is scored by how much it looks like them.")] = ""


@route(
    "POST /api/photos/{photo_id}/edits", summary="Edit a photo with AI",
    tag="Edits", feature="files", status=201, errors=(409,),
    description="Queue an AI edit of one version of a photo. It runs in the background: each result becomes a "
    "new version made from version_id as it arrives, and the first becomes the one the photo opens on. Ask "
    "GET /api/edits/{edit_id} for its progress. Edits on the shared keys count against your monthly allowance, "
    "one per result; results that fail are handed back.",
    reply_description="Created: queued",
    mcp_note="Poll edits_get every few seconds until state is done, failed or cancelled; a result takes from a few "
    "seconds to a couple of minutes. made lists the new versions.",
    mcp="photos_edit", enabled=files_on,
)
def start_edit(request: Request, body: StartEdit) -> EditJob:
    store = get_store(request)
    user_id = actor_from(request).user.id
    photo = _mine(request, body.photo_id)
    if photo.version(body.version_id) is None:
        raise Refused(404, str(photo_models.NoSuchVersionError()))
    if body.mode == edits.MODE_INSERT and (not body.inputs or body.box is None):
        raise Refused(400, "pick the person to add and where they go")
    if body.mode == edits.MODE_BLEND and body.box is None:
        raise Refused(400, "say where the person to blend in is")
    if body.mode == edits.MODE_SWAP and (not body.inputs or body.box is None):
        raise Refused(400, "pick the face to swap in and the face it replaces")
    if body.person_id:
        try:
            people.mine(store, user_id, body.person_id)
        except people.PeopleError as error:
            raise Refused(404, str(error)) from None
    for each in body.inputs:
        source_version(request, each)
    box = None if body.box is None else msgspec.to_builtins(body.box)
    try:
        cutout = body.mode == edits.MODE_CUTOUT
        provider, model, _ = ai_run.check_request(store, body.provider, body.model, body.prompt or "-", 1, body.count, cutout)
        full, guide = compose.plan(body.mode, body.prompt, box, len(body.inputs), model.max_images)
        ai_run.check_request(store, body.provider, body.model, full, 1 + len(body.inputs) + guide, body.count, cutout)
        prompt = body.prompt.strip()
        choice = ai_keys.choose(store, user_id, provider.id, provider.needs_key, provider.label)
    except ai_run.EditError as error:
        raise Refused(400, str(error)) from None
    except ai_keys.NoServiceError as error:
        raise Refused(409, str(error)) from None
    if choice.source == ai_keys.SOURCE_SERVER:
        limit = ai_keys.monthly_limit(store, user_id)
        if limit is not None:
            left = max(0, limit - ai_keys.used(store, user_id))
            if left < body.count:
                raise Refused(409, str(ai_keys.AllowanceUsedError(limit, body.count, left)))
    preset_id = body.preset_id if body.preset_id and presets.get_preset(store, body.preset_id) else ""
    try:
        job = edits.create_job(
            store, user_id, photo.id, body.version_id, provider.id, body.model, prompt, body.count, preset_id,
            mode=body.mode, inputs=[msgspec.to_builtins(each) for each in body.inputs], box=box, person_id=body.person_id,
        )
    except edits.TooManyEditsError as error:
        raise Refused(409, str(error)) from None
    # Named by its scope too: the queue runs it in this request's database.
    request.app.state.edits.submit(store.scope, job.id)
    audit(request, KIND_ADMIN, "AI edit asked for", {"photo_id": photo.id, "edit_id": job.id, "provider": provider.id, "count": body.count, "mode": body.mode})
    return job_row(job)


class EditsReply(Reply):
    api_name: ClassVar[str] = "EditJobs"
    edits: Annotated[list[EditJob], Meta(description=f"Newest first: the last {edits.RECENT}, and any still running.")]


@route(
    "GET /api/photos/{photo_id}/edits", summary="A photo's recent AI edits",
    tag="Edits", feature="files",
    description=f"The photo's latest AI edits, newest first: the last {edits.RECENT}, plus any still queued or running.",
    mcp="photos_edits", read_only=True, enabled=files_on,
)
def photo_edits(request: Request, body: PhotoPath) -> EditsReply:
    photo = _mine(request, body.photo_id)
    jobs = edits.recent_jobs(get_store(request), actor_from(request).user.id, photo.id)
    return EditsReply(edits=[job_row(job) for job in jobs])


class EditPath(RequestType):
    edit_id: Annotated[str, PATH, Meta(description="The edit's id, from photos_edit or photos_edits.")]


def _my_job(request: Request, edit_id: str) -> edits.Job:
    job = edits.get_job(get_store(request), edit_id)
    if job is None or job.user_id != actor_from(request).user.id:
        raise Refused(404, str(edits.NoSuchEditError()))
    return job


@route(
    "GET /api/edits/{edit_id}", summary="An AI edit's progress",
    tag="Edits", feature="files",
    description="Where an edit is: queued, running (made lists the results so far), or finished.",
    mcp="edits_get", read_only=True, enabled=files_on,
)
def get_edit(request: Request, body: EditPath) -> EditJob:
    return job_row(_my_job(request, body.edit_id))


@route(
    "POST /api/edits/{edit_id}/cancel", summary="Stop an AI edit",
    tag="Edits", feature="files", errors=(409,),
    description="A queued edit ends now. A running one stops after the result it is waiting for, and keeps the "
    "results it has; results it does not make are handed back to your allowance.",
    mcp="edits_cancel", enabled=files_on,
)
def cancel_edit(request: Request, body: EditPath) -> EditJob:
    _my_job(request, body.edit_id)
    try:
        job = edits.cancel(get_store(request), body.edit_id, actor_from(request).user.id)
    except edits.NoSuchEditError as error:
        raise Refused(404, str(error)) from None
    except edits.FinishedError as error:
        raise Refused(409, str(error)) from None
    return job_row(job)
