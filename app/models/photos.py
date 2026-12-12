"""Photos, and the tree of versions each one grows as it is edited.

A photo is one record, holding every version, so adding a version, moving the
selection or deleting a branch is one atomic update_value and reading a photo
is one get. The images themselves are ordinary encrypted files
(app/models/files.py) uploaded with purpose "photo"; a version names its full
image and its thumbnail by file id, and taking a file sets the file's photo_id,
so one file can never be two versions.

The first version is the upload, the root of the tree. Every other version has
a parent: editing from any version adds a child to it, so going back and trying
again never loses the other line. Nothing is overwritten -- versions are only
ever added, or deleted with their descendants (soft, for the undo window).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from app.core import encryption
from app.core.config import Config
from app.core.db import BUCKET_FILES, BUCKET_PHOTOS, Record, Store, Transaction
from app.models import RestoreGoneError, deleted_long_ago, from_iso, mark_deleted, to_iso, unmark_deleted, utc_now
from app.models import files, users

TITLE_MAX = 120
MAX_VERSIONS = 500
# How long a photo's image may sit uploaded but not taken by any photo before
# the sweep removes it: an upload whose page closed before it was used.
UNCLAIMED_HOURS = 24

OP_UPLOAD = "upload"
OP_ADJUST = "adjust"
# Made by an AI service (or PhotoCraft) from a prompt: see app/models/edits.py.
OP_AI = "ai"
# A person from another photo placed in by hand, in the browser: see place.
OP_PLACE = "place"
OPS = (OP_UPLOAD, OP_ADJUST, OP_AI, OP_PLACE)

# What the first bytes of a supported image look like, and what it is served as.
IMAGE_TYPES = (
    (b"\xff\xd8\xff", "image/jpeg"),
    (b"\x89PNG\r\n\x1a\n", "image/png"),
    (b"GIF87a", "image/gif"),
    (b"GIF89a", "image/gif"),
)


def sniff(head: bytes) -> str | None:
    """The image type the first bytes say, or None for anything else. WebP is
    RIFF....WEBP."""
    for magic, kind in IMAGE_TYPES:
        if head.startswith(magic):
            return kind
    if len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp"
    return None


class PhotoError(Exception):
    """A rule saying no. The message is shown as it is."""


class NoSuchPhotoError(PhotoError):
    def __init__(self) -> None:
        super().__init__("no such photo")


class NoSuchVersionError(PhotoError):
    def __init__(self) -> None:
        super().__init__("no such version")


class BadTitleError(PhotoError):
    def __init__(self) -> None:
        super().__init__(f"a title must be 1-{TITLE_MAX} characters")


class BadImageError(PhotoError):
    def __init__(self) -> None:
        super().__init__("that is not an uploaded image of yours, or it is already used")


class UnsupportedImageError(PhotoError):
    def __init__(self) -> None:
        super().__init__("not a supported image: use JPEG, PNG, WebP or GIF")


class RootVersionError(PhotoError):
    def __init__(self) -> None:
        super().__init__("the original cannot be deleted: delete the photo instead")


class TooManyVersionsError(PhotoError):
    def __init__(self) -> None:
        super().__init__(f"a photo can have at most {MAX_VERSIONS} versions")


@dataclass
class Version:
    id: str
    parent: str | None
    op: str
    file_id: str
    thumb_id: str
    type: str
    width: int
    height: int
    created_at: datetime
    thumb_type: str = "image/jpeg"
    # What an adjust did: crop, rotate, flip, resize. See routes/photos.Adjust.
    adjust: dict[str, Any] | None = None
    # What an AI edit was: provider, model, prompt, source (whose key), and
    # job, the edit that made it -- results of one request share it.
    ai: dict[str, Any] | None = None
    # What a place put in: inputs (photo_id, version_id of the cutout) and
    # box, where it went, as fractions of the image. See routes/photos.Place.
    place: dict[str, Any] | None = None
    deleted_at: datetime | None = None
    deleted_by: int | None = None

    @property
    def deleted(self) -> bool:
        return self.deleted_at is not None

    def to_record(self) -> Record:
        return {
            "id": self.id,
            "parent": self.parent,
            "op": self.op,
            "file_id": self.file_id,
            "thumb_id": self.thumb_id,
            "type": self.type,
            "thumb_type": self.thumb_type,
            "width": self.width,
            "height": self.height,
            "created_at": to_iso(self.created_at),
            "adjust": self.adjust,
            "ai": self.ai,
            "place": self.place,
            "deleted_at": to_iso(self.deleted_at),
            "deleted_by": self.deleted_by,
        }

    @classmethod
    def from_record(cls, record: Record) -> "Version":
        return cls(
            id=record["id"],
            parent=record.get("parent"),
            op=record["op"],
            file_id=record["file_id"],
            thumb_id=record["thumb_id"],
            type=record["type"],
            thumb_type=record.get("thumb_type", "image/jpeg"),
            width=record["width"],
            height=record["height"],
            created_at=from_iso(record["created_at"]),
            adjust=record.get("adjust"),
            ai=record.get("ai"),
            place=record.get("place"),
            deleted_at=from_iso(record.get("deleted_at")),
            deleted_by=record.get("deleted_by"),
        )


@dataclass
class Photo:
    id: str
    user_id: int
    title: str
    # The version showing when the photo opens: the one last picked or made.
    current: str
    created_at: datetime
    updated_at: datetime
    versions: list[Version] = field(default_factory=list)
    deleted_at: datetime | None = None
    deleted_by: int | None = None

    @property
    def deleted(self) -> bool:
        return self.deleted_at is not None

    def live_versions(self) -> list[Version]:
        return [version for version in self.versions if not version.deleted]

    def version(self, version_id: str) -> Version | None:
        """A live version, or None."""
        return next((version for version in self.versions if version.id == version_id and not version.deleted), None)

    def current_version(self) -> Version:
        return self.version(self.current) or self.versions[0]

    @classmethod
    def from_record(cls, record: Record) -> "Photo":
        return cls(
            id=record["id"],
            user_id=record["user_id"],
            title=record["title"],
            current=record["current"],
            created_at=from_iso(record["created_at"]),
            updated_at=from_iso(record["updated_at"]),
            versions=[Version.from_record(version) for version in record["versions"]],
            deleted_at=from_iso(record.get("deleted_at")),
            deleted_by=record.get("deleted_by"),
        )

    def to_record(self) -> Record:
        return {
            "id": self.id,
            "user_id": self.user_id,
            "title": self.title,
            "current": self.current,
            "created_at": to_iso(self.created_at),
            "updated_at": to_iso(self.updated_at),
            "versions": [version.to_record() for version in self.versions],
            "deleted_at": to_iso(self.deleted_at),
            "deleted_by": self.deleted_by,
        }


def clean_title(title: str) -> str:
    title = " ".join(title.split())
    if not title or len(title) > TITLE_MAX:
        raise BadTitleError()
    return title


@dataclass
class Image:
    """A full image and its thumbnail, as a new version names them."""

    file_id: str
    thumb_id: str
    width: int
    height: int


def image_type(store: Store, file: files.File) -> str | None:
    """What the file's first bytes say it is, by decrypting its first piece."""
    if file.chunks == 0:
        return None
    reader = files.FileReader(store, file)
    try:
        head = next(iter(reader), b"")
    finally:
        reader.close()
    return sniff(head[:16])


