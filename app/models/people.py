"""People: the faces found in each photo (app/core/faces.py), grouped into the
people they belong to, so a person can be picked by name and what is known
about them (their best faces, a full-body shot, a description) goes with
every AI edit that adds or fixes them.

Only each photo's first version (what was uploaded) is scanned. Later
versions are edits of it, mostly by AI, and teaching the grouping from an AI's
drifted faces would blur who is who.

Grouping is greedy and per person (a user's faces are only ever compared with
their own): a new face joins the person whose faces it is most like on
average, if that is at least MATCH and that person has no face in the same
photo yet (nobody is in a photo twice); otherwise it starts a new, unnamed
person. Unnamed people with two or more faces are shown as suggestions.

What the user says always wins: a face she moved is pinned there, a person
she said a face is not is remembered on the face, and regrouping only ever
moves faces she has not touched.

Batches (app/models/batches.py) add faces from images on this machine's disk.
A batch image stands in for a photo (its id is the face's photo_id) and the
face carries the batch's id. Every face and person also has a scope: "" is
the account's own pool, which photo faces and the faces of a batch set to
"whole account" share, and a batch's id is a pool of that batch alone. Faces
are only ever grouped with people of their own scope.
"""
from __future__ import annotations

import base64
from dataclasses import dataclass, field
from datetime import datetime

import numpy as np

from app.core import encryption
from app.core.db import BUCKET_FACE_SCANS, BUCKET_FACES, BUCKET_PEOPLE, Record, Store
from app.models import from_iso, to_iso, utc_now

# The cosine a face must reach against a person's average to join them. On
# the green-screen test set (427 faces, 19 people) same-person faces sit at
# 0.55-0.85 to their person's average and strangers below 0.25.
MATCH = 0.42
REFS_MAX = 5
NAME_MAX = 80
DESCRIPTION_MAX = 600
SUGGEST_MIN = 1
# How a face is compared with a person: with their average face ("centre",
# steady, the default), or with whichever of their faces it is most like
# ("closest", for someone whose look changes a lot, such as a child over the
# years: each age gets matched by its own photos).
MATCH_BY = ("centre", "closest")
# Adding a photo to a person picks the face in it most like them only when
# it is at least this like them and clearly ahead of the next face.
CLAIM_MIN = 0.25
CLAIM_LEAD = 0.08
# The Maybe them list: how alike by default, and at most how many.
MAYBE_CLOSE = 0.30
MAYBE_MAX = 24


class PeopleError(Exception):
    """A rule saying no. The message is shown as it is."""


class NoSuchPersonError(PeopleError):
    def __init__(self) -> None:
        super().__init__("no such person")


class NoSuchFaceError(PeopleError):
    def __init__(self) -> None:
        super().__init__("no such face")


@dataclass
class FaceRecord:
    id: str
    user_id: int
    photo_id: str
    version_id: str
    box: dict
    landmarks: list
    score: float
    quality: float
    embedding: np.ndarray
    crop: bytes  # a small JPEG of the face, for the People page
    person_id: str = ""
    # She put it there herself: regrouping leaves it alone.
    pinned: bool = False
    # People she said this face is not.
    not_people: list[str] = field(default_factory=list)
    # She said it is not a face worth keeping (a poster, a stranger).
    ignored: bool = False
    smile: float = -1.0  # 0..1 when known, -1 when not
    created_at: datetime = field(default_factory=utc_now)
    # The batch whose image this face is in ("" for a photo), and the pool it
    # is grouped in ("" the account's, else a batch's own).
    batch_id: str = ""
    scope: str = ""

    def to_record(self) -> Record:
        return {
            "id": self.id, "user_id": self.user_id, "photo_id": self.photo_id, "version_id": self.version_id,
            "batch_id": self.batch_id, "scope": self.scope,
            "box": self.box, "landmarks": self.landmarks, "score": self.score, "quality": self.quality,
            "embedding": base64.b64encode(np.asarray(self.embedding, dtype=np.float32).tobytes()).decode("ascii"),
            "crop": base64.b64encode(self.crop).decode("ascii"),
            "person_id": self.person_id, "pinned": self.pinned, "not_people": self.not_people,
            "ignored": self.ignored, "smile": self.smile, "created_at": to_iso(self.created_at),
        }

    @classmethod
    def from_record(cls, record: Record) -> "FaceRecord":
        return cls(
            id=record["id"], user_id=record["user_id"], photo_id=record["photo_id"], version_id=record["version_id"],
            box=record["box"], landmarks=record.get("landmarks") or [], score=record.get("score", 0.0),
            quality=record.get("quality", 0.0),
            embedding=np.frombuffer(base64.b64decode(record["embedding"]), dtype=np.float32),
            crop=base64.b64decode(record.get("crop") or ""),
            person_id=record.get("person_id", ""), pinned=record.get("pinned", False),
            not_people=list(record.get("not_people") or []), ignored=record.get("ignored", False),
            smile=record.get("smile", -1.0), created_at=from_iso(record["created_at"]),
            batch_id=record.get("batch_id", ""), scope=record.get("scope", ""),
        )


