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

    def to_record(self) -> Record:
        return {
            "id": self.id, "user_id": self.user_id, "photo_id": self.photo_id, "version_id": self.version_id,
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
    created_at: datetime = field(default_factory=utc_now)
    updated_at: datetime = field(default_factory=utc_now)

    def to_record(self) -> Record:
        return {
            "id": self.id, "user_id": self.user_id, "name": self.name, "refs": self.refs, "body": self.body,
            "description": self.description, "hidden": self.hidden,
            "created_at": to_iso(self.created_at), "updated_at": to_iso(self.updated_at),
        }

    @classmethod
    def from_record(cls, record: Record) -> "Person":
        return cls(
            id=record["id"], user_id=record["user_id"], name=record.get("name", ""), refs=list(record.get("refs") or []),
            body=record.get("body"), description=record.get("description", ""), hidden=record.get("hidden", False),
            created_at=from_iso(record["created_at"]), updated_at=from_iso(record["updated_at"]),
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


def _best_person(face: FaceRecord, members: dict[str, list[FaceRecord]], centres: dict[str, np.ndarray], hidden: set[str]) -> str:
    best, best_score = "", MATCH
    for person_id, middle in centres.items():
        if person_id in face.not_people or person_id in hidden:
            continue
        if any(other.photo_id == face.photo_id and other.id != face.id for other in members[person_id]):
            continue
        score = float(np.dot(face.embedding, middle))
        if score >= best_score:
            best, best_score = person_id, score
    return best


def add_faces(store: Store, user_id: int, photo_id: str, version_id: str, found: list[dict]) -> list[FaceRecord]:
    """Saves the faces scanned from a photo's first version and groups them.
    found: each face's box, landmarks, score, quality, embedding, crop, smile.
    A rescan replaces the photo's unpinned faces."""
    now = utc_now()
    with store.transaction() as transaction:
        # A rescan keeps what she said about the faces it had.
        for key, record in transaction.all(BUCKET_FACES):
            if record["photo_id"] == photo_id and not record.get("pinned"):
                transaction.delete(BUCKET_FACES, key)
        faces = [FaceRecord.from_record(record) for _, record in transaction.all(BUCKET_FACES) if record["user_id"] == user_id]
        people = {record["id"]: Person.from_record(record) for _, record in transaction.all(BUCKET_PEOPLE) if record["user_id"] == user_id}
        members: dict[str, list[FaceRecord]] = {person_id: [] for person_id in people}
        for face in faces:
            if face.person_id in members and not face.ignored:
                members[face.person_id].append(face)
        centres = {person_id: middle for person_id, group in members.items() if (middle := centre(group)) is not None}
        hidden = {person_id for person_id, person in people.items() if person.hidden}
        added: list[FaceRecord] = []
        for each in found:
            face = FaceRecord(
                id=encryption.url_token(12), user_id=user_id, photo_id=photo_id, version_id=version_id,
                box=each["box"], landmarks=each.get("landmarks") or [], score=float(each.get("score", 0)),
                quality=float(each.get("quality", 0)), embedding=np.asarray(each["embedding"], dtype=np.float32),
                crop=each.get("crop", b""), smile=float(each.get("smile", -1.0)), created_at=now,
            )
            person_id = _best_person(face, members, centres, hidden)
            if not person_id:
                person = Person(id=encryption.url_token(12), user_id=user_id, created_at=now, updated_at=now)
                transaction.put(BUCKET_PEOPLE, person.id, person.to_record())
                people[person.id] = person
                members[person.id] = []
                person_id = person.id
            face.person_id = person_id
            members[person_id].append(face)
            centres[person_id] = centre(members[person_id])  # type: ignore[assignment]
            transaction.put(BUCKET_FACES, face.id, face.to_record())
            added.append(face)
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
    mine(store, user_id, person_id)
    with store.transaction() as transaction:
        record = transaction.get(BUCKET_FACES, face_id)
        if record is None:
            raise NoSuchFaceError()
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
        person = Person(id=encryption.url_token(12), user_id=user_id)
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
    with store.transaction() as transaction:
        kept_photos = {record["photo_id"] for _, record in transaction.all(BUCKET_FACES) if record["person_id"] == keep.id}
        for key, record in transaction.all(BUCKET_FACES):
            if record["person_id"] != other.id:
                continue
            record["person_id"] = keep.id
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
    placed herself. Answers how many people there are after."""
    with store.transaction() as transaction:
        faces = [FaceRecord.from_record(record) for _, record in transaction.all(BUCKET_FACES) if record["user_id"] == user_id]
        people = {record["id"]: Person.from_record(record) for _, record in transaction.all(BUCKET_PEOPLE) if record["user_id"] == user_id}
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
        now = utc_now()
        for face in sorted(loose, key=lambda each: -each.quality):
            person_id = _best_person(face, members, centres, hidden)
            if not person_id:
                person = Person(id=encryption.url_token(12), user_id=user_id, created_at=now, updated_at=now)
                transaction.put(BUCKET_PEOPLE, person.id, person.to_record())
                members[person.id] = []
                person_id = person.id
            face.person_id = person_id
            members[person_id].append(face)
            centres[person_id] = centre(members[person_id])  # type: ignore[assignment]
            transaction.put(BUCKET_FACES, face.id, face.to_record())
        _drop_empty(transaction, user_id)
        return sum(1 for _, record in transaction.all(BUCKET_PEOPLE) if record["user_id"] == user_id)


# --- likeness ----------------------------------------------------------------


def likeness(store: Store, person_id: str, embedding: np.ndarray) -> float:
    """How much a face looks like this person: cosine with their average
    face, about 0.4 and up for the same person. 0 when they have no faces."""
    faces = [FaceRecord.from_record(record) for _, record in store.all(BUCKET_FACES) if record["person_id"] == person_id and not record.get("ignored")]
    middle = centre(faces)
    return 0.0 if middle is None else round(float(np.dot(embedding, middle)), 3)


def who_is(store: Store, user_id: int, embedding: np.ndarray) -> tuple[str, float]:
    """The person a face most looks like, and how much, or ("", 0)."""
    faces = [face for face in faces_of_user(store, user_id) if not face.ignored and face.person_id]
    groups: dict[str, list[FaceRecord]] = {}
    for face in faces:
        groups.setdefault(face.person_id, []).append(face)
    best, score = "", 0.0
    for person_id, group in groups.items():
        middle = centre(group)
        if middle is None:
            continue
        value = float(np.dot(embedding, middle))
        if value > score:
            best, score = person_id, value
    return (best, round(score, 3)) if score >= MATCH else ("", round(score, 3))
