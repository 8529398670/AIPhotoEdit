"""Batches: folders and single image files on this machine, scanned for the
people in them, so photos of someone can be found across a whole library
and pulled out (copied to a folder, or downloaded as a zip).

Images are read where they are and never copied into the app: a batch keeps
each image's path, size and modified time, a small thumbnail, and the faces
found in it (app/models/people.py, with the image's id as the face's
photo_id). A batch's people are either the account's (its faces join the
same people as the photos') or its own, kept apart from everyone else's.

Only on a server that is not in a container (app/routes/batches.py): a path
means a path on the machine the server runs on, which in a container is not
hers.
"""
from __future__ import annotations

import base64
import os
import shutil
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from app.core import encryption
from app.core.db import BUCKET_BATCH_IMAGES, BUCKET_BATCH_THUMBS, BUCKET_BATCHES, Record, Store
from app.models import from_iso, people, to_iso, utc_now

NAME_MAX = 80
SOURCES_MAX = 50
PATH_MAX = 4096
SCOPES = ("account", "batch")
# What a scan takes. HEIC is added when pillow_heif is installed.
EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}
try:  # optional: iPhone photos
    import pillow_heif  # type: ignore[import-not-found]

    pillow_heif.register_heif_opener()
    EXTENSIONS |= {".heic", ".heif"}
except ImportError:
    pass

STATUS_IDLE = "idle"
STATUS_QUEUED = "queued"
STATUS_SCANNING = "scanning"
STATUS_DONE = "done"
STATUS_FAILED = "failed"


class BatchError(Exception):
    """A rule saying no. The message is shown as it is."""


class NoSuchBatchError(BatchError):
    def __init__(self) -> None:
        super().__init__("no such batch")


class NoSuchImageError(BatchError):
    def __init__(self) -> None:
        super().__init__("no such image")


@dataclass
class Batch:
    id: str
    user_id: int
    name: str
    # Folders (searched with everything under them) and single image files.
    sources: list[str] = field(default_factory=list)
    # "account": its people are the account's; "batch": its own.
    people_scope: str = "account"
    status: str = STATUS_QUEUED
    error: str = ""
    # The scan under way or last finished: how many images it found and how
    # many of them it has looked at.
    total: int = 0
    done: int = 0
    images: int = 0
    faces: int = 0
    scanned_at: datetime | None = None
    created_at: datetime = field(default_factory=utc_now)
    updated_at: datetime = field(default_factory=utc_now)

    @property
    def scope(self) -> str:
        """The people pool its faces are grouped in (see people.py)."""
        return "" if self.people_scope == "account" else self.id

    def to_record(self) -> Record:
        return {
            "id": self.id, "user_id": self.user_id, "name": self.name, "sources": self.sources,
            "people_scope": self.people_scope, "status": self.status, "error": self.error,
            "total": self.total, "done": self.done, "images": self.images, "faces": self.faces,
            "scanned_at": to_iso(self.scanned_at) if self.scanned_at else None,
            "created_at": to_iso(self.created_at), "updated_at": to_iso(self.updated_at),
        }

    @classmethod
    def from_record(cls, record: Record) -> "Batch":
        return cls(
            id=record["id"], user_id=record["user_id"], name=record.get("name", ""),
            sources=list(record.get("sources") or []), people_scope=record.get("people_scope", "account"),
            status=record.get("status", STATUS_IDLE), error=record.get("error", ""),
            total=record.get("total", 0), done=record.get("done", 0), images=record.get("images", 0),
            faces=record.get("faces", 0),
            scanned_at=from_iso(record["scanned_at"]) if record.get("scanned_at") else None,
            created_at=from_iso(record["created_at"]), updated_at=from_iso(record["updated_at"]),
        )


@dataclass
class BatchImage:
    id: str
    batch_id: str
    user_id: int
    path: str  # absolute, symlinks resolved
    size: int
    mtime: float
    width: int = 0
    height: int = 0
    faces: int = 0
    error: str = ""
    scanned_at: datetime = field(default_factory=utc_now)

    @property
    def name(self) -> str:
        return os.path.basename(self.path)

    def to_record(self) -> Record:
        return {
            "id": self.id, "batch_id": self.batch_id, "user_id": self.user_id, "path": self.path,
            "size": self.size, "mtime": self.mtime, "width": self.width, "height": self.height,
            "faces": self.faces, "error": self.error, "scanned_at": to_iso(self.scanned_at),
        }

    @classmethod
    def from_record(cls, record: Record) -> "BatchImage":
        return cls(
            id=record["id"], batch_id=record["batch_id"], user_id=record["user_id"], path=record["path"],
            size=record.get("size", 0), mtime=record.get("mtime", 0.0), width=record.get("width", 0),
            height=record.get("height", 0), faces=record.get("faces", 0), error=record.get("error", ""),
            scanned_at=from_iso(record["scanned_at"]),
        )


# --- reading -----------------------------------------------------------------