@dataclass
class Person:
    id: str
    user_id: int
    name: str = ""
    # Up to REFS_MAX face ids she picked as the best likeness; when empty the
    # best by quality are used (refs_of).
    refs: list[str] = field(default_factory=list)
    # A full-body shot: photo_id, version_id and box, or None.
    body: dict | None = None
    description: str = ""
    # She dismissed this suggestion: kept so its faces stay out of the way.
    hidden: bool = False
    match_by: str = "centre"  # one of MATCH_BY
    created_at: datetime = field(default_factory=utc_now)
    updated_at: datetime = field(default_factory=utc_now)
    scope: str = ""  # "" the account's, else the batch they belong to alone

    def to_record(self) -> Record:
        return {
            "id": self.id, "user_id": self.user_id, "name": self.name, "refs": self.refs, "body": self.body,
            "scope": self.scope,
            "description": self.description, "hidden": self.hidden, "match_by": self.match_by,
            "created_at": to_iso(self.created_at), "updated_at": to_iso(self.updated_at),
        }

    @classmethod
    def from_record(cls, record: Record) -> "Person":
        return cls(
            id=record["id"], user_id=record["user_id"], name=record.get("name", ""), refs=list(record.get("refs") or []),
            body=record.get("body"), description=record.get("description", ""), hidden=record.get("hidden", False),
            match_by=record.get("match_by", "centre"),
            created_at=from_iso(record["created_at"]), updated_at=from_iso(record["updated_at"]),
            scope=record.get("scope", ""),
        )


# --- reading -----------------------------------------------------------------


def faces_of_user(store: Store, user_id: int) -> list[FaceRecord]:
    return [FaceRecord.from_record(record) for _, record in store.all(BUCKET_FACES) if record["user_id"] == user_id]


def faces_of_photo(store: Store, photo_id: str) -> list[FaceRecord]:
    return [FaceRecord.from_record(record) for _, record in store.all(BUCKET_FACES) if record["photo_id"] == photo_id]


def get_face(store: Store, face_id: str) -> FaceRecord | None:
    record = store.get(BUCKET_FACES, face_id)
    return None if record is None else FaceRecord.from_record(record)


def people_of_user(store: Store, user_id: int) -> list[Person]:
    return [Person.from_record(record) for _, record in store.all(BUCKET_PEOPLE) if record["user_id"] == user_id]


def get_person(store: Store, person_id: str) -> Person | None:
    record = store.get(BUCKET_PEOPLE, person_id)
    return None if record is None else Person.from_record(record)


def mine(store: Store, user_id: int, person_id: str) -> Person:
    person = get_person(store, person_id)
    if person is None or person.user_id != user_id:
        raise NoSuchPersonError()
    return person


def my_face(store: Store, user_id: int, face_id: str) -> FaceRecord:
    face = get_face(store, face_id)
    if face is None or face.user_id != user_id:
        raise NoSuchFaceError()
    return face


def centre(faces: list[FaceRecord]) -> np.ndarray | None:
    """A person's average face, length 1, or None for no faces."""
    if not faces:
        return None
    mean = np.mean([face.embedding for face in faces], axis=0)
    norm = float(np.linalg.norm(mean))
    return mean / norm if norm else None


def score(group: list[FaceRecord], match_by: str, embedding: np.ndarray, middle: np.ndarray | None = None) -> float:
    """How much a face looks like a person, by their match_by: cosine with
    their average face, or with the one of their faces it is most like.
    0 when they have no faces. Ignored faces do not count."""
    kept = [face for face in group if not face.ignored]
    if not kept:
        return 0.0
    if match_by == "closest":
        return float(max(np.dot(face.embedding, embedding) for face in kept))
    if middle is None:
        middle = centre(kept)
    return 0.0 if middle is None else float(np.dot(embedding, middle))


