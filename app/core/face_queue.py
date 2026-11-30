"""Finds the faces in photos in the background, one photo at a time.

One thread looks every SWEEP_SECONDS (or at once when nudged, after an
upload) for photos whose first version has not been scanned, scans them with
app/core/faces.py and groups the faces (app/models/people.py). It also
forgets the faces of photos that are gone for good. The database is the
queue, so nothing is lost when the server stops: the next start carries on.

Without the face models this does nothing and People says why. Nothing here
may take the server down: whatever one photo raises is logged and skipped.
"""
from __future__ import annotations

import threading
import traceback

from app.core import config_live, faces
from app.core.db import BUCKET_FACE_SCANS, BUCKET_FACES, BUCKET_PHOTOS, Store
from app.models import files, people, photos

SWEEP_SECONDS = 60


class FaceQueue:
    def __init__(self, store: Store, settings: config_live.Holder) -> None:
        self.store = store
        self.settings = settings
        self.engine: faces.Engine | None = None
        self.off_reason = ""
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._failed: set[str] = set()
        # lock: held while faces and people change. The engine's networks
        # are not safe to use from two threads at once: _engine_lock.
        self.lock = threading.Lock()
        self._engine_lock = threading.Lock()

    def start(self) -> None:
        self._load()
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="faces", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()

    def nudge(self) -> None:
        self._wake.set()

    @property
    def on(self) -> bool:
        return self.engine is not None

    def _load(self) -> None:
        cfg = self.settings.get()
        try:
            self.engine = faces.Engine(cfg.app_dir)
            self.off_reason = ""
        except faces.FacesOff as error:
            self.engine = None
            self.off_reason = str(error)
        except Exception as error:  # noqa: BLE001 -- a broken model file must not stop the server
            self.engine = None
            self.off_reason = f"the face models could not be loaded: {error}"

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.sweep()
            except Exception as error:  # noqa: BLE001 -- see the module docstring
                print(f"[faces] sweep broke: {error!r}\n{traceback.format_exc()}", flush=True)
            self._wake.wait(SWEEP_SECONDS)
            self._wake.clear()

    def waiting(self) -> list[photos.Photo]:
        """Live photos whose first version has not been scanned."""
        done = {str(key): record.get("version_id", "") for key, record in self.store.all(BUCKET_FACE_SCANS)}
        out = []
        for _, record in self.store.all(BUCKET_PHOTOS):
            photo = photos.Photo.from_record(record)
            if photo.deleted or not photo.versions or photo.id in self._failed:
                continue
            if done.get(photo.id) != photo.versions[0].id:
                out.append(photo)
        return out

    def sweep(self) -> int:
        """Scans what is waiting and forgets what is gone. Answers how many
        photos were scanned."""
        if self.engine is None:
            return 0
        self._forget_gone()
        count = 0
        for photo in self.waiting():
            if self._stop.is_set():
                break
            try:
                self.scan(photo)
                count += 1
            except Exception as error:  # noqa: BLE001 -- one bad photo must not stop the rest
                self._failed.add(photo.id)
                print(f"[faces] photo {photo.id} could not be scanned: {error!r}", flush=True)
        return count

    def scan(self, photo: photos.Photo) -> list[people.FaceRecord]:
        assert self.engine is not None
        cfg = self.settings.get()
        first = photo.versions[0]
        file = files.get_file(self.store, first.file_id)
        if file is None:
            raise LookupError("the photo's file is missing")
        data = files.read_bytes(cfg, file)
        with self._engine_lock:
            found = self.engine.scan(data)
        with self.lock:
            return people.add_faces(self.store, photo.user_id, photo.id, first.id, found)

    def _forget_gone(self) -> None:
        live = {str(key) for key, record in self.store.all(BUCKET_PHOTOS)}
        # Faces of batch images are the batch queue's to forget (app/core/batch_queue.py).
        known = {record["photo_id"] for _, record in self.store.all(BUCKET_FACES) if not record.get("batch_id")} | {str(key) for key, _ in self.store.all(BUCKET_FACE_SCANS)}
        for photo_id in known - live:
            with self.lock:
                people.forget_photo(self.store, photo_id)

    def scan_bytes(self, data: bytes) -> list[dict]:
        """The faces in an image file, as people.add_faces takes them, for
        the batch queue. FacesOff when the models are not here."""
        if self.engine is None:
            raise faces.FacesOff(self.off_reason or "faces are not being found on this server")
        with self._engine_lock:
            return self.engine.scan(data)

    def embed(self, data: bytes) -> list[faces.Face]:
        """Faces in an image, for scoring a result: none when off."""
        if self.engine is None:
            return []
        with self._engine_lock:
            return self.engine.faces(data)

    def scan_now(self, photo: photos.Photo) -> None:
        """Scans a photo now if its first version has not been, for when she
        adds it to a person and wants the answer at once."""
        if self.engine is None:
            raise faces.FacesOff(self.off_reason or "faces are not being found on this server")
        if photo.versions and people.scanned(self.store, photo.id) != photo.versions[0].id:
            self.scan(photo)