def list_batches(store: Store, user_id: int) -> list[Batch]:
    found = [Batch.from_record(record) for _, record in store.all(BUCKET_BATCHES) if record["user_id"] == user_id]
    return sorted(found, key=lambda batch: batch.created_at, reverse=True)


def get_batch(store: Store, batch_id: str) -> Batch | None:
    record = store.get(BUCKET_BATCHES, batch_id)
    return None if record is None else Batch.from_record(record)


def mine(store: Store, user_id: int, batch_id: str) -> Batch:
    batch = get_batch(store, batch_id)
    if batch is None or batch.user_id != user_id:
        raise NoSuchBatchError()
    return batch


def images_of(store: Store, batch_id: str) -> list[BatchImage]:
    return [BatchImage.from_record(record) for _, record in store.all(BUCKET_BATCH_IMAGES) if record["batch_id"] == batch_id]


def get_image(store: Store, image_id: str) -> BatchImage | None:
    record = store.get(BUCKET_BATCH_IMAGES, image_id)
    return None if record is None else BatchImage.from_record(record)


def my_image(store: Store, user_id: int, image_id: str) -> BatchImage:
    image = get_image(store, image_id)
    if image is None or image.user_id != user_id:
        raise NoSuchImageError()
    return image


def thumb_of(store: Store, image_id: str) -> bytes:
    record = store.get(BUCKET_BATCH_THUMBS, image_id)
    return b"" if record is None else base64.b64decode(record.get("jpeg") or "")


def read_image(store: Store, image_id: str) -> bytes:
    """A batch image's file, read from where it is. LookupError when the
    image is unknown or its file has gone or changed since it was scanned
    (its faces would no longer be where they were)."""
    image = get_image(store, image_id)
    if image is None:
        raise LookupError(image_id)
    try:
        stat = os.stat(image.path)
    except OSError:
        raise LookupError(image_id) from None
    if stat.st_size != image.size or stat.st_mtime != image.mtime:
        raise LookupError(image_id)
    with open(image.path, "rb") as handle:
        return handle.read()


# --- changing ----------------------------------------------------------------


def _clean_name(name: str) -> str:
    name = " ".join(name.split())
    if not name or len(name) > NAME_MAX:
        raise BatchError(f"give a name of at most {NAME_MAX} characters")
    return name


def clean_sources(sources: list[str]) -> list[str]:
    """Absolute, existing folders and image files, each once, in her order."""
    if len(sources) > SOURCES_MAX:
        raise BatchError(f"a batch can have at most {SOURCES_MAX} folders and files")
    out: list[str] = []
    for raw in sources:
        text = raw.strip()
        if not text:
            continue
        if len(text) > PATH_MAX:
            raise BatchError("that path is too long")
        path = Path(text).expanduser()
        if not path.is_absolute():
            raise BatchError(f"give the whole path, from / : {text}")
        if path.is_dir():
            pass
        elif path.is_file():
            if path.suffix.lower() not in EXTENSIONS:
                raise BatchError(f"not an image this can read ({', '.join(sorted(EXTENSIONS))}): {text}")
        else:
            raise BatchError(f"no folder or file there: {text}")
        resolved = str(path.resolve())
        if resolved not in out:
            out.append(resolved)
    return out


def create_batch(store: Store, user_id: int, name: str, sources: list[str], people_scope: str) -> Batch:
    if people_scope not in SCOPES:
        raise BatchError("people are the whole account's or this batch's own")
    batch = Batch(id=encryption.url_token(12), user_id=user_id, name=_clean_name(name),
                  sources=clean_sources(sources), people_scope=people_scope)
    store.put(BUCKET_BATCHES, batch.id, batch.to_record())
    return batch


def update_batch(store: Store, user_id: int, batch_id: str, name: str | None, sources: list[str] | None,
                 people_scope: str | None) -> Batch:
    """Changes what is given. New sources or another people scope queue a
    scan; another scope first forgets every face and person the batch had,
    since they were grouped in the other pool."""
    batch = mine(store, user_id, batch_id)
    rescan = False
    if name is not None:
        batch.name = _clean_name(name)
    if sources is not None:
        cleaned = clean_sources(sources)
        rescan = rescan or cleaned != batch.sources
        batch.sources = cleaned
    if people_scope is not None and people_scope != batch.people_scope:
        if people_scope not in SCOPES:
            raise BatchError("people are the whole account's or this batch's own")
        people.forget_batch(store, user_id, batch.id)
        _drop_images(store, batch.id)
        batch.people_scope = people_scope
        batch.images = batch.faces = 0
        rescan = True
    if rescan:
        batch.status, batch.error = STATUS_QUEUED, ""
    batch.updated_at = utc_now()
    store.put(BUCKET_BATCHES, batch.id, batch.to_record())
    return batch


def queue_scan(store: Store, user_id: int, batch_id: str) -> Batch:
    def apply(record: Record) -> None:
        record["status"] = STATUS_QUEUED
        record["error"] = ""

    mine(store, user_id, batch_id)
    return Batch.from_record(store.update_value(BUCKET_BATCHES, batch_id, apply))


