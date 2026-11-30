"""Photos: upload one, edit it into a tree of versions, go back to any of them.
How they are stored is in app/models/photos.py; here is who may do what, which
for now is simple: a photo is its uploader's, and anyone else's answers 404.

A photo's images go up the way any file does (POST /api/files with purpose
"photo", the pieces, finish), and then a photo or a version takes them by id.
The page makes each thumbnail itself and sends it the same way, so the server
never decodes an image: it only checks the first bytes say it is one.
"""
from __future__ import annotations

from typing import Annotated, Any, ClassVar, Literal

import msgspec
from msgspec import Meta
from starlette.requests import Request
from starlette.responses import Response, StreamingResponse

from app.apidocs import PATH, QUERY, Reply, route
from app.apidocs import Request as RequestType
from app.core.logs import KIND_ADMIN
from app.core.security import actor_from
from app.models import RestoreError, to_iso
from app.models import files as file_models
from app.models import photos as models
from app.routes.admin import OkReply
from app.routes.helpers import DateTime, Dir, Page, Paged, Refused, get_config, get_store, match_rows, restore_refusal, run, sorted_page
from app.routes.logs import audit
from app.routes.mcp_tools import files_on

UPLOAD_NOTE = (
    "Upload the full image and a thumbnail first, each with files_start_upload and purpose \"photo\", "
    "then files_finish_upload, and pass their ids here."
)


class Adjust(Reply):
    """What a crop/rotate/resize did, in the source version's pixels. Kept to
    describe the version; the image itself is what the page made."""

    api_name: ClassVar[str] = "PhotoAdjust"
    crop_x: Annotated[int, Meta(ge=0)] | None = None
    crop_y: Annotated[int, Meta(ge=0)] | None = None
    crop_width: Annotated[int, Meta(ge=1)] | None = None
    crop_height: Annotated[int, Meta(ge=1)] | None = None
    rotate: Annotated[int, Meta(ge=-360, le=360, description="Degrees clockwise.")] = 0
    flip_horizontal: bool = False
    flip_vertical: bool = False
    long_edge: Annotated[int, Meta(ge=16, le=20000, description="Resized so the longer side is this many pixels.")] | None = None


Fraction = Annotated[float, Meta(ge=0, le=1)]


class Box(Reply):
    """A rectangle on a photo, as fractions of its width and height from the
    top left, so it fits any size of the same picture."""

    api_name: ClassVar[str] = "PhotoBox"
    x: Fraction
    y: Fraction
    w: Annotated[float, Meta(gt=0, le=1)]
    h: Annotated[float, Meta(gt=0, le=1)]


class InputRef(Reply):
    """One version of one of your photos, used in making another."""

    api_name: ClassVar[str] = "PhotoInput"
    photo_id: Annotated[str, Meta(min_length=1, max_length=64)]
    version_id: Annotated[str, Meta(min_length=1, max_length=64)]


class AiEdit(Reply):
    """What an AI edit was, for a version it made."""

    api_name: ClassVar[str] = "PhotoAiEdit"
    provider: str
    model: str
    prompt: str
    job: Annotated[str, Meta(description="The edit that made it (edits_get); results of one request share it.")]
    preset_id: str = ""
    mode: Annotated[str, Meta(description="Empty for a plain edit; insert: a person added; blend: a placed person blended in; cutout: background removed; swap: a face swapped.")] = ""
    inputs: Annotated[list[InputRef], Meta(description="Other photos it used, such as the person added.")] = []
    box: Annotated[Box | None, Meta(description="Where the person was to go.")] = None
    person_id: Annotated[str, Meta(description="The person from People it was about, if any.")] = ""
    identity: Annotated[float | None, Meta(description="How much the face where the person went looks like them: about 0.4 and up is them, higher is closer. None when not measured.")] = None


class Place(Reply):
    """What a place put in, for a version made by hand from a cutout."""

    api_name: ClassVar[str] = "PhotoPlace"
    inputs: Annotated[list[InputRef], Meta(min_length=1, max_length=3, description="The cutout(s) placed.")]
    box: Annotated[Box, Meta(description="Where it went.")]


class Version(Reply):
    api_name: ClassVar[str] = "PhotoVersion"
    id: str
    parent: Annotated[str | None, Meta(description="The version this was made from; null for the original.")]
    op: Annotated[
        Literal["upload", "adjust", "ai", "place"],
        Meta(description="upload: the original; adjust: crop/rotate/resize; ai: an AI edit (see ai); place: a person put in by hand (see place)."),
    ]
    file_id: Annotated[str, Meta(description="The full image, a file of yours (files_download_url).")]
    thumb_id: str
    type: str
    width: int
    height: int
    created_at: DateTime
    adjust: Adjust | None = None
    ai: AiEdit | None = None
    place: Place | None = None


