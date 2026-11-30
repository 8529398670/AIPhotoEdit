"""People: faces found in your photos, grouped into the people they belong
to (app/models/people.py, found by app/core/face_queue.py). Everything here is
your own: your faces, your people, your photos.
"""
from __future__ import annotations

from typing import Annotated, ClassVar

from msgspec import Meta
from starlette.requests import Request
from starlette.responses import Response

from app.apidocs import PATH, Reply, route
from app.apidocs import Request as RequestType
from app.core.security import actor_from
from app.models import people as models
from app.models import photos as photo_models
from app.routes.helpers import Refused, get_store, run
from app.routes.mcp_tools import files_on
from app.routes.photos import Box, InputRef, source_version


class FaceRow(Reply):
    api_name: ClassVar[str] = "Face"
    id: str
    photo_id: str
    photo_title: str
    version_id: Annotated[str, Meta(description="The photo's first version, where the face was found.")]
    box: Annotated[Box, Meta(description="Where the face is, as fractions of the photo.")]
    person_id: str
    quality: Annotated[float, Meta(description="0-1: size, sharpness and facing the camera.")]
    smile: Annotated[float, Meta(description="Mouth width for the face's size; compare with the same person's other faces. -1 unknown.")]
    pinned: Annotated[bool, Meta(description="You put it with this person yourself.")]
    ignored: Annotated[bool, Meta(description="You said it is not worth keeping.")]
    ref: Annotated[bool, Meta(description="One of the faces sent as this person's likeness.")]


class PersonRow(Reply):
    api_name: ClassVar[str] = "Person"
    id: str
    name: Annotated[str, Meta(description="Empty for someone not named yet.")]
    description: str
    faces: Annotated[int, Meta(description="How many faces are grouped as this person.")]
    photos: int
    cover: Annotated[str, Meta(description="The face id to show for them.")]
    refs: Annotated[list[str], Meta(description="The face ids sent as their likeness, best first.")]
    picked: Annotated[list[str], Meta(description="The ones of those you starred yourself; the rest are the sharpest.")]
    body: Annotated[InputRef | None, Meta(description="A full-body shot of them, if picked.")] = None
    body_shot: Annotated[InputRef | None, Meta(description="The photo to add them from: the full-body shot, else the one where their face is biggest.")] = None
    hidden: bool = False


class PeopleReply(Reply):
    api_name: ClassVar[str] = "People"
    on: Annotated[bool, Meta(description="Whether faces are being found on this server.")]
    off_reason: str
    waiting: Annotated[int, Meta(description="Photos not scanned yet.")]
    people: Annotated[list[PersonRow], Meta(description="Named people A-Z, then suggestions (unnamed, 2+ faces), most faces first.")]
    others: Annotated[int, Meta(description="Faces seen only once and not named.")]


class PersonReply(Reply):
    api_name: ClassVar[str] = "PersonDetail"
    person: PersonRow
    faces: Annotated[list[FaceRow], Meta(description="Their faces, best first.")]


class PhotoFacesReply(Reply):
    api_name: ClassVar[str] = "PhotoFaces"
    version_id: Annotated[str, Meta(description="The version the faces were found in (the first).")]
    faces: list[FaceRow]
    names: Annotated[dict[str, str], Meta(description="person id -> name, for the faces here.")]


def _faces_and_people(request: Request) -> tuple[list[models.FaceRecord], dict[str, models.Person], dict[str, photo_models.Photo]]:
    store = get_store(request)
    user_id = actor_from(request).user.id
    live = {photo.id: photo for photo in photo_models.list_photos(store, user_id) if not photo.deleted}
    faces = [face for face in models.faces_of_user(store, user_id) if face.photo_id in live]
    people = {person.id: person for person in models.people_of_user(store, user_id)}
    return faces, people, live