def delete_batch(store: Store, user_id: int, batch_id: str) -> None:
    """The batch, its images' records and thumbnails and faces, and the
    people of its own pool go. Nothing on disk is touched."""
    batch = mine(store, user_id, batch_id)
    store.delete(BUCKET_BATCHES, batch.id)
    _drop_images(store, batch.id)
    people.forget_batch(store, user_id, batch.id)


def _drop_images(store: Store, batch_id: str) -> None:
    gone = {str(key) for key, record in store.all(BUCKET_BATCH_IMAGES) if record["batch_id"] == batch_id}
    with store.transaction() as transaction:
        for image_id in gone:
            transaction.delete(BUCKET_BATCH_IMAGES, image_id)
            transaction.delete(BUCKET_BATCH_THUMBS, image_id)


# --- what the scanner keeps (app/core/batch_queue.py) -------------------------


def walk(batch: Batch) -> dict[str, os.stat_result]:
    """Every image file under the batch's sources, by resolved path. Hidden
    files and folders are skipped, and a folder reached twice (a symlink
    loop) is searched once."""
    found: dict[str, os.stat_result] = {}
    seen_dirs: set[tuple[int, int]] = set()
    for source in batch.sources:
        path = Path(source)
        if path.is_file():
            _take(found, path)
            continue
        if not path.is_dir():
            continue
        for root, dirs, files in os.walk(path, followlinks=True):
            try:
                stat = os.stat(root)
            except OSError:
                dirs[:] = []
                continue
            if (stat.st_dev, stat.st_ino) in seen_dirs:
                dirs[:] = []
                continue
            seen_dirs.add((stat.st_dev, stat.st_ino))
            dirs[:] = sorted(each for each in dirs if not each.startswith("."))
            for name in sorted(files):
                if not name.startswith(".") and os.path.splitext(name)[1].lower() in EXTENSIONS:
                    _take(found, Path(root) / name)
    return found


def _take(found: dict[str, os.stat_result], path: Path) -> None:
    try:
        resolved = str(path.resolve())
        found.setdefault(resolved, os.stat(resolved))
    except OSError:
        pass


def save_images(store: Store, scanned: list[tuple[BatchImage, bytes]]) -> None:
    with store.transaction() as transaction:
        for image, thumb in scanned:
            transaction.put(BUCKET_BATCH_IMAGES, image.id, image.to_record())
            if thumb:
                transaction.put(BUCKET_BATCH_THUMBS, image.id, {"jpeg": base64.b64encode(thumb).decode("ascii")})


def drop_images(store: Store, image_ids: set[str]) -> None:
    with store.transaction() as transaction:
        for image_id in image_ids:
            transaction.delete(BUCKET_BATCH_IMAGES, image_id)
            transaction.delete(BUCKET_BATCH_THUMBS, image_id)


def set_progress(store: Store, batch_id: str, **values: object) -> Batch | None:
    def apply(record: Record) -> None:
        for key, value in values.items():
            record[key] = to_iso(value) if isinstance(value, datetime) else value
        record["updated_at"] = to_iso(utc_now())

    record = store.update_value(BUCKET_BATCHES, batch_id, apply)
    return None if record is None else Batch.from_record(record)


# --- pulling photos out ------------------------------------------------------


def export(store: Store, user_id: int, batch_id: str, image_ids: list[str], folder: str) -> tuple[str, int]:
    """Copies the images into folder (made if it is not there), each name
    numbered in her order (001_name.jpg) so nothing is overwritten and the
    order shows. Answers the folder and how many were copied."""
    batch = mine(store, user_id, batch_id)
    target = Path(folder.strip()).expanduser()
    if not folder.strip() or not target.is_absolute():
        raise BatchError("give the whole path of the folder to copy into, from /")
    chosen = _chosen(store, user_id, batch, image_ids)
    try:
        target.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        raise BatchError(f"could not make that folder: {error.strerror or error}") from None
    width = max(3, len(str(len(chosen))))
    copied = 0
    for number, image in enumerate(chosen, start=1):
        destination = target / f"{number:0{width}d}_{image.name}"
        if destination.exists():
            continue
        try:
            shutil.copy2(image.path, destination)
            copied += 1
        except OSError:
            continue
    return str(target), copied


def chosen_images(store: Store, user_id: int, batch_id: str, image_ids: list[str]) -> list[BatchImage]:
    return _chosen(store, user_id, mine(store, user_id, batch_id), image_ids)


def _chosen(store: Store, user_id: int, batch: Batch, image_ids: list[str]) -> list[BatchImage]:
    out = []
    for image_id in dict.fromkeys(image_ids):
        image = get_image(store, image_id)
        if image is None or image.user_id != user_id or image.batch_id != batch.id:
            raise NoSuchImageError()
        out.append(image)
    if not out:
        raise BatchError("pick at least one image")
    return out


def _register() -> None:
    from app.models.user_data import register_user_data_not_copied

    register_user_data_not_copied("batches", "folders on the server's own disk: the other account adds and scans them itself")


_register()