def check_image(store: Store, cfg: Config, user_id: int, image: Image) -> tuple[str, str]:
    """Before the transaction: both files are the caller's, finished, meant for
    a photo, not yet taken, and really images. Answers the two types.
    The transaction checks the "not taken" part again, since that can change."""
    kinds = []
    for file_id in (image.file_id, image.thumb_id):
        file = files.get_file(store, file_id)
        if (
            file is None or file.deleted or file.user_id != user_id or file.state != files.READY
            or file.purpose != files.PURPOSE_PHOTO or file.photo_id is not None
        ):
            raise BadImageError()
        try:
            kind = image_type(store, file)
        except files.FileMissingError:
            raise BadImageError() from None
        if kind is None:
            raise UnsupportedImageError()
        kinds.append(kind)
    if image.file_id == image.thumb_id:
        raise BadImageError()
    return kinds[0], kinds[1]


def _take(transaction: Transaction, user_id: int, photo_id: str, image: Image) -> None:
    """Mark both files as this photo's, inside the write that adds the version."""
    for file_id in (image.file_id, image.thumb_id):
        record = transaction.get(BUCKET_FILES, file_id)
        if record is None or record.get("deleted_at") is not None or record["user_id"] != user_id or record.get("photo_id") is not None:
            raise BadImageError()
        record["photo_id"] = photo_id
        transaction.put(BUCKET_FILES, file_id, record)


