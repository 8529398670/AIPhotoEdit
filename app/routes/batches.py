"""Batches: folders and image files on the server's own disk, scanned for
people (app/models/batches.py, scanned by app/core/batch_queue.py), and a
person's photos pulled out of them as a copy in a folder or a zip.

Owner only, from a browser session, and only on a server that is not in a
container: a path here is a path on the machine the server runs on, so only
whoever runs that machine may name one (RequireBatches).
"""
from __future__ import annotations

import mimetypes
import os
import zipfile
from collections.abc import Iterator
from typing import Annotated, ClassVar, Literal

from msgspec import Meta
from starlette.requests import Request
from starlette.responses import FileResponse, Response, StreamingResponse

from app.apidocs import OWNER, PATH, Reply, route
from app.apidocs import Request as RequestType
from app.core import batch_queue
from app.core.security import Guard, actor_from
from app.models import batches as models
from app.models import people
from app.models import to_iso
from app.routes.helpers import Refused, get_config, get_store, not_found, run

# Images shown for a person: those grouped as them, and others whose best
# face is at least this like them, for the closeness slider to pick from.
LIKENESS_FLOOR = 0.2


class RequireBatches(Guard):
    """404 unless the server is outside a container and photos are on."""

    statuses = (404,)

    def refuse(self, request: Request) -> Response | None:
        if batch_queue.available() and get_config(request).files.enabled:
            return None
        return not_found("not found")


class BatchRow(Reply):
    api_name: ClassVar[str] = "Batch"
    id: str
    name: str
    sources: Annotated[list[str], Meta(description="Folders (searched with everything under them) and image files.")]
    people_scope: Annotated[str, Meta(description="account: its people are the account's; batch: its own.")]
    status: Annotated[str, Meta(description="idle, queued, scanning, done or failed.")]
    error: str
    total: Annotated[int, Meta(description="Images the scan under way (or last) had to look at.")]
    done: Annotated[int, Meta(description="How many of those it has looked at.")]
    images: Annotated[int, Meta(description="Images found under its sources.")]
    faces: int
    scanned_at: str
    created_at: str


class BatchPerson(Reply):
    api_name: ClassVar[str] = "BatchPerson"
    id: str
    name: Annotated[str, Meta(description="Empty for someone not named yet.")]
    faces: Annotated[int, Meta(description="Their faces in this batch.")]
    images: Annotated[int, Meta(description="Images of this batch they are in.")]
    cover: Annotated[str, Meta(description="A face id of theirs to show (GET /api/faces/{face_id}/crop).")]
    account_wide: Annotated[bool, Meta(description="One of the account's people, not this batch's own.")]


class BatchesReply(Reply):
    api_name: ClassVar[str] = "Batches"
    on: Annotated[bool, Meta(description="Whether faces are being found on this server.")]
    off_reason: str
    batches: list[BatchRow]


class BatchReply(Reply):
    api_name: ClassVar[str] = "BatchDetail"
    batch: BatchRow
    people: Annotated[list[BatchPerson], Meta(description="Named people A-Z, then the rest, most faces first.")]


class BatchImageRow(Reply):
    api_name: ClassVar[str] = "BatchImage"
    id: str
    name: str
    path: str
    width: int
    height: int
    likeness: Annotated[float, Meta(description="How much the face in it most like the person looks like them (about 0.4 and up is them).")]
    grouped: Annotated[bool, Meta(description="One of its faces is grouped as them.")]


class BatchPersonReply(Reply):
    api_name: ClassVar[str] = "BatchPersonImages"
    person: BatchPerson
    images: Annotated[list[BatchImageRow], Meta(description="Grouped as them or at least a little like them, most alike first.")]
    match: Annotated[float, Meta(description="The likeness at which a face is taken as them.")] = people.MATCH


def _batch_row(batch: models.Batch) -> BatchRow:
    return BatchRow(
        id=batch.id, name=batch.name, sources=batch.sources, people_scope=batch.people_scope, status=batch.status,
        error=batch.error, total=batch.total, done=batch.done, images=batch.images, faces=batch.faces,
        scanned_at=to_iso(batch.scanned_at) if batch.scanned_at else "", created_at=to_iso(batch.created_at),
    )


def _refusal(error: Exception) -> Refused:
    if isinstance(error, (models.NoSuchBatchError, models.NoSuchImageError, people.NoSuchPersonError)):
        return Refused(404, str(error))
    return Refused(400, str(error))


def _user(request: Request) -> int:
    return actor_from(request).user.id