def _face_row(face: models.FaceRecord, photos: dict[str, photo_models.Photo], refs: set[str]) -> FaceRow:
    photo = photos.get(face.photo_id)
    return FaceRow(
        id=face.id, photo_id=face.photo_id, photo_title=photo.title if photo else "", version_id=face.version_id,
        box=Box(**face.box), person_id=face.person_id, quality=face.quality, smile=face.smile,
        pinned=face.pinned, ignored=face.ignored, ref=face.id in refs,
    )


def _person_row(person: models.Person, faces: list[models.FaceRecord]) -> PersonRow:
    kept = [face for face in faces if not face.ignored]
    refs = models.refs_of(person, kept)
    body = None if not person.body else InputRef(photo_id=person.body["photo_id"], version_id=person.body["version_id"])
    return PersonRow(
        id=person.id, name=person.name, description=person.description, faces=len(kept),
        photos=len({face.photo_id for face in kept}), cover=refs[0].id if refs else "",
        refs=[face.id for face in refs], picked=[face_id for face_id in person.refs if any(face.id == face_id for face in kept)],
        body=body, body_shot=body or _biggest(kept), hidden=person.hidden,
    )


def _biggest(faces: list[models.FaceRecord]) -> InputRef | None:
    if not faces:
        return None
    face = max(faces, key=lambda each: each.box["w"] * each.box["h"])
    return InputRef(photo_id=face.photo_id, version_id=face.version_id)


def _grouped(faces: list[models.FaceRecord]) -> dict[str, list[models.FaceRecord]]:
    groups: dict[str, list[models.FaceRecord]] = {}
    for face in faces:
        groups.setdefault(face.person_id, []).append(face)
    return groups


def _refusal(error: models.PeopleError) -> Refused:
    if isinstance(error, (models.NoSuchPersonError, models.NoSuchFaceError)):
        return Refused(404, str(error))
    return Refused(400, str(error))


def _list(request: Request) -> PeopleReply:
    queue = request.app.state.faces
    faces, people, _ = _faces_and_people(request)
    groups = _grouped(faces)
    named, suggested, others = [], [], 0
    for person in people.values():
        group = groups.get(person.id, [])
        row = _person_row(person, group)
        if person.name:
            named.append(row)
        elif row.faces >= models.SUGGEST_MIN and not person.hidden:
            suggested.append(row)
        else:
            others += row.faces
    named.sort(key=lambda row: row.name.lower())
    suggested.sort(key=lambda row: -row.faces)
    return PeopleReply(
        on=queue.on, off_reason=queue.off_reason, waiting=len(queue.waiting()) if queue.on else 0,
        people=named + suggested, others=others,
    )


@route(
    "GET /api/people", summary="People",
    tag="People", feature="files",
    description="The people in your photos: those you named, then groups of faces the server thinks are one "
    "person (suggestions to name). Faces are found in the background after each upload.",
    mcp="people_list", read_only=True, enabled=files_on,
)
async def list_people(request: Request) -> PeopleReply:
    return await run(_list, request)


class PersonPath(RequestType):
    person_id: Annotated[str, PATH, Meta(description="A person's id, from GET /api/people (people_list).")]


def _detail(request: Request, person_id: str) -> PersonReply:
    store = get_store(request)
    try:
        person = models.mine(store, actor_from(request).user.id, person_id)
    except models.PeopleError as error:
        raise _refusal(error) from None
    faces, _, photos = _faces_and_people(request)
    theirs = [face for face in faces if face.person_id == person.id]
    row = _person_row(person, theirs)
    refs = set(row.refs)
    theirs.sort(key=lambda face: (face.ignored, face.id not in refs, -face.quality))
    return PersonReply(person=row, faces=[_face_row(face, photos, refs) for face in theirs])


@route(
    "GET /api/people/{person_id}", summary="A person",
    tag="People", feature="files",
    description="One person and every face grouped as them, best first.",
    mcp="people_get", read_only=True, enabled=files_on,
)
async def get_person(request: Request, body: PersonPath) -> PersonReply:
    return await run(_detail, request, body.person_id)


class NewPerson(RequestType):
    name: Annotated[str, Meta(min_length=1, max_length=models.NAME_MAX, description="Their name.")]
    face_id: Annotated[str, Meta(description="A face of theirs to start with (optional).")] = ""