def _new_version(
    parent: str | None, op: str, kinds: tuple[str, str], image: Image, adjust: dict[str, Any] | None,
    ai: dict[str, Any] | None = None, place: dict[str, Any] | None = None,
) -> Version:
    return Version(
        id=encryption.url_token(9),
        parent=parent,
        op=op,
        file_id=image.file_id,
        thumb_id=image.thumb_id,
        type=kinds[0],
        thumb_type=kinds[1],
        width=image.width,
        height=image.height,
        created_at=utc_now(),
        adjust=adjust,
        ai=ai,
        place=place,
    )


def create_photo(store: Store, cfg: Config, user_id: int, title: str, image: Image) -> Photo:
    """A new photo whose original is image."""
    title = clean_title(title)
    kinds = check_image(store, cfg, user_id, image)
    now = utc_now()
    root = _new_version(None, OP_UPLOAD, kinds, image, None)
    photo = Photo(id=encryption.url_token(12), user_id=user_id, title=title, current=root.id, created_at=now, updated_at=now, versions=[root])
    with store.transaction() as transaction:
        _take(transaction, user_id, photo.id, image)
        transaction.put(BUCKET_PHOTOS, photo.id, photo.to_record())
    return photo


def get_photo(store: Store, photo_id: str) -> Photo | None:
    """A photo, deleted or not."""
    record = store.get(BUCKET_PHOTOS, photo_id)
    return None if record is None else Photo.from_record(record)


def list_photos(store: Store, user_id: int) -> list[Photo]:
    """One account's photos, most recently changed first."""
    photos = [Photo.from_record(record) for _, record in store.all(BUCKET_PHOTOS)]
    photos = [photo for photo in photos if photo.user_id == user_id and not photo.deleted]
    photos.sort(key=lambda photo: photo.updated_at, reverse=True)
    return photos


def _update(store: Store, photo_id: str, user_id: int, mutate: Any) -> Photo:
    """Run mutate(photo) on a live photo of user_id's and save what it leaves.
    A PhotoError it raises rolls the write back."""

    def apply(record: Record) -> None:
        if record.get("deleted_at") is not None or record["user_id"] != user_id:
            raise NoSuchPhotoError()
        photo = Photo.from_record(record)
        mutate(photo)
        record.clear()
        record.update(photo.to_record())

    record = store.update_value(BUCKET_PHOTOS, photo_id, apply)
    if record is None:
        raise NoSuchPhotoError()
    return Photo.from_record(record)


def rename_photo(store: Store, photo_id: str, user_id: int, title: str) -> Photo:
    title = clean_title(title)

    def mutate(photo: Photo) -> None:
        photo.title = title
        photo.updated_at = utc_now()

    return _update(store, photo_id, user_id, mutate)


def set_current(store: Store, photo_id: str, user_id: int, version_id: str) -> Photo:
    """Which version the photo opens on. Not a change to the photo, so
    updated_at stays: looking at an old version does not move it up the list."""

    def mutate(photo: Photo) -> None:
        if photo.version(version_id) is None:
            raise NoSuchVersionError()
        photo.current = version_id

    return _update(store, photo_id, user_id, mutate)


def add_version(
    store: Store, cfg: Config, photo_id: str, user_id: int, parent_id: str, op: str, image: Image, adjust: dict[str, Any] | None,
    ai: dict[str, Any] | None = None, make_current: bool = True, place: dict[str, Any] | None = None,
) -> tuple[Photo, Version]:
    """A new child of parent_id, which becomes the current version unless
    make_current is False (the second and later results of one AI edit)."""
    kinds = check_image(store, cfg, user_id, image)
    version = _new_version(parent_id, op, kinds, image, adjust, ai, place)

    with store.transaction() as transaction:
        record = transaction.get(BUCKET_PHOTOS, photo_id)
        if record is None or record.get("deleted_at") is not None or record["user_id"] != user_id:
            raise NoSuchPhotoError()
        photo = Photo.from_record(record)
        if photo.version(parent_id) is None:
            raise NoSuchVersionError()
        if len(photo.versions) >= MAX_VERSIONS:
            raise TooManyVersionsError()
        _take(transaction, user_id, photo_id, image)
        photo.versions.append(version)
        if make_current:
            photo.current = version.id
        photo.updated_at = utc_now()
        transaction.put(BUCKET_PHOTOS, photo_id, photo.to_record())
    return photo, version