def _mine(request: Request, batch_id: str) -> models.Batch:
    try:
        return models.mine(get_store(request), _user(request), batch_id)
    except models.BatchError as error:
        raise _refusal(error) from None


def _person_row(person: people.Person, here: list[people.FaceRecord]) -> BatchPerson:
    kept = [face for face in here if not face.ignored] or here
    cover = max(kept, key=lambda face: face.quality).id if kept else ""
    return BatchPerson(
        id=person.id, name=person.name, faces=len([face for face in here if not face.ignored]),
        images=len({face.photo_id for face in here}), cover=cover, account_wide=not person.scope,
    )


def _detail(request: Request, batch_id: str) -> BatchReply:
    store = get_store(request)
    user_id = _user(request)
    batch = _mine(request, batch_id)
    here: dict[str, list[people.FaceRecord]] = {}
    for face in people.faces_of_user(store, user_id):
        if face.batch_id == batch.id and face.person_id:
            here.setdefault(face.person_id, []).append(face)
    rows = []
    for person in people.people_of_user(store, user_id):
        if person.id in here and not person.hidden:
            rows.append(_person_row(person, here[person.id]))
    rows.sort(key=lambda row: (not row.name, row.name.lower() if row.name else "", -row.faces))
    return BatchReply(batch=_batch_row(batch), people=rows)


def _nudge(request: Request) -> None:
    queue = getattr(request.app.state, "batches", None)
    if queue is not None:
        queue.nudge()


@route(
    "GET /api/batches", summary="Batches",
    tag="Batches", role=OWNER, feature="files", use=[RequireBatches],
    description="Your batches: folders and image files on this server's disk scanned for people, newest first.",
)
async def list_batches(request: Request) -> BatchesReply:
    return await run(_list, request)


def _list(request: Request) -> BatchesReply:
    faces = request.app.state.faces
    return BatchesReply(
        on=faces.on, off_reason=faces.off_reason,
        batches=[_batch_row(batch) for batch in models.list_batches(get_store(request), _user(request))],
    )


class NewBatch(RequestType):
    name: Annotated[str, Meta(min_length=1, max_length=models.NAME_MAX)]
    sources: Annotated[list[str], Meta(max_length=models.SOURCES_MAX, description="Whole paths of folders and image files on this server.")] = []
    people_scope: Literal["account", "batch"] = "account"


@route(
    "POST /api/batches", summary="New batch",
    tag="Batches", role=OWNER, feature="files", use=[RequireBatches], status=201,
    description="A batch of folders and image files, scanned for people in the background straight away.",
    reply_description="Created",
)
async def create_batch(request: Request, body: NewBatch) -> BatchReply:
    def work() -> BatchReply:
        try:
            batch = models.create_batch(get_store(request), _user(request), body.name, body.sources, body.people_scope)
        except models.BatchError as error:
            raise _refusal(error) from None
        _nudge(request)
        return _detail(request, batch.id)

    return await run(work)


class BatchPath(RequestType):
    batch_id: Annotated[str, PATH, Meta(description="A batch's id, from GET /api/batches.")]


@route(
    "GET /api/batches/{batch_id}", summary="A batch",
    tag="Batches", role=OWNER, feature="files", use=[RequireBatches],
    description="One batch, how its scan is going, and the people found in it.",
)
async def get_batch(request: Request, body: BatchPath) -> BatchReply:
    return await run(_detail, request, body.batch_id)


class BatchChange(BatchPath):
    name: Annotated[str, Meta(max_length=models.NAME_MAX)] | None = None
    sources: Annotated[list[str], Meta(max_length=models.SOURCES_MAX)] | None = None
    people_scope: Annotated[Literal["account", "batch"] | None, Meta(description="Changing it forgets the batch's faces and people and scans again.")] = None


@route(
    "POST /api/batches/{batch_id}", summary="Change a batch",
    tag="Batches", role=OWNER, feature="files", use=[RequireBatches],
    description="Rename it, change its folders and files, or whose its people are. Only the fields given change; "
    "new sources or another people scope scan again.",
)
async def update_batch(request: Request, body: BatchChange) -> BatchReply:
    def work() -> BatchReply:
        try:
            with request.app.state.faces.lock:
                models.update_batch(get_store(request), _user(request), body.batch_id, body.name, body.sources, body.people_scope)
        except models.BatchError as error:
            raise _refusal(error) from None
        _nudge(request)
        return _detail(request, body.batch_id)

    return await run(work)


