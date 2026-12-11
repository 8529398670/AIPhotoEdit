"""Finds the faces in photos in the background, one photo at a time.

One thread looks every SWEEP_SECONDS (or at once when nudged, after an
upload) for photos whose first version has not been scanned, scans them with
app/core/faces.py and groups the faces (app/models/people.py). It also
forgets the faces of photos that are gone for good. The database is the
queue, so nothing is lost when the server stops: the next start carries on.

Each instance has its own database: a sweep visits every one in turn, with
that database borrowed from the instance manager, and a photo is only ever
grouped with the faces of its own database. One instance failing is logged
and the others are still swept. The engine itself holds no instance's data, so
there is one for the whole server.

Without the face models this does nothing and People says why. Nothing here
may take the server down: whatever one photo raises is logged and skipped.
"""
from __future__ import annotations

import threading
import traceback

from app.core import config_live, faces, instances
from app.core.db import BUCKET_FACE_SCANS, BUCKET_FACES, BUCKET_PHOTOS, Store
from app.models import files, people, photos

SWEEP_SECONDS = 60


class FaceQueue:
    def __init__(self, manager: instances.Manager, settings: config_live.Holder) -> None:
        self.manager = manager
        self.settings = settings
        self.engine: faces.Engine | None = None
        self.off_reason = ""
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        # Photos that could not be scanned, as (scope, photo id): skipped
        # until the next start.
        self._failed: set[tuple[str, str]] = set()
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

    def waiting(self, store: Store) -> list[photos.Photo]:
        """Live photos in store whose first version has not been scanned."""
        done = {str(key): record.get("version_id", "") for key, record in store.all(BUCKET_FACE_SCANS)}
        out = []
        for _, record in store.all(BUCKET_PHOTOS):
            photo = photos.Photo.from_record(record)
            if photo.deleted or not photo.versions or (store.scope, photo.id) in self._failed:
                continue
            if done.get(photo.id) != photo.versions[0].id:
                out.append(photo)
        return out

    def sweep(self) -> int:
        """Scans what is waiting and forgets what is gone, in every database.
        Answers how many photos were scanned."""
        if self.engine is None:
            return 0
        counts: list[int] = []
        failures = self.manager.each_scope(lambda scope, store: counts.append(self.sweep_store(store)))
        for scope, error in failures.items():
            print(f"[faces] sweep of {scope} broke: {error!r}", flush=True)
        return sum(counts)

    def sweep_store(self, store: Store) -> int:
        """sweep for one database."""
        if self.engine is None:
            return 0
        self._forget_gone(store)
        count = 0
        for photo in self.waiting(store):
            if self._stop.is_set():
                break
            try:
                self.scan(store, photo)
                count += 1
            except Exception as error:  # noqa: BLE001 -- one bad photo must not stop the rest
                self._failed.add((store.scope, photo.id))
                print(f"[faces] photo {photo.id} of {store.scope} could not be scanned: {error!r}", flush=True)
        return count

    def scan(self, store: Store, photo: photos.Photo) -> list[people.FaceRecord]:
        """Find and group the faces of photo, a photo of store."""
        assert self.engine is not None
        first = photo.versions[0]
        file = files.get_file(store, first.file_id)
        if file is None:
            raise LookupError("the photo's file is missing")
        data = files.read_bytes(store, file)
        with self._engine_lock:
            found = self.engine.scan(data)
        with self.lock:
            return people.add_faces(store, photo.user_id, photo.id, first.id, found)

    def _forget_gone(self, store: Store) -> None:
        live = {str(key) for key, record in store.all(BUCKET_PHOTOS)}
        # Faces of batch images are the batch queue's to forget (app/core/batch_queue.py).
        known = {record["photo_id"] for _, record in store.all(BUCKET_FACES) if not record.get("batch_id")} | {str(key) for key, _ in store.all(BUCKET_FACE_SCANS)}
        for photo_id in known - live:
            with self.lock:
                people.forget_photo(store, photo_id)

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

    def scan_now(self, store: Store, photo: photos.Photo) -> None:
        """Scans a photo of store now if its first version has not been, for
        when she adds it to a person and wants the answer at once."""
        if self.engine is None:
            raise faces.FacesOff(self.off_reason or "faces are not being found on this server")
        if photo.versions and people.scanned(store, photo.id) != photo.versions[0].id:
            self.scan(store, photo)