def _subtree(photo: Photo, version_id: str) -> list[Version]:
    """version_id and everything grown from it, live or not."""
    found = [version for version in photo.versions if version.id == version_id]
    index = 0
    while index < len(found):
        found += [version for version in photo.versions if version.parent == found[index].id]
        index += 1
    return found


def delete_version(store: Store, photo_id: str, user_id: int, version_id: str) -> Photo:
    """Delete a version and every version grown from it, for the undo window.
    The selection moves to its parent if it was in the branch."""

    def mutate(photo: Photo) -> None:
        version = photo.version(version_id)
        if version is None:
            raise NoSuchVersionError()
        if version.parent is None:
            raise RootVersionError()
        branch = _subtree(photo, version_id)
        now = utc_now()
        for each in branch:
            if each.deleted_at is None:
                each.deleted_at, each.deleted_by = now, user_id
        if any(each.id == photo.current for each in branch):
            photo.current = version.parent
        photo.updated_at = now

    return _update(store, photo_id, user_id, mutate)


def restore_version(store: Store, photo_id: str, user_id: int, version_id: str) -> Photo:
    """Undo delete_version: the version and whatever was deleted with it (the
    same moment), not what had been deleted before."""

    def mutate(photo: Photo) -> None:
        version = next((each for each in photo.versions if each.id == version_id), None)
        if version is None or version.deleted_at is None:
            raise RestoreGoneError()
        parent = photo.version(version.parent) if version.parent else None
        if parent is None:
            raise RestoreGoneError()
        stamp = version.deleted_at
        for each in _subtree(photo, version_id):
            if each.deleted_at == stamp:
                record = each.to_record()
                unmark_deleted(record, user_id, False, None)
                each.deleted_at, each.deleted_by = None, None
        photo.updated_at = utc_now()

    return _update(store, photo_id, user_id, mutate)


def delete_photo(store: Store, photo_id: str, user_id: int) -> Photo:
    def apply(record: Record) -> None:
        if record.get("deleted_at") is not None or record["user_id"] != user_id:
            raise NoSuchPhotoError()
        mark_deleted(record, user_id)

    record = store.update_value(BUCKET_PHOTOS, photo_id, apply)
    if record is None:
        raise NoSuchPhotoError()
    return Photo.from_record(record)


def restore_photo(store: Store, photo_id: str, user_id: int) -> Photo:
    def apply(record: Record) -> None:
        if record["user_id"] != user_id:
            raise RestoreGoneError()
        unmark_deleted(record, user_id, False, None)

    record = store.update_value(BUCKET_PHOTOS, photo_id, apply)
    if record is None:
        raise RestoreGoneError()
    return Photo.from_record(record)


def sweep_photos(store: Store) -> tuple[int, int, int]:
    """The photos job. A photo past its undo window, or whose account has gone,
    loses its record; a version deleted that long ago leaves its photo; and an
    image uploaded for a photo that no photo took within UNCLAIMED_HOURS is
    let go. Their files go to the bin, where the files job removes them, so a
    crash part way leaves files to sweep later rather than versions pointing at
    nothing. Answers photos, versions and unclaimed images removed."""
    accounts = {user.id for user in users.list_users(store)}
    released: list[str] = []
    photos_removed = 0
    versions_removed = 0

    for key, record in store.all(BUCKET_PHOTOS):
        if deleted_long_ago(record) or record["user_id"] not in accounts:
            released += [file_id for version in record["versions"] for file_id in (version["file_id"], version["thumb_id"])]
            store.delete(BUCKET_PHOTOS, key)
            photos_removed += 1
            continue
        old = [version for version in record["versions"] if deleted_long_ago(version)]
        if not old:
            continue
        gone = {version["id"] for version in old}

        def prune(record: Record) -> None:
            record["versions"] = [version for version in record["versions"] if version["id"] not in gone]

        store.update_value(BUCKET_PHOTOS, key, prune)
        released += [file_id for version in old for file_id in (version["file_id"], version["thumb_id"])]
        versions_removed += len(old)

    cutoff = utc_now() - timedelta(hours=UNCLAIMED_HOURS)
    unclaimed = 0
    for key, record in store.all(BUCKET_FILES):
        if (
            record.get("purpose") == files.PURPOSE_PHOTO and record.get("photo_id") is None
            and record.get("deleted_at") is None and from_iso(record["created_at"]) < cutoff
        ):
            released.append(str(key))
            unclaimed += 1

    for file_id in released:
        _release(store, file_id)
    return photos_removed, versions_removed, unclaimed


