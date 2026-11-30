"""Scans batches (app/models/batches.py) in the background: walks each queued
batch's folders, looks at every image that is new or changed since the last
scan, finds its faces with the face queue's engine and groups them
(app/models/people.py), and forgets images whose files have gone.

The database is the queue: a batch is queued or scanning until its scan
finishes, so a scan the server stopped in the middle carries on at the next
start, skipping what it already did. Nothing here may take the server down:
whatever one image raises is recorded on it and the rest carry on.
"""
from __future__ import annotations

import io
import threading
import traceback

from app.core import encryption, faces
from app.core.db import BUCKET_BATCHES, Store
from app.core.face_queue import FaceQueue
from app.core.layout import in_container
from app.models import batches, people, utc_now

SWEEP_SECONDS = 60
# Images grouped together in one transaction: fewer passes over every face.
CHUNK = 16
THUMB_PX = 320


def available() -> bool:
    """Batches read paths on the machine the server runs on, so only a
    server that is not in a container has them."""
    return not in_container()


class BatchQueue:
    def __init__(self, store: Store, face_queue: FaceQueue) -> None:
        self.store = store
        self.faces = face_queue
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if not available():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="batches", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()

    def nudge(self) -> None:
        self._wake.set()

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.sweep()
            except Exception as error:  # noqa: BLE001 -- see the module docstring
                print(f"[batches] sweep broke: {error!r}\n{traceback.format_exc()}", flush=True)
            self._wake.wait(SWEEP_SECONDS)
            self._wake.clear()

    def waiting(self) -> list[batches.Batch]:
        return [
            batches.Batch.from_record(record) for _, record in self.store.all(BUCKET_BATCHES)
            if record.get("status") in (batches.STATUS_QUEUED, batches.STATUS_SCANNING)
        ]

    def sweep(self) -> None:
        for batch in self.waiting():
            if self._stop.is_set():
                return
            try:
                self.scan(batch)
            except faces.FacesOff as error:
                batches.set_progress(self.store, batch.id, status=batches.STATUS_FAILED, error=str(error))
            except Exception as error:  # noqa: BLE001 -- one broken batch must not stop the rest
                print(f"[batches] batch {batch.id} broke: {error!r}\n{traceback.format_exc()}", flush=True)
                batches.set_progress(self.store, batch.id, status=batches.STATUS_FAILED, error=f"the scan stopped: {error}")

    def _still_wanted(self, batch_id: str) -> bool:
        current = batches.get_batch(self.store, batch_id)
        return current is not None and current.status == batches.STATUS_SCANNING and not self._stop.is_set()

    def scan(self, batch: batches.Batch) -> None:
        if not self.faces.on:
            raise faces.FacesOff(self.faces.off_reason or "faces are not being found on this server")
        on_disk = batches.walk(batch)
        known = {image.path: image for image in batches.images_of(self.store, batch.id)}
        gone = {image.id for path, image in known.items() if path not in on_disk}
        if gone:
            with self.faces.lock:
                people.forget_images(self.store, batch.user_id, gone)
            batches.drop_images(self.store, gone)
        todo = [
            (path, stat) for path, stat in on_disk.items()
            if path not in known or known[path].size != stat.st_size or known[path].mtime != stat.st_mtime
        ]
        batches.set_progress(self.store, batch.id, status=batches.STATUS_SCANNING, error="",
                             total=len(todo), done=0, images=len(on_disk))
        done = 0
        for start in range(0, len(todo), CHUNK):
            if not self._still_wanted(batch.id):
                return
            chunk = todo[start:start + CHUNK]
            scanned: list[tuple[batches.BatchImage, bytes]] = []
            found: list[tuple[str, str, list[dict]]] = []
            for path, stat in chunk:
                old = known.get(path)
                image = batches.BatchImage(
                    id=old.id if old else self._new_id(), batch_id=batch.id, user_id=batch.user_id,
                    path=path, size=stat.st_size, mtime=stat.st_mtime,
                )
                thumb = b""
                try:
                    with open(path, "rb") as handle:
                        data = handle.read()
                    thumb, image.width, image.height = _thumbnail(data)
                    faces_here = self.faces.scan_bytes(data)
                    image.faces = len(faces_here)
                    found.append((image.id, "", faces_here))
                except faces.FacesOff:
                    raise
                except Exception as error:  # noqa: BLE001 -- an unreadable image is noted and skipped
                    image.error = str(error)[:200] or error.__class__.__name__
                    found.append((image.id, "", []))
                image.scanned_at = utc_now()
                scanned.append((image, thumb))
            with self.faces.lock:
                people.add_faces_many(self.store, batch.user_id, found, batch_id=batch.id, scope=batch.scope)
            batches.save_images(self.store, scanned)
            done += len(chunk)
            batches.set_progress(self.store, batch.id, done=done)
        count = sum(image.faces for image in batches.images_of(self.store, batch.id))
        if self._still_wanted(batch.id):
            batches.set_progress(self.store, batch.id, status=batches.STATUS_DONE, faces=count, scanned_at=utc_now())

    @staticmethod
    def _new_id() -> str:
        return encryption.url_token(12)


def _thumbnail(data: bytes) -> tuple[bytes, int, int]:
    """A small JPEG of the image, upright, and the upright image's size."""
    from PIL import Image as Pil
    from PIL import ImageOps

    with Pil.open(io.BytesIO(data)) as opened:
        picture = ImageOps.exif_transpose(opened).convert("RGB")
    width, height = picture.size
    picture.thumbnail((THUMB_PX, THUMB_PX))
    out = io.BytesIO()
    picture.save(out, "JPEG", quality=80)
    return out.getvalue(), width, height