def refs_of(person: Person, faces: list[FaceRecord], limit: int = REFS_MAX) -> list[FaceRecord]:
    """The faces to send as this person's likeness: the ones she picked, then
    the best by quality, at most one per photo."""
    by_id = {face.id: face for face in faces}
    chosen = [by_id[face_id] for face_id in person.refs if face_id in by_id]
    photos = {face.photo_id for face in chosen}
    for face in sorted(faces, key=lambda each: -each.quality):
        if len(chosen) >= limit:
            break
        if face not in chosen and face.photo_id not in photos:
            chosen.append(face)
            photos.add(face.photo_id)
    return chosen[:limit]


def scanned(store: Store, photo_id: str) -> str:
    """The version id a photo was scanned at, or ""."""
    record = store.get(BUCKET_FACE_SCANS, photo_id)
    return "" if record is None else str(record.get("version_id", ""))


# --- grouping ----------------------------------------------------------------


def _best_person(face: FaceRecord, members: dict[str, list[FaceRecord]], centres: dict[str, np.ndarray], hidden: set[str], closest: set[str] = frozenset()) -> str:  # type: ignore[assignment]
    """closest: the people matched by their closest face, not their average."""
    best, best_score = "", MATCH
    for person_id, middle in centres.items():
        if person_id in face.not_people or person_id in hidden:
            continue
        if any(other.photo_id == face.photo_id and other.id != face.id for other in members[person_id]):
            continue
        value = score(members[person_id], "closest" if person_id in closest else "centre", face.embedding, middle)
        if value >= best_score:
            best, best_score = person_id, value
    return best


def add_faces(store: Store, user_id: int, photo_id: str, version_id: str, found: list[dict]) -> list[FaceRecord]:
    """Saves the faces scanned from a photo's first version and groups them.
    found: each face's box, landmarks, score, quality, embedding, crop, smile.
    A rescan replaces the photo's unpinned faces."""
    return add_faces_many(store, user_id, [(photo_id, version_id, found)])


def add_faces_many(store: Store, user_id: int, items: list[tuple[str, str, list[dict]]], batch_id: str = "", scope: str = "") -> list[FaceRecord]:
    """add_faces for several images at once, in one transaction: items are
    (photo_id, version_id, found). With batch_id they are images of that
    batch (photo_id is the image's id) and their faces are grouped among the
    people of scope only."""
    now = utc_now()
    ids = {photo_id for photo_id, _, _ in items}
    with store.transaction() as transaction:
        # A rescan keeps what she said about the faces it had.
        for key, record in transaction.all(BUCKET_FACES):
            if record["photo_id"] in ids and not record.get("pinned"):
                transaction.delete(BUCKET_FACES, key)
        faces = [FaceRecord.from_record(record) for _, record in transaction.all(BUCKET_FACES)
                 if record["user_id"] == user_id and record.get("scope", "") == scope]
        people = {record["id"]: Person.from_record(record) for _, record in transaction.all(BUCKET_PEOPLE)
                  if record["user_id"] == user_id and record.get("scope", "") == scope}
        members: dict[str, list[FaceRecord]] = {person_id: [] for person_id in people}
        for face in faces:
            if face.person_id in members and not face.ignored:
                members[face.person_id].append(face)
        centres = {person_id: middle for person_id, group in members.items() if (middle := centre(group)) is not None}
        hidden = {person_id for person_id, person in people.items() if person.hidden}
        closest = {person_id for person_id, person in people.items() if person.match_by == "closest"}
        added: list[FaceRecord] = []
        for photo_id, version_id, found in items:
            for each in found:
                face = FaceRecord(
                    id=encryption.url_token(12), user_id=user_id, photo_id=photo_id, version_id=version_id,
                    box=each["box"], landmarks=each.get("landmarks") or [], score=float(each.get("score", 0)),
                    quality=float(each.get("quality", 0)), embedding=np.asarray(each["embedding"], dtype=np.float32),
                    crop=each.get("crop", b""), smile=float(each.get("smile", -1.0)), created_at=now,
                    batch_id=batch_id, scope=scope,
                )
                person_id = _best_person(face, members, centres, hidden, closest)
                if not person_id:
                    person = Person(id=encryption.url_token(12), user_id=user_id, created_at=now, updated_at=now, scope=scope)
                    transaction.put(BUCKET_PEOPLE, person.id, person.to_record())
                    people[person.id] = person
                    members[person.id] = []
                    person_id = person.id
                face.person_id = person_id
                members[person_id].append(face)
                centres[person_id] = centre(members[person_id])  # type: ignore[assignment]
                transaction.put(BUCKET_FACES, face.id, face.to_record())
                added.append(face)
            if not batch_id:
                transaction.put(BUCKET_FACE_SCANS, photo_id, {"photo_id": photo_id, "user_id": user_id, "version_id": version_id, "faces": len(found), "at": to_iso(now)})
        _drop_empty(transaction, user_id)
    return added