@route(
    "POST /api/batches/{batch_id}/scan", summary="Scan a batch again",
    tag="Batches", role=OWNER, feature="files", use=[RequireBatches],
    description="Looks through its folders again: new and changed images are scanned, and gone ones forgotten.",
)
async def scan_batch(request: Request, body: BatchPath) -> BatchReply:
    def work() -> BatchReply:
        try:
            models.queue_scan(get_store(request), _user(request), body.batch_id)
        except models.BatchError as error:
            raise _refusal(error) from None
        _nudge(request)
        return _detail(request, body.batch_id)

    return await run(work)


@route(
    "POST /api/batches/{batch_id}/delete", summary="Delete a batch",
    tag="Batches", role=OWNER, feature="files", use=[RequireBatches],
    description="Forgets the batch, its images and faces, and the people that were its own. Nothing on disk is touched.",
)
async def delete_batch(request: Request, body: BatchPath) -> BatchesReply:
    def work() -> BatchesReply:
        try:
            with request.app.state.faces.lock:
                models.delete_batch(get_store(request), _user(request), body.batch_id)
        except models.BatchError as error:
            raise _refusal(error) from None
        return _list(request)

    return await run(work)


class BatchPersonPath(BatchPath):
    person_id: Annotated[str, PATH, Meta(description="A person's id, from GET /api/batches/{batch_id}.")]


@route(
    "GET /api/batches/{batch_id}/people/{person_id}", summary="A person's images in a batch",
    tag="Batches", role=OWNER, feature="files", use=[RequireBatches],
    description="The images of the batch grouped as this person, and those whose faces are at least a little "
    "like them, most alike first, to pick what to pull out.",
)
async def person_images(request: Request, body: BatchPersonPath) -> BatchPersonReply:
    def work() -> BatchPersonReply:
        store = get_store(request)
        user_id = _user(request)
        batch = _mine(request, body.batch_id)
        try:
            person = people.mine(store, user_id, body.person_id)
        except people.PeopleError as error:
            raise _refusal(error) from None
        every = people.faces_of_user(store, user_id)
        theirs = [face for face in every if face.person_id == person.id and not face.ignored]
        middle = people.centre(theirs)
        best: dict[str, tuple[float, bool]] = {}
        for face in every:
            if face.batch_id != batch.id or face.ignored:
                continue
            grouped = face.person_id == person.id
            value = 1.0 if grouped and not theirs else people.score(theirs, person.match_by, face.embedding, middle)
            old = best.get(face.photo_id, (-1.0, False))
            best[face.photo_id] = (max(old[0], value), old[1] or grouped)
        rows = []
        for image in models.images_of(store, batch.id):
            value, grouped = best.get(image.id, (-1.0, False))
            if grouped or value >= LIKENESS_FLOOR:
                rows.append(BatchImageRow(id=image.id, name=image.name, path=image.path, width=image.width,
                                          height=image.height, likeness=round(value, 3), grouped=grouped))
        rows.sort(key=lambda row: (not row.grouped, -row.likeness))
        here = [face for face in every if face.batch_id == batch.id and face.person_id == person.id]
        return BatchPersonReply(person=_person_row(person, here), images=rows)

    return await run(work)


class PersonPath(RequestType):
    person_id: Annotated[str, PATH, Meta(description="A person's id.")]


@route(
    "POST /api/people/{person_id}/account-wide", summary="Make a batch's person account-wide",
    tag="Batches", role=OWNER, feature="files", use=[RequireBatches],
    description="Someone of one batch's own people joins the account's people: from now on their faces are "
    "grouped with your photos' and every other batch's. Merge them with someone you already have on People "
    "if they are the same.",
)
async def account_wide(request: Request, body: PersonPath) -> BatchPerson:
    def work() -> BatchPerson:
        store = get_store(request)
        user_id = _user(request)
        try:
            with request.app.state.faces.lock:
                person = people.make_account_wide(store, user_id, body.person_id)
        except people.PeopleError as error:
            raise _refusal(error) from None
        here = [face for face in people.faces_of_user(store, user_id) if face.person_id == person.id and face.batch_id]
        return _person_row(person, here)

    return await run(work)


class ImagePath(RequestType):
    image_id: Annotated[str, PATH, Meta(description="A batch image's id.")]


@route(
    "GET /api/batch-images/{image_id}/thumb", summary="A batch image's thumbnail",
    tag="Batches", role=OWNER, feature="files", use=[RequireBatches], reply_type="image/jpeg",
    description="A small JPEG of the image, made when it was scanned.",
    reply_description="The image",
)
async def image_thumb(request: Request, body: ImagePath) -> Response:
    def work() -> bytes:
        store = get_store(request)
        try:
            image = models.my_image(store, _user(request), body.image_id)
        except models.BatchError as error:
            raise _refusal(error) from None
        data = models.thumb_of(store, image.id)
        if not data:
            raise Refused(404, "no thumbnail")
        return data

    data = await run(work)
    return Response(data, media_type="image/jpeg", headers={"Cache-Control": "private, no-store"})