class PhotoSummary(Reply):
    api_name: ClassVar[str] = "PhotoSummary"
    id: str
    title: str
    current: Annotated[str, Meta(description="The version the photo opens on.")]
    versions: Annotated[int, Meta(description="How many versions it has.")]
    width: int
    height: int
    created_at: DateTime
    updated_at: DateTime


class Photo(Reply):
    api_name: ClassVar[str] = "Photo"
    id: str
    title: str
    current: str
    created_at: DateTime
    updated_at: DateTime
    versions: Annotated[list[Version], Meta(description="Oldest first; the original is first.")]


def _version_row(version: models.Version) -> Version:
    adjust = None if version.adjust is None else msgspec.convert(version.adjust, Adjust)
    ai = None if version.ai is None else msgspec.convert(version.ai, AiEdit)
    place = None if version.place is None else msgspec.convert(version.place, Place)
    return Version(
        id=version.id,
        parent=version.parent,
        op=version.op,  # type: ignore[arg-type]
        file_id=version.file_id,
        thumb_id=version.thumb_id,
        type=version.type,
        width=version.width,
        height=version.height,
        created_at=to_iso(version.created_at),
        adjust=adjust,
        ai=ai,
        place=place,
    )


def _photo_row(photo: models.Photo) -> Photo:
    return Photo(
        id=photo.id,
        title=photo.title,
        current=photo.current_version().id,
        created_at=to_iso(photo.created_at),
        updated_at=to_iso(photo.updated_at),
        versions=[_version_row(version) for version in photo.live_versions()],
    )


def _summary(photo: models.Photo) -> PhotoSummary:
    current = photo.current_version()
    return PhotoSummary(
        id=photo.id,
        title=photo.title,
        current=current.id,
        versions=len(photo.live_versions()),
        width=current.width,
        height=current.height,
        created_at=to_iso(photo.created_at),
        updated_at=to_iso(photo.updated_at),
    )


def _refusal(error: models.PhotoError) -> Refused:
    if isinstance(error, (models.NoSuchPhotoError, models.NoSuchVersionError)):
        return Refused(404, str(error))
    if isinstance(error, models.TooManyVersionsError):
        return Refused(409, str(error))
    return Refused(400, str(error))


def _mine(request: Request, photo_id: str) -> models.Photo:
    photo = models.get_photo(get_store(request), photo_id)
    if photo is None or photo.deleted or photo.user_id != actor_from(request).user.id:
        raise Refused(404, str(models.NoSuchPhotoError()))
    return photo


def source_version(request: Request, ref: InputRef) -> tuple[models.Photo, models.Version]:
    """A version of one of your photos, to use in making another, or 404."""
    photo = _mine(request, ref.photo_id)
    version = photo.version(ref.version_id)
    if version is None or version.deleted:
        raise Refused(404, str(models.NoSuchVersionError()))
    return photo, version


class PhotoPath(RequestType):
    photo_id: Annotated[str, PATH, Meta(description="The photo's id, from GET /api/photos (photos_list over MCP).")]


class VersionPath(PhotoPath):
    version_id: Annotated[str, PATH, Meta(description="A version's id, from GET /api/photos/{photo_id} (photos_get).")]


class ListPhotos(Page):
    q: Annotated[str, QUERY, Meta(description="Keep photos whose title contains this, in any case.")] = ""
    sort: Annotated[Literal["title", "created_at", "updated_at"], QUERY, Meta(description="Field to sort by. Most recently changed first when empty.")] = ""  # type: ignore[assignment]
    dir: Dir = ""  # type: ignore[assignment]


class PhotosReply(Paged):
    photos: list[PhotoSummary]


@route(
    "GET /api/photos", summary="List your photos",
    tag="Photos", feature="files",
    description="Your photos, a page at a time, most recently changed first: title, the version each opens "
    "on, and how many versions it has.",
    mcp="photos_list", read_only=True, enabled=files_on,
)
def list_photos(request: Request, body: ListPhotos) -> PhotosReply:
    rows = [_summary(photo) for photo in models.list_photos(get_store(request), actor_from(request).user.id)]
    page = sorted_page(match_rows(rows, body.q, "title"), body.sort, body.dir, body)
    return PhotosReply(photos=page.pop("rows"), **page)


@route(
    "GET /api/photos/{photo_id}", summary="One of your photos",
    tag="Photos", feature="files",
    description="A photo with every version: each one's parent makes the tree, and current is the one it "
    "opens on.",
    mcp_note="A version's image is a file of yours: files_download_url with its file_id says where to GET it.",
    mcp="photos_get", read_only=True, enabled=files_on,
)
def get_photo(request: Request, body: PhotoPath) -> Photo:
    return _photo_row(_mine(request, body.photo_id))