def _drop_empty(transaction, user_id: int) -> None:  # noqa: ANN001
    """Unnamed people left with no faces go; named ones stay (she named them)."""
    used = {record.get("person_id") for _, record in transaction.all(BUCKET_FACES) if record["user_id"] == user_id}
    for key, record in transaction.all(BUCKET_PEOPLE):
        if record["user_id"] == user_id and not record.get("name") and record["id"] not in used:
            transaction.delete(BUCKET_PEOPLE, key)


def forget_photo(store: Store, photo_id: str) -> None:
    """A photo gone for good: its faces and its scan go too."""
    with store.transaction() as transaction:
        user_id = None
        for key, record in transaction.all(BUCKET_FACES):
            if record["photo_id"] == photo_id:
                user_id = record["user_id"]
                transaction.delete(BUCKET_FACES, key)
        transaction.delete(BUCKET_FACE_SCANS, photo_id)
        if user_id is not None:
            _drop_empty(transaction, user_id)


def forget_images(store: Store, user_id: int, image_ids: set[str]) -> None:
    """Batch images gone from disk (or rescanned from scratch): their faces go."""
    if not image_ids:
        return
    with store.transaction() as transaction:
        for key, record in transaction.all(BUCKET_FACES):
            if record["user_id"] == user_id and record.get("batch_id") and record["photo_id"] in image_ids:
                transaction.delete(BUCKET_FACES, key)
        _drop_empty(transaction, user_id)


def forget_batch(store: Store, user_id: int, batch_id: str) -> None:
    """A batch gone, or set to group its people another way: every face of
    its images goes, and so do the people of its own pool."""
    with store.transaction() as transaction:
        for key, record in transaction.all(BUCKET_FACES):
            if record["user_id"] == user_id and (record.get("batch_id") == batch_id or record.get("scope") == batch_id):
                transaction.delete(BUCKET_FACES, key)
        for key, record in transaction.all(BUCKET_PEOPLE):
            if record["user_id"] == user_id and record.get("scope") == batch_id:
                transaction.delete(BUCKET_PEOPLE, key)
        _drop_empty(transaction, user_id)


def make_account_wide(store: Store, user_id: int, person_id: str) -> Person:
    """A person of one batch's own pool joins the account's: they and their
    faces are grouped with everyone else from now on."""
    person = mine(store, user_id, person_id)
    if not person.scope:
        return person
    with store.transaction() as transaction:
        for key, record in transaction.all(BUCKET_FACES):
            if record["person_id"] == person.id:
                record["scope"] = ""
                transaction.put(BUCKET_FACES, key, record)
        record = transaction.get(BUCKET_PEOPLE, person.id)
        record["scope"] = ""
        record["updated_at"] = to_iso(utc_now())
        transaction.put(BUCKET_PEOPLE, person.id, record)
    return Person.from_record(record)


# --- what she says -----------------------------------------------------------


def _change_person(store: Store, user_id: int, person_id: str, mutate) -> Person:  # noqa: ANN001
    mine(store, user_id, person_id)

    def apply(record: Record) -> None:
        person = Person.from_record(record)
        mutate(person)
        person.updated_at = utc_now()
        record.clear()
        record.update(person.to_record())

    record = store.update_value(BUCKET_PEOPLE, person_id, apply)
    if record is None:
        raise NoSuchPersonError()
    return Person.from_record(record)


def rename(store: Store, user_id: int, person_id: str, name: str) -> Person:
    name = " ".join(name.split())
    if len(name) > NAME_MAX:
        raise PeopleError(f"a name can be at most {NAME_MAX} characters")

    def apply(person: Person) -> None:
        person.name = name
        if name:
            person.hidden = False

    return _change_person(store, user_id, person_id, apply)


def describe(store: Store, user_id: int, person_id: str, description: str) -> Person:
    description = description.strip()
    if len(description) > DESCRIPTION_MAX:
        raise PeopleError(f"a description can be at most {DESCRIPTION_MAX} characters")
    return _change_person(store, user_id, person_id, lambda person: setattr(person, "description", description))