@route(
    "GET /api/batch-images/{image_id}/full", summary="A batch image",
    tag="Batches", role=OWNER, feature="files", use=[RequireBatches], reply_type="image/*",
    description="The image file itself, read from where it is on disk.",
    reply_description="The image",
)
async def image_full(request: Request, body: ImagePath) -> Response:
    def work() -> models.BatchImage:
        try:
            image = models.my_image(get_store(request), _user(request), body.image_id)
        except models.BatchError as error:
            raise _refusal(error) from None
        if not os.path.isfile(image.path):
            raise Refused(404, "that image is no longer there")
        return image

    image = await run(work)
    kind = mimetypes.guess_type(image.path)[0] or "application/octet-stream"
    return FileResponse(image.path, media_type=kind, headers={"Cache-Control": "private, no-store"},
                        content_disposition_type="inline")


class Pick(BatchPath):
    image_ids: Annotated[list[str], Meta(min_length=1, max_length=10000, description="Images of this batch, in the order to number them.")]


class Export(Pick):
    folder: Annotated[str, Meta(min_length=1, max_length=models.PATH_MAX, description="The whole path of the folder to copy into; made if it is not there.")]


class ExportReply(Reply):
    api_name: ClassVar[str] = "BatchExport"
    folder: str
    copied: Annotated[int, Meta(description="Files copied; one already there by the same name is left alone.")]


@route(
    "POST /api/batches/{batch_id}/export", summary="Copy images to a folder",
    tag="Batches", role=OWNER, feature="files", use=[RequireBatches],
    description="Copies the images into a folder on this server, numbered in the order given (001_name.jpg).",
)
async def export_images(request: Request, body: Export) -> ExportReply:
    def work() -> ExportReply:
        try:
            folder, copied = models.export(get_store(request), _user(request), body.batch_id, body.image_ids, body.folder)
        except models.BatchError as error:
            raise _refusal(error) from None
        return ExportReply(folder=folder, copied=copied)

    return await run(work)


class Zip(Pick):
    name: Annotated[str, Meta(max_length=80, description="The zip's name, without .zip.")] = "photos"


@route(
    "POST /api/batches/{batch_id}/zip", summary="Download images as a zip",
    tag="Batches", role=OWNER, feature="files", use=[RequireBatches], reply_type="application/zip",
    description="The images as one zip, numbered in the order given (001_name.jpg), sent as it is made.",
    reply_description="The zip",
)
async def zip_images(request: Request, body: Zip) -> Response:
    def work() -> list[models.BatchImage]:
        try:
            return models.chosen_images(get_store(request), _user(request), body.batch_id, body.image_ids)
        except models.BatchError as error:
            raise _refusal(error) from None

    chosen = await run(work)
    name = "".join(each for each in body.name if each.isalnum() or each in " -_").strip() or "photos"
    return StreamingResponse(
        _zip_stream(chosen), media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{name}.zip"', "Cache-Control": "private, no-store"},
    )


class _Sink:
    """Where zipfile writes: gathered here and handed out piece by piece."""

    def __init__(self) -> None:
        self.parts: list[bytes] = []
        self.offset = 0

    def write(self, data: bytes) -> int:
        self.parts.append(bytes(data))
        self.offset += len(data)
        return len(data)

    def tell(self) -> int:
        return self.offset

    def flush(self) -> None:
        pass

    def drain(self) -> bytes:
        out = b"".join(self.parts)
        self.parts.clear()
        return out


def _zip_stream(chosen: list[models.BatchImage]) -> Iterator[bytes]:
    sink = _Sink()
    width = max(3, len(str(len(chosen))))
    # Stored, not deflated: photos are compressed already.
    with zipfile.ZipFile(sink, "w", compression=zipfile.ZIP_STORED, allowZip64=True) as archive:  # type: ignore[arg-type]
        for number, image in enumerate(chosen, start=1):
            try:
                source = open(image.path, "rb")  # noqa: SIM115 -- closed below
            except OSError:
                continue
            with source, archive.open(f"{number:0{width}d}_{image.name}", "w", force_zip64=True) as target:
                while chunk := source.read(1 << 20):
                    target.write(chunk)
                    yield sink.drain()
            yield sink.drain()
    yield sink.drain()