Dimension = Annotated[int, Meta(ge=1, le=50000)]
FileId = Annotated[str, Meta(min_length=1, max_length=64)]


class CreatePhoto(RequestType):
    title: Annotated[str, Meta(description=f"1-{models.TITLE_MAX} characters.", extra={"error": str(models.BadTitleError())})]
    file_id: Annotated[FileId, Meta(description="The image, uploaded with purpose \"photo\".")]
    thumb_id: Annotated[FileId, Meta(description="A small copy of it, uploaded the same way.")]
    width: Dimension
    height: Dimension


@route(
    "POST /api/photos", summary="Add a photo",
    tag="Photos", feature="files", status=201,
    description="Make a photo from an uploaded image, which becomes its original version. JPEG, PNG, WebP "
    "and GIF are taken.",
    reply_description="Created",
    mcp_note=UPLOAD_NOTE,
    mcp="photos_create", enabled=files_on,
)
def create_photo(request: Request, body: CreatePhoto) -> Photo:
    image = models.Image(body.file_id, body.thumb_id, body.width, body.height)
    try:
        photo = models.create_photo(get_store(request), get_config(request), actor_from(request).user.id, body.title, image)
        request.app.state.faces.nudge()
    except models.PhotoError as error:
        raise _refusal(error) from None
    audit(request, KIND_ADMIN, "photo added", {"photo_id": photo.id})
    return _photo_row(photo)


class RenamePhoto(PhotoPath):
    title: Annotated[str, Meta(description=f"1-{models.TITLE_MAX} characters.", extra={"error": str(models.BadTitleError())})]


@route(
    "POST /api/photos/{photo_id}/rename", summary="Rename a photo",
    tag="Photos", feature="files",
    description="Give one of your photos a new title. Its versions keep theirs.",
    mcp="photos_rename", enabled=files_on,
)
def rename_photo(request: Request, body: RenamePhoto) -> Photo:
    try:
        photo = models.rename_photo(get_store(request), body.photo_id, actor_from(request).user.id, body.title)
    except models.PhotoError as error:
        raise _refusal(error) from None
    return _photo_row(photo)


class SetCurrent(PhotoPath):
    version_id: Annotated[str, Meta(description="The version to open on.")]


@route(
    "POST /api/photos/{photo_id}/current", summary="Pick a photo's version",
    tag="Photos", feature="files",
    description="Which version the photo opens on, and which the next edit starts from by default.",
    mcp="photos_set_current", enabled=files_on,
)
def set_current(request: Request, body: SetCurrent) -> Photo:
    try:
        photo = models.set_current(get_store(request), body.photo_id, actor_from(request).user.id, body.version_id)
    except models.PhotoError as error:
        raise _refusal(error) from None
    return _photo_row(photo)


class AddVersion(PhotoPath):
    parent_id: Annotated[str, Meta(description="The version this one was made from.")]
    op: Annotated[Literal["adjust", "place"], Meta(description="adjust: crop/rotate/resize; place: a cutout put in by hand (give place).")]
    file_id: Annotated[FileId, Meta(description="The new image, uploaded with purpose \"photo\".")]
    thumb_id: Annotated[FileId, Meta(description="A small copy of it, uploaded the same way.")]
    width: Dimension
    height: Dimension
    adjust: Adjust | None = None
    place: Place | None = None


class NewVersion(Photo):
    api_name: ClassVar[str] = ""
    version_id: Annotated[str, Meta(description="The version just made, now the current one.")]


@route(
    "POST /api/photos/{photo_id}/versions", summary="Add a version",
    tag="Photos", feature="files", status=201, errors=(409,),
    description="A new version made from parent_id, which becomes the current one. The other versions stay "
    "as they are.",
    reply_description="Created",
    mcp_note=UPLOAD_NOTE + " photos_delete_version takes it back.",
    mcp="photos_add_version", enabled=files_on,
)
def add_version(request: Request, body: AddVersion) -> NewVersion:
    image = models.Image(body.file_id, body.thumb_id, body.width, body.height)
    adjust: dict[str, Any] | None = None if body.adjust is None else msgspec.to_builtins(body.adjust)
    place: dict[str, Any] | None = None
    if body.op == models.OP_PLACE:
        if body.place is None:
            raise Refused(400, "say what was placed and where")
        for each in body.place.inputs:
            source_version(request, each)
        place = msgspec.to_builtins(body.place)
    try:
        photo, version = models.add_version(
            get_store(request), get_config(request), body.photo_id, actor_from(request).user.id, body.parent_id, body.op, image, adjust,
            place=place,
        )
    except models.PhotoError as error:
        raise _refusal(error) from None
    audit(request, KIND_ADMIN, "photo version added", {"photo_id": photo.id, "version_id": version.id})
    return NewVersion(**msgspec.structs.asdict(_photo_row(photo)), version_id=version.id)