def set_hidden(store: Store, user_id: int, person_id: str, hidden: bool) -> Person:
    return _change_person(store, user_id, person_id, lambda person: setattr(person, "hidden", hidden))


def set_refs(store: Store, user_id: int, person_id: str, face_ids: list[str]) -> Person:
    if len(face_ids) > REFS_MAX:
        raise PeopleError(f"pick at most {REFS_MAX} faces")
    for face_id in face_ids:
        face = my_face(store, user_id, face_id)
        if face.person_id != person_id:
            raise PeopleError("that face is someone else's")
    return _change_person(store, user_id, person_id, lambda person: setattr(person, "refs", list(dict.fromkeys(face_ids))))


def set_body(store: Store, user_id: int, person_id: str, body: dict | None) -> Person:
    return _change_person(store, user_id, person_id, lambda person: setattr(person, "body", body))


def new_person(store: Store, user_id: int, name: str) -> Person:
    name = " ".join(name.split())
    if not name or len(name) > NAME_MAX:
        raise PeopleError(f"give a name of at most {NAME_MAX} characters")
    person = Person(id=encryption.url_token(12), user_id=user_id, name=name)
    store.put(BUCKET_PEOPLE, person.id, person.to_record())
    return person


def move_face(store: Store, user_id: int, face_id: str, person_id: str) -> FaceRecord:
    """She says this face is that person: pinned there, and the person it
    was with is remembered as not it."""
    my_face(store, user_id, face_id)
    target = mine(store, user_id, person_id)
    with store.transaction() as transaction:
        record = transaction.get(BUCKET_FACES, face_id)
        if record is None:
            raise NoSuchFaceError()
        if record.get("scope", "") != target.scope:
            raise PeopleError("that person belongs to another batch")
        for key, other in transaction.all(BUCKET_FACES):
            if other["person_id"] == person_id and other["photo_id"] == record["photo_id"] and key != face_id:
                raise PeopleError("that person already has a face in this photo")
        face = FaceRecord.from_record(record)
        if face.person_id and face.person_id != person_id and face.person_id not in face.not_people:
            face.not_people.append(face.person_id)
        face.not_people = [each for each in face.not_people if each != person_id]
        face.person_id = person_id
        face.pinned = True
        face.ignored = False
        transaction.put(BUCKET_FACES, face_id, face.to_record())
        _drop_empty(transaction, user_id)
    return face


def split_face(store: Store, user_id: int, face_id: str) -> FaceRecord:
    """She says this face is not who it is grouped with: it becomes a new
    unnamed person of its own, pinned."""
    my_face(store, user_id, face_id)
    with store.transaction() as transaction:
        face = FaceRecord.from_record(transaction.get(BUCKET_FACES, face_id))
        person = Person(id=encryption.url_token(12), user_id=user_id, scope=face.scope)
        transaction.put(BUCKET_PEOPLE, person.id, person.to_record())
        if face.person_id and face.person_id not in face.not_people:
            face.not_people.append(face.person_id)
        face.person_id = person.id
        face.pinned = True
        transaction.put(BUCKET_FACES, face_id, face.to_record())
        _drop_empty(transaction, user_id)
    return face


def ignore_face(store: Store, user_id: int, face_id: str, ignored: bool = True) -> FaceRecord:
    my_face(store, user_id, face_id)

    def apply(record: Record) -> None:
        record["ignored"] = ignored
        record["pinned"] = True

    record = store.update_value(BUCKET_FACES, face_id, apply)
    if record is None:
        raise NoSuchFaceError()
    return FaceRecord.from_record(record)