def _release(store: Store, file_id: str) -> None:
    """Put a photo's file in the bin as if deleted long ago, so the next files
    sweep removes it rather than waiting out another undo window."""
    long_ago = to_iso(utc_now() - timedelta(days=1))

    def mutate(record: Record) -> None:
        record["photo_id"] = None
        if record.get("deleted_at") is None:
            record["deleted_at"] = long_ago
            record["deleted_by"] = None

    store.update_value(BUCKET_FILES, file_id, mutate)


# --- copying and mirroring a person's photos (app/models/user_data.py) --------
#
# A photo's images are files of purpose "photo" that the photo has taken
# (photo_id). The template's files part leaves those out (user_data_files.py,
# mirror_files.py), so they travel only with their photo: each copied version
# gets its own copy of its image and thumbnail, sealed again under a new key and
# taken by the new photo. Version ids stay as they are, which keeps a face
# scan's version_id and a mirror's matching of versions simple.


def _copy_image(tx: Transaction, source_id: str, user_id: int, photo_id: str, dry_run: bool, undo: Any) -> str | None:
    """A new file of user_id's, taken by photo_id, with source_id's bytes; None
    when the source's bytes are missing. A dry run checks the bytes are there
    and writes none."""
    from app.core import config_secret
    from app.models.user_data_files import _copy_bytes, _remove_bytes

    store = tx.store
    record = tx.get(BUCKET_FILES, source_id)
    if record is None:
        return None
    source = files.File.from_record(record)
    made = files.File(
        id=encryption.url_token(12),
        user_id=user_id,
        name=source.name,
        type=source.type,
        size=source.size,
        chunks=source.chunks,
        received=source.chunks,
        state=files.READY,
        key=encryption.xchacha_encrypt_string(encryption.subkey(store.root, encryption.PURPOSE_FILES), config_secret.generate_secret()),
        created_at=source.created_at,
        updated_at=utc_now(),
        purpose=files.PURPOSE_PHOTO,
        photo_id=photo_id,
    )
    if dry_run:
        try:
            if files.finished_path(store, source.id).stat().st_size != source.sealed_size:
                return None
        except FileNotFoundError:
            return None
    else:
        try:
            _copy_bytes(store, source, made)
        except files.FileMissingError:
            return None
        undo(lambda made_id=made.id: _remove_bytes(store, made_id))
    tx.put(BUCKET_FILES, made.id, made.to_record())
    return made.id


def _remap_place(version: Record, other_photo: Any) -> None:
    """A placed version names the photo its cutout came from: point it at that
    photo's copy when there is one."""
    inputs = (version.get("place") or {}).get("inputs")
    if isinstance(inputs, list):
        for item in inputs:
            if isinstance(item, dict) and item.get("photo_id"):
                found = other_photo(str(item["photo_id"]))
                if found is not None:
                    item["photo_id"] = found


def copy_photos(tx: Transaction, from_user: Any, to_user: Any, ids: Any, options: Any) -> Any:
    """The photos part of a copy: every live photo of from_user's, with its
    live versions and their images. A title the target has follows the clash
    rule (merge is suffix: two photos are never one). A photo whose original's
    image is missing is skipped; a later version whose image is missing is
    left out with what grew from it."""
    import copy as copy_module

    from app.models.user_data import CLASH_SKIP, PartReport, name_key

    report = PartReport()
    theirs: list[Record] = []
    existing: set[str] = set()
    for _, record in tx.all(BUCKET_PHOTOS):
        if record.get("deleted_at") is not None:
            continue
        if record["user_id"] == from_user.id:
            theirs.append(record)
        elif record["user_id"] == to_user.id:
            existing.add(name_key(record["title"]))
    taken = set(existing)
    planned = {record["id"]: encryption.url_token(12) for record in theirs}
    for record in theirs:
        title = record["title"]
        if name_key(title) in existing:
            report.clash(title)
            if options.on_name_clash == CLASH_SKIP:
                report.skipped += 1
                continue
            title = options.suffixed_name(title, TITLE_MAX, lambda candidate: name_key(candidate) in taken)
        new_id = planned[record["id"]]
        versions: list[Record] = []
        kept: set[str] = set()
        for version in record["versions"]:
            if version.get("deleted_at") is not None or (version.get("parent") and version["parent"] not in kept):
                continue
            made = copy_module.deepcopy(version)
            file_id = _copy_image(tx, version["file_id"], to_user.id, new_id, options.dry_run, options.undo)
            thumb_id = _copy_image(tx, version["thumb_id"], to_user.id, new_id, options.dry_run, options.undo) if file_id else None
            if file_id is None or thumb_id is None:
                continue
            made["file_id"], made["thumb_id"] = file_id, thumb_id
            _remap_place(made, lambda old: planned.get(old))
            versions.append(made)
            kept.add(version["id"])
        if not versions or versions[0].get("parent") is not None:
            report.skipped += 1
            continue
        stored = copy_module.deepcopy(record)
        stored.update(id=new_id, user_id=to_user.id, title=title, versions=versions)
        if stored["current"] not in kept:
            stored["current"] = versions[0]["id"]
        tx.put(BUCKET_PHOTOS, new_id, stored)
        taken.add(name_key(title))
        ids.set("photos", record["id"], new_id)
        report.copied += 1
    return report