@route(
    "POST /api/people", summary="Name someone new",
    tag="People", feature="files", status=201,
    description="A new named person, optionally starting from one face (which moves to them).",
    reply_description="Created",
    mcp="people_create", enabled=files_on,
)
async def create_person(request: Request, body: NewPerson) -> PersonReply:
    def work() -> PersonReply:
        store = get_store(request)
        user_id = actor_from(request).user.id
        try:
            person = models.new_person(store, user_id, body.name)
            if body.face_id:
                with request.app.state.faces.lock:
                    models.move_face(store, user_id, body.face_id, person.id)
        except models.PeopleError as error:
            raise _refusal(error) from None
        return _detail(request, person.id)

    return await run(work)


class PersonChange(PersonPath):
    name: Annotated[str | None, Meta(description="Their name; empty to un-name.")] = None
    description: Annotated[str | None, Meta(description="How they look, sent with AI edits: hair, glasses, build.")] = None
    refs: Annotated[list[str] | None, Meta(description="Face ids to send as their likeness, best first.")] = None
    body: Annotated[InputRef | None, Meta(description="A full-body shot: a version of one of your photos.")] = None
    clear_body: Annotated[bool, Meta(description="Forget the full-body shot.")] = False
    hidden: Annotated[bool | None, Meta(description="Hide this suggestion (unnamed people only).")] = None


@route(
    "POST /api/people/{person_id}", summary="Change a person",
    tag="People", feature="files",
    description="Name them, describe them, pick the faces and full-body shot sent as their likeness, or hide "
    "a suggestion. Only the fields given change.",
    mcp="people_update", enabled=files_on,
)
async def update_person(request: Request, body: PersonChange) -> PersonReply:
    def work() -> PersonReply:
        store = get_store(request)
        user_id = actor_from(request).user.id
        try:
            if body.name is not None:
                models.rename(store, user_id, body.person_id, body.name)
            if body.description is not None:
                models.describe(store, user_id, body.person_id, body.description)
            if body.refs is not None:
                models.set_refs(store, user_id, body.person_id, body.refs)
            if body.body is not None:
                source_version(request, body.body)
                models.set_body(store, user_id, body.person_id, {"photo_id": body.body.photo_id, "version_id": body.body.version_id})
            elif body.clear_body:
                models.set_body(store, user_id, body.person_id, None)
            if body.hidden is not None:
                models.set_hidden(store, user_id, body.person_id, body.hidden)
        except models.PeopleError as error:
            raise _refusal(error) from None
        return _detail(request, body.person_id)

    return await run(work)


class Merge(PersonPath):
    other_id: Annotated[str, Meta(description="The person to fold into this one; they go.")]


@route(
    "POST /api/people/{person_id}/merge", summary="Merge two people",
    tag="People", feature="files",
    description="They are the same person: every face of other_id moves to this one, and other_id goes.",
    mcp="people_merge", destructive=True, enabled=files_on,
)
async def merge_people(request: Request, body: Merge) -> PersonReply:
    def work() -> PersonReply:
        try:
            with request.app.state.faces.lock:
                models.merge(get_store(request), actor_from(request).user.id, body.person_id, body.other_id)
        except models.PeopleError as error:
            raise _refusal(error) from None
        return _detail(request, body.person_id)

    return await run(work)


@route(
    "POST /api/people/regroup", summary="Group faces again",
    tag="People", feature="files",
    description="Groups every face you have not placed yourself again from scratch, around the ones you did.",
    mcp="people_regroup", enabled=files_on,
)
async def regroup(request: Request) -> PeopleReply:
    def work() -> PeopleReply:
        with request.app.state.faces.lock:
            models.regroup(get_store(request), actor_from(request).user.id)
        return _list(request)

    return await run(work)


class FacePath(RequestType):
    face_id: Annotated[str, PATH, Meta(description="A face's id, from people_get or photos_faces.")]


class MoveFace(FacePath):
    person_id: Annotated[str, Meta(description="Who it really is.")]