def merge(store: Store, user_id: int, keep_id: str, other_id: str) -> Person:
    """Everything of other goes to keep, and other goes. Two faces from the
    same photo stay apart: the one in other is left out as ignored."""
    keep = mine(store, user_id, keep_id)
    other = mine(store, user_id, other_id)
    if keep.id == other.id:
        raise PeopleError("pick two different people")
    # Someone of a batch's own pool may join an account person (and so become
    # account-wide), but nobody joins a batch's pool from outside it.
    if keep.scope and keep.scope != other.scope:
        raise PeopleError("pick someone in the same batch, or merge into an account-wide person")
    with store.transaction() as transaction:
        kept_photos = {record["photo_id"] for _, record in transaction.all(BUCKET_FACES) if record["person_id"] == keep.id}
        for key, record in transaction.all(BUCKET_FACES):
            if record["person_id"] != other.id:
                continue
            record["person_id"] = keep.id
            record["scope"] = keep.scope
            record["pinned"] = True
            record["not_people"] = [each for each in record.get("not_people") or [] if each != keep.id]
            if record["photo_id"] in kept_photos:
                record["ignored"] = True
            transaction.put(BUCKET_FACES, key, record)
        for key, record in transaction.all(BUCKET_FACES):
            if other.id in (record.get("not_people") or []):
                record["not_people"] = [keep.id if each == other.id else each for each in record["not_people"]]
                transaction.put(BUCKET_FACES, key, record)
        merged = Person.from_record(transaction.get(BUCKET_PEOPLE, keep.id))
        merged.name = merged.name or other.name
        merged.description = merged.description or other.description
        merged.body = merged.body or other.body
        merged.refs = (merged.refs + other.refs)[:REFS_MAX]
        merged.hidden = False
        merged.updated_at = utc_now()
        transaction.put(BUCKET_PEOPLE, keep.id, merged.to_record())
        transaction.delete(BUCKET_PEOPLE, other.id)
    return merged


def regroup(store: Store, user_id: int) -> int:
    """Groups her unpinned faces again from scratch, around the faces she
    placed herself, each pool (scope) on its own. Answers how many people
    there are after."""
    with store.transaction() as transaction:
        every = [FaceRecord.from_record(record) for _, record in transaction.all(BUCKET_FACES) if record["user_id"] == user_id]
        everyone = {record["id"]: Person.from_record(record) for _, record in transaction.all(BUCKET_PEOPLE) if record["user_id"] == user_id}
        for scope in sorted({face.scope for face in every} | {person.scope for person in everyone.values()}):
            faces = [face for face in every if face.scope == scope]
            people = {person_id: person for person_id, person in everyone.items() if person.scope == scope}
            _regroup_pool(transaction, user_id, scope, faces, people)
        _drop_empty(transaction, user_id)
        return sum(1 for _, record in transaction.all(BUCKET_PEOPLE) if record["user_id"] == user_id)


def _regroup_pool(transaction, user_id: int, scope: str, faces: list[FaceRecord], people: dict[str, Person]) -> None:  # noqa: ANN001
    members: dict[str, list[FaceRecord]] = {person_id: [] for person_id in people}
    loose: list[FaceRecord] = []
    for face in faces:
        if (face.pinned or people.get(face.person_id, Person("", 0)).name) and face.person_id in members:
            members[face.person_id].append(face)
        else:
            loose.append(face)
    # Unnamed people with nothing pinned start again.
    for person_id in [each for each, group in members.items() if not group and not people[each].name]:
        del members[person_id]
        transaction.delete(BUCKET_PEOPLE, person_id)
    centres = {person_id: middle for person_id, group in members.items() if (middle := centre([f for f in group if not f.ignored])) is not None}
    hidden = {person_id for person_id, person in people.items() if person.hidden}
    closest = {person_id for person_id, person in people.items() if person.match_by == "closest"}
    now = utc_now()
    for face in sorted(loose, key=lambda each: -each.quality):
        person_id = _best_person(face, members, centres, hidden, closest)
        if not person_id:
            person = Person(id=encryption.url_token(12), user_id=user_id, created_at=now, updated_at=now, scope=scope)
            transaction.put(BUCKET_PEOPLE, person.id, person.to_record())
            members[person.id] = []
            person_id = person.id
        face.person_id = person_id
        members[person_id].append(face)
        centres[person_id] = centre(members[person_id])  # type: ignore[assignment]
        transaction.put(BUCKET_FACES, face.id, face.to_record())


# --- likeness ----------------------------------------------------------------


def likeness(store: Store, person_id: str, embedding: np.ndarray) -> float:
    """How much a face looks like this person (score), about 0.4 and up for
    the same person. 0 when they have no faces."""
    person = get_person(store, person_id)
    faces = [FaceRecord.from_record(record) for _, record in store.all(BUCKET_FACES) if record["person_id"] == person_id]
    return round(score(faces, person.match_by if person else "centre", embedding), 3)