class PhotosMirror:
    """Keeps photos in step. The engine sees a photo as one record, so a new
    version, a delete or a rename on one side is written over the other. A
    version the other side already has keeps its own images there; a new one
    gets copies of the winner's."""

    def fields(self) -> Any:
        from app.models.mirrors import MirrorFields
        from app.models.user_data import suffixed_name

        def rename(name: str, source_name: str, taken: Any) -> str:
            return suffixed_name(name, "", source_name, lambda text: len(text) <= TITLE_MAX, taken)

        return MirrorFields(name_field="title", rename=rename)

    def list(self, tx: Transaction, user: Any) -> dict[str, Record]:
        return {str(record["id"]): record for _, record in tx.all(BUCKET_PHOTOS) if record["user_id"] == user.id}

    def write(self, tx: Transaction, user: Any, record_id: str, record: Record, sync: Any) -> tuple[str, Record]:
        import copy as copy_module

        from app.models.mirrors import MirrorSkip

        photo_id = record_id or encryption.url_token(12)
        mine: dict[str, Record] = {}
        if record_id:
            current = tx.get(BUCKET_PHOTOS, record_id)
            if current is None:
                raise LookupError(f"photo {record_id} not found")
            mine = {version["id"]: version for version in current["versions"]}
        versions: list[Record] = []
        for version in record["versions"]:
            made = copy_module.deepcopy(version)
            have = mine.pop(version["id"], None)
            if have is not None:
                made["file_id"], made["thumb_id"] = have["file_id"], have["thumb_id"]
            else:
                file_id = _copy_image(tx, version["file_id"], user.id, photo_id, False, sync.undo)
                thumb_id = _copy_image(tx, version["thumb_id"], user.id, photo_id, False, sync.undo) if file_id else None
                if file_id is None or thumb_id is None:
                    raise MirrorSkip()
                made["file_id"], made["thumb_id"] = file_id, thumb_id
            _remap_place(made, lambda old: sync.other("photos", old))
            versions.append(made)
        stored = copy_module.deepcopy(record)
        stored.update(id=photo_id, user_id=user.id, versions=versions)
        tx.put(BUCKET_PHOTOS, photo_id, stored)
        # Versions this side had that the other no longer does (its sweep
        # removed them): their images go too.
        _drop_images(tx, [file_id for version in mine.values() for file_id in (version["file_id"], version["thumb_id"])], sync)
        return photo_id, stored

    def delete(self, tx: Transaction, user: Any, record: Record, sync: Any) -> None:
        tx.delete(BUCKET_PHOTOS, record["id"])
        _drop_images(tx, [file_id for version in record["versions"] for file_id in (version["file_id"], version["thumb_id"])], sync)


def _drop_images(tx: Transaction, file_ids: list[str], sync: Any) -> None:
    from app.models.user_data_files import _remove_bytes

    store = tx.store
    for file_id in file_ids:
        tx.delete(BUCKET_FILES, file_id)
        sync.after(lambda gone=file_id: _remove_bytes(store, gone))


def _register() -> None:
    from app.models.user_data import register_user_data

    register_user_data("photos", copy_photos, mirror=PhotosMirror())


_register()