@route(
    "POST /api/faces/{face_id}/move", summary="Say who a face is",
    tag="People", feature="files",
    description="Moves the face to that person and keeps it there; the person it was with is remembered as "
    "not it.",
    mcp="faces_move", enabled=files_on,
)
async def move_face(request: Request, body: MoveFace) -> PersonReply:
    def work() -> PersonReply:
        try:
            with request.app.state.faces.lock:
                models.move_face(get_store(request), actor_from(request).user.id, body.face_id, body.person_id)
        except models.PeopleError as error:
            raise _refusal(error) from None
        return _detail(request, body.person_id)

    return await run(work)


@route(
    "POST /api/faces/{face_id}/split", summary="Say a face is someone else",
    tag="People", feature="files",
    description="Takes the face away from who it is grouped with, as a new unnamed person of its own.",
    mcp="faces_split", enabled=files_on,
)
async def split_face(request: Request, body: FacePath) -> PeopleReply:
    def work() -> PeopleReply:
        try:
            with request.app.state.faces.lock:
                models.split_face(get_store(request), actor_from(request).user.id, body.face_id)
        except models.PeopleError as error:
            raise _refusal(error) from None
        return _list(request)

    return await run(work)


class IgnoreFace(FacePath):
    ignored: Annotated[bool, Meta(description="true: not worth keeping (a stranger, a poster); false: keep it again.")] = True


@route(
    "POST /api/faces/{face_id}/ignore", summary="Leave a face out",
    tag="People", feature="files",
    description="A face not worth keeping, such as a stranger in the background: it stays out of its "
    "person's likeness.",
    mcp="faces_ignore", enabled=files_on,
)
async def ignore_face(request: Request, body: IgnoreFace) -> PeopleReply:
    def work() -> PeopleReply:
        try:
            models.ignore_face(get_store(request), actor_from(request).user.id, body.face_id, body.ignored)
        except models.PeopleError as error:
            raise _refusal(error) from None
        return _list(request)

    return await run(work)


@route(
    "GET /api/faces/{face_id}/crop", summary="A face's picture",
    tag="People", feature="files", reply_type="image/jpeg",
    description="A small square JPEG of the face, for showing.",
    reply_description="The image",
    mcp_http="Image bytes: MCP messages are JSON.",
)
async def face_crop(request: Request, body: FacePath) -> Response:
    def work() -> bytes:
        try:
            return models.my_face(get_store(request), actor_from(request).user.id, body.face_id).crop
        except models.PeopleError as error:
            raise _refusal(error) from None

    data = await run(work)
    return Response(data, media_type="image/jpeg", headers={"Cache-Control": "private, no-store"})


class PhotoPath(RequestType):
    photo_id: Annotated[str, PATH, Meta(description="The photo's id, from GET /api/photos (photos_list).")]


def _photo_faces(request: Request, photo_id: str) -> PhotoFacesReply:
    store = get_store(request)
    user_id = actor_from(request).user.id
    photo = photo_models.get_photo(store, photo_id)
    if photo is None or photo.deleted or photo.user_id != user_id:
        raise Refused(404, str(photo_models.NoSuchPhotoError()))
    faces = [face for face in models.faces_of_photo(store, photo_id) if not face.ignored]
    people = {person.id: person for person in models.people_of_user(store, user_id)}
    names = {face.person_id: people[face.person_id].name for face in faces if face.person_id in people}
    return PhotoFacesReply(
        version_id=photo.versions[0].id if photo.versions else "",
        faces=[_face_row(face, {photo.id: photo}, set()) for face in faces],
        names=names,
    )


@route(
    "GET /api/photos/{photo_id}/faces", summary="Faces in a photo",
    tag="People", feature="files",
    description="The faces found in a photo's first version and who each is. Empty until the photo has been "
    "scanned.",
    mcp="photos_faces", read_only=True, enabled=files_on,
)
async def photo_faces(request: Request, body: PhotoPath) -> PhotoFacesReply:
    return await run(_photo_faces, request, body.photo_id)