def who_is(store: Store, user_id: int, embedding: np.ndarray) -> tuple[str, float]:
    """The person a face most looks like, and how much, or ("", 0)."""
    modes = {person.id: person.match_by for person in people_of_user(store, user_id) if not person.scope}
    groups: dict[str, list[FaceRecord]] = {}
    for face in faces_of_user(store, user_id):
        if face.person_id in modes:
            groups.setdefault(face.person_id, []).append(face)
    best, best_score = "", 0.0
    for person_id, group in groups.items():
        value = score(group, modes[person_id], embedding)
        if value > best_score:
            best, best_score = person_id, value
    return (best, round(best_score, 3)) if best_score >= MATCH else ("", round(best_score, 3))


# --- teaching it -------------------------------------------------------------


def set_match_by(store: Store, user_id: int, person_id: str, match_by: str) -> Person:
    if match_by not in MATCH_BY:
        raise PeopleError("match by centre or closest")
    return _change_person(store, user_id, person_id, lambda person: setattr(person, "match_by", match_by))


@dataclass
class Claim:
    """What adding one photo to a person did. outcome: "added" (face moved to
    them), "already" (they were already in it), "unsure" (several faces, pick
    one: faces), "none" (no face found)."""
    photo_id: str
    outcome: str
    face: FaceRecord | None = None
    faces: list[FaceRecord] = field(default_factory=list)


def claim_photo(store: Store, user_id: int, person_id: str, photo_id: str) -> Claim:
    """She says this person is in this (scanned) photo: the face that is them
    moves to them, when it is clear which one. The caller holds the face
    queue's lock."""
    person = mine(store, user_id, person_id)
    here = [face for face in faces_of_photo(store, photo_id) if face.user_id == user_id and not face.ignored]
    for face in here:
        if face.person_id == person.id:
            return Claim(photo_id, "already", face=face)
    if not here:
        return Claim(photo_id, "none")
    # Faces she placed with someone else are theirs, unless nothing else is left.
    free = [face for face in here if not (face.pinned and face.person_id)] or here
    if len(free) == 1:
        return Claim(photo_id, "added", face=move_face(store, user_id, free[0].id, person.id))
    theirs = [face for face in faces_of_user(store, user_id) if face.person_id == person.id]
    if theirs:
        ranked = sorted(((score(theirs, person.match_by, face.embedding), face) for face in free), key=lambda pair: -pair[0])
        best, face = ranked[0]
        runner_up = ranked[1][0] if len(ranked) > 1 else -1.0
        if best >= CLAIM_MIN and best - runner_up >= CLAIM_LEAD:
            return Claim(photo_id, "added", face=move_face(store, user_id, face.id, person.id))
    return Claim(photo_id, "unsure", faces=sorted(here, key=lambda each: each.box["x"]))


def not_them(store: Store, user_id: int, face_id: str, person_id: str) -> FaceRecord:
    """She says this face is not this person: it never joins them again."""
    my_face(store, user_id, face_id)
    mine(store, user_id, person_id)

    def apply(record: Record) -> None:
        not_people = list(record.get("not_people") or [])
        if person_id not in not_people:
            not_people.append(person_id)
        record["not_people"] = not_people

    record = store.update_value(BUCKET_FACES, face_id, apply)
    if record is None:
        raise NoSuchFaceError()
    return FaceRecord.from_record(record)


def maybe_of(store: Store, user_id: int, person_id: str, close: float, live: set[str]) -> tuple[list[tuple[FaceRecord, float]], int]:
    """Faces in her other photos that may be this person, most alike first:
    not with them, not placed with someone else by her, not said to be not
    them, in a photo they are not already in, and at least close alike.
    live: the photo ids still there. Answers at most MAYBE_MAX of them and
    how many there are in all."""
    person = mine(store, user_id, person_id)
    faces = [face for face in faces_of_user(store, user_id) if face.photo_id in live]
    theirs = [face for face in faces if face.person_id == person.id]
    if not [face for face in theirs if not face.ignored]:
        return [], 0
    middle = centre([face for face in theirs if not face.ignored])
    their_photos = {face.photo_id for face in theirs}
    found = []
    for face in faces:
        if face.person_id == person.id or face.ignored or face.photo_id in their_photos:
            continue
        if face.pinned and face.person_id or person.id in face.not_people:
            continue
        value = score(theirs, person.match_by, face.embedding, middle)
        if value >= close:
            found.append((face, round(value, 3)))
    found.sort(key=lambda pair: -pair[1])
    return found[:MAYBE_MAX], len(found)