@route(
    "POST /api/photos/{photo_id}/versions/{version_id}/delete", summary="Delete a version",
    tag="Photos", feature="files",
    description="Delete a version and every version made from it. It can be restored for ten minutes. The "
    "original cannot be deleted; delete the photo instead.",
    mcp_note="photos_restore_version brings the branch back.",
    mcp="photos_delete_version", destructive=True, enabled=files_on,
)
def delete_version(request: Request, body: VersionPath) -> Photo:
    try:
        photo = models.delete_version(get_store(request), body.photo_id, actor_from(request).user.id, body.version_id)
    except models.PhotoError as error:
        raise _refusal(error) from None
    audit(request, KIND_ADMIN, "photo version deleted", {"photo_id": photo.id, "version_id": body.version_id})
    return _photo_row(photo)


@route(
    "POST /api/photos/{photo_id}/versions/{version_id}/restore", summary="Restore a version",
    tag="Photos", feature="files",
    description="Bring back a deleted version and the versions deleted with it, within ten minutes.",
    mcp="photos_restore_version", enabled=files_on,
)
def restore_version(request: Request, body: VersionPath) -> Photo:
    try:
        photo = models.restore_version(get_store(request), body.photo_id, actor_from(request).user.id, body.version_id)
    except models.PhotoError as error:
        raise _refusal(error) from None
    except RestoreError as refused:
        raise restore_refusal(refused) from None
    return _photo_row(photo)


@route(
    "POST /api/photos/{photo_id}/delete", summary="Delete a photo",
    bulk=True,
    tag="Photos", feature="files",
    description="Move a photo and all its versions to the bin. It can be restored for ten minutes.",
    mcp_note="photos_restore brings it back.",
    mcp="photos_delete", destructive=True, enabled=files_on,
)
def delete_photo(request: Request, body: PhotoPath) -> OkReply:
    try:
        models.delete_photo(get_store(request), body.photo_id, actor_from(request).user.id)
    except models.PhotoError as error:
        raise _refusal(error) from None
    audit(request, KIND_ADMIN, "photo deleted", {"photo_id": body.photo_id})
    return OkReply(ok=True)


@route(
    "POST /api/photos/{photo_id}/restore", summary="Restore a deleted photo",
    bulk=True,
    tag="Photos", feature="files",
    description="Bring back a photo you deleted, while it is still in the bin.",
    mcp="photos_restore", enabled=files_on,
)
def restore_photo(request: Request, body: PhotoPath) -> Photo:
    try:
        photo = models.restore_photo(get_store(request), body.photo_id, actor_from(request).user.id)
    except RestoreError as refused:
        raise restore_refusal(refused) from None
    audit(request, KIND_ADMIN, "photo restored", {"photo_id": body.photo_id})
    return _photo_row(photo)


class VersionImage(VersionPath):
    size: Annotated[Literal["full", "thumb"], QUERY, Meta(description="The full image, or its thumbnail.")] = "full"


def _open_image(request: Request, body: VersionImage) -> tuple[file_models.FileReader, str, file_models.File]:
    photo = _mine(request, body.photo_id)
    version = photo.version(body.version_id)
    if version is None:
        raise Refused(404, str(models.NoSuchVersionError()))
    file = file_models.get_file(get_store(request), version.thumb_id if body.size == "thumb" else version.file_id)
    if file is None or file.state != file_models.READY:
        raise Refused(404, str(models.NoSuchVersionError()))
    try:
        reader = file_models.FileReader(get_config(request), file)
    except file_models.FileMissingError:
        print(f"[photos] file {file.id} has a record but not the right data on disk", flush=True)
        raise Refused(404, str(models.NoSuchVersionError())) from None
    # Both types were read from the bytes when the version was made.
    return reader, version.thumb_type if body.size == "thumb" else version.type, file


@route(
    "GET /api/photos/{photo_id}/versions/{version_id}/image", summary="A version's image",
    tag="Photos", feature="files", reply_type="image/*",
    description="The image itself, to show on a page: only ever JPEG, PNG, WebP or GIF, checked when the "
    "version was made.",
    reply_description="The image",
    mcp_http="Image bytes: MCP messages are JSON, and clients cap their size. photos_get gives each "
    "version's file_id, and files_download_url says where to GET it with the same key.",
)
async def version_image(request: Request, body: VersionImage) -> Response:
    reader, kind, file = await run(_open_image, request, body)
    headers = {
        "Content-Length": str(file.size),
        # Never kept, like every route: a shared computer must not show
        # someone's photos after they sign out.
        "Cache-Control": "private, no-store",
        "Content-Disposition": "inline",
    }
    if request.method == "HEAD":
        reader.close()
        return Response(media_type=kind, headers=headers)
    return StreamingResponse(iter(reader), media_type=kind, headers=headers)