def delete_person(store: Store, user_id: int, person_id: str) -> int:
    """The person goes; their faces go back to being grouped like any face she
    has not placed (regroup). Photos are not touched. Answers how many people
    there are after."""
    mine(store, user_id, person_id)
    with store.transaction() as transaction:
        for key, record in transaction.all(BUCKET_FACES):
            if record["user_id"] != user_id:
                continue
            changed = False
            if record.get("person_id") == person_id:
                record["person_id"] = ""
                record["pinned"] = False
                changed = True
            if person_id in (record.get("not_people") or []):
                record["not_people"] = [each for each in record["not_people"] if each != person_id]
                changed = True
            if changed:
                transaction.put(BUCKET_FACES, key, record)
        transaction.delete(BUCKET_PEOPLE, person_id)
    return regroup(store, user_id)


# --- copying a person's people (app/models/user_data.py) ---------------------
#
# Faces, the people they are grouped into and the record of which photo was
# scanned are one part, since each points at the others: a face at its photo
# and person, a person at their chosen faces and full-body photo. Only the
# account's own pool comes (scope ""), and only faces of photos the photos
# part copied: a batch's faces point at images on this machine's disk, and
# batches are not copied.


def copy_people(tx, from_user, to_user, ids, options):  # noqa: ANN001, ANN201
    import copy as copy_module

    from app.models.user_data import CLASH_MERGE, CLASH_SKIP, PartReport, name_key

    report = PartReport()
    faces = [record for _, record in tx.all(BUCKET_FACES)
             if record["user_id"] == from_user.id and not record.get("batch_id") and not record.get("scope")
             and ids.get("photos", record["photo_id"]) is not None]
    used = {record.get("person_id") for record in faces if record.get("person_id")}
    theirs = [record for _, record in tx.all(BUCKET_PEOPLE)
              if record["user_id"] == from_user.id and not record.get("scope") and record["id"] in used]
    named: dict[str, str] = {}
    for _, record in tx.all(BUCKET_PEOPLE):
        if record["user_id"] == to_user.id and not record.get("scope") and record.get("name"):
            named[name_key(record["name"])] = record["id"]
    taken = set(named)

    person_map: dict[str, str] = {}
    made_people: dict[str, Record] = {}
    for record in theirs:
        name = record.get("name", "")
        if name and name_key(name) in named:
            report.clash(name)
            if options.on_name_clash == CLASH_SKIP:
                report.skipped += 1
                continue  # their faces come unassigned, for the next regroup
            if options.on_name_clash == CLASH_MERGE:
                person_map[record["id"]] = named[name_key(name)]
                report.merged += 1
                continue
            name = options.suffixed_name(name, NAME_MAX, lambda candidate: name_key(candidate) in taken)
        if name:
            taken.add(name_key(name))
        made = copy_module.deepcopy(record)
        made.update(id=encryption.url_token(12), user_id=to_user.id, name=name)
        person_map[record["id"]] = made["id"]
        made_people[record["id"]] = made
        report.copied += 1

    face_map: dict[str, str] = {}
    for record in faces:
        made = copy_module.deepcopy(record)
        made.update(
            id=encryption.url_token(12), user_id=to_user.id, photo_id=ids.get("photos", record["photo_id"]),
            person_id=person_map.get(record.get("person_id", ""), ""),
            not_people=[person_map[each] for each in record.get("not_people") or [] if each in person_map],
        )
        if not made["person_id"]:
            made["pinned"] = False
        face_map[record["id"]] = made["id"]
        tx.put(BUCKET_FACES, made["id"], made)
        ids.set("faces", record["id"], made["id"])

    for old_id, made in made_people.items():
        made["refs"] = [face_map[each] for each in made.get("refs") or [] if each in face_map]
        body = made.get("body")
        if isinstance(body, dict):
            photo = ids.get("photos", body.get("photo_id"))
            made["body"] = {**body, "photo_id": photo} if photo is not None else None
        tx.put(BUCKET_PEOPLE, made["id"], made)
        ids.set("people", old_id, made["id"])

    for key, record in tx.all(BUCKET_FACE_SCANS):
        photo = ids.get("photos", key)
        if record.get("user_id") == from_user.id and photo is not None:
            tx.put(BUCKET_FACE_SCANS, photo, {**record, "photo_id": photo, "user_id": to_user.id})
    return report


def _register() -> None:
    from app.models import photos  # noqa: F401 -- its part comes first: faces point at photos
    from app.models.user_data import register_user_data

    register_user_data(
        "people", copy_people,
        not_mirrored="found again: the copies of mirrored photos are scanned for faces on their own, and each account names its own people",
    )


_register()
