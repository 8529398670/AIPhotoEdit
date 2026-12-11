"""Runs AI edit jobs (app/models/edits.py) on a few worker threads.

A job is blocking work: reading the photo, a network call per result that can
take a minute, writing each result as a version. So each runs on its own
thread from a small pool, and the request that asked for it has long since
answered. The database is the queue: the pool only holds ids, so a job that
never reached a thread (the server stopped) is still queued at the next start
and runs then, while one that was mid-way is marked interrupted.

Each instance has its own database, so a job is named by its scope (the
instance id, store.scope) as well as its id, and runs with that database
borrowed from the instance manager for as long as it takes. A job never sees
another instance's records, files or AI keys.

Nothing here may take the server down: whatever a job raises ends that job.
"""
from __future__ import annotations

import traceback
from concurrent.futures import ThreadPoolExecutor
from typing import Callable

from app.core import config_live, instances
from app.core.db import Store
from app.models import ai_keys, ai_models, batches, compose, edits, files, images, people, photos
from app.providers import BY_ID, run
from app.providers.base import FAIL_FAILED, Image, ProviderError

WORKERS = 3


def open_scope(manager: instances.Manager, scope: str) -> tuple[Store, Callable[[], None]]:
    """The database of a scope, and the function that gives it back: control.db
    as is, an instance's borrowed from the manager (instances.Unknown or
    Offline when it is archived or being restored)."""
    if scope == instances.CONTROL_SCOPE:
        return manager.control, lambda: None
    return manager.acquire(scope)


class EditQueue:
    def __init__(self, manager: instances.Manager, settings: config_live.Holder, workers: int = WORKERS, faces=None) -> None:  # noqa: ANN001
        self.manager = manager
        # app/core/face_queue.FaceQueue, to score results by likeness; None or
        # off and they are not scored.
        self.faces = faces
        self.settings = settings
        self.workers = workers
        self.pool: ThreadPoolExecutor | None = None

    def start(self) -> None:
        """Finish off what a stopped server left running, then queue what was
        waiting, in every database. One that fails is reported and the rest
        still start."""
        self.pool = ThreadPoolExecutor(max_workers=self.workers, thread_name_prefix="edit")
        for scope, error in self.manager.each_scope(self._resume).items():
            print(f"[edits] could not resume the jobs of {scope}: {error!r}", flush=True)

    def _resume(self, scope: str, store: Store) -> None:
        for job in edits.unfinished(store):
            if job.state == edits.RUNNING:
                self._interrupted(store, job)
            else:
                self.submit(scope, job.id)

    def stop(self) -> None:
        """Jobs still waiting stay queued for the next start. One mid-call is
        left to finish or die with the process; the next start tidies it."""
        if self.pool is not None:
            self.pool.shutdown(wait=False, cancel_futures=True)
            self.pool = None

    def submit(self, scope: str, job_id: str) -> None:
        """Queue a job of the database whose scope is scope (store.scope of
        the request that made it)."""
        if self.pool is not None:
            self.pool.submit(self._run, scope, job_id)

    def _interrupted(self, store: Store, job: edits.Job) -> None:
        if job.month:
            ai_keys.give_back(store, job.user_id, job.month, job.count - len(job.made))
        edits.interrupted(store, job.id)

    def _person(self, store: Store, job: edits.Job, budget: int) -> tuple[people.Person | None, list[Image]]:
        """The person an edit is about, and up to budget close-ups of their
        best faces to send as their likeness. Faces whose photo is gone are
        skipped; none at all is fine (the edit just has less to go on)."""
        if not job.person_id:
            return None, []
        person = people.get_person(store, job.person_id)
        if person is None or person.user_id != job.user_id:
            return None, []
        faces = [face for face in people.faces_of_user(store, job.user_id) if face.person_id == person.id and not face.ignored]
        pictures: list[Image] = []
        for face in people.refs_of(person, faces):
            if len(pictures) >= budget:
                break
            if face.batch_id:
                # A face from a batch image: read from disk, where it was found.
                try:
                    pictures.append(compose.face_picture(batches.read_image(store, face.photo_id), face.box))
                except (LookupError, OSError, ValueError):
                    pass
                continue
            photo = photos.get_photo(store, face.photo_id)
            version = None if photo is None or photo.deleted else photo.version(face.version_id)
            file = None if version is None else files.get_file(store, version.file_id)
            if file is None:
                continue
            try:
                pictures.append(compose.face_picture(files.read_bytes(store, file), face.box))
            except (files.FileMissingError, OSError, ValueError):
                continue
        return person, pictures

    def _headcount(self, source: Image) -> int | None:
        """How many faces the photo has, so an insert can be told to end with
        one more (models otherwise tend to swap someone out), or None when
        faces are off or cannot be found."""
        if self.faces is None or not self.faces.on:
            return None
        try:
            return len(self.faces.embed(source.data)) or None
        except Exception:  # noqa: BLE001 -- a count is a nicety, never a failure
            return None

    def _identity(self, store: Store, job: edits.Job, result: Image) -> float | None:
        """How much the face where the person went looks like them (cosine
        with their average face; about 0.4 and up is them), or None when it
        cannot be told."""
        if self.faces is None or not self.faces.on or job.box is None:
            return None
        try:
            found = [face for face in self.faces.embed(result.data) if compose.inside(face.box, job.box)]
        except Exception:  # noqa: BLE001 -- a score is a nicety, never a failure
            return None
        if not found:
            return 0.0
        return max(people.likeness(store, job.person_id, face.embedding) for face in found)

    def _run(self, scope: str, job_id: str) -> None:
        try:
            store, release = open_scope(self.manager, scope)
        except instances.InstanceError as error:
            # Archived, or being restored: the job stays as it is in its own
            # database, and the next start picks it up if the instance is back.
            print(f"[edits] job {job_id} of {scope} not run: {error}", flush=True)
            return
        try:
            self._work(store, job_id)
        except Exception as error:  # noqa: BLE001 -- see the module docstring
            print(f"[edits] job {job_id} of {scope} broke: {error!r}\n{traceback.format_exc()}", flush=True)
            try:
                edits.finish(store, job_id, [], "something went wrong on the server: try again", FAIL_FAILED)
            except Exception:  # noqa: BLE001
                pass
        finally:
            release()

    def _input(self, store: Store, job: edits.Job, ref: dict) -> Image:
        """Another of the person's photo versions, ready to send, or
        LookupError when it is gone or not theirs."""
        photo = photos.get_photo(store, ref.get("photo_id", ""))
        if photo is None or photo.deleted or photo.user_id != job.user_id:
            raise LookupError(ref)
        version = photo.version(ref.get("version_id", ""))
        file = None if version is None or version.deleted else files.get_file(store, version.file_id)
        if file is None:
            raise LookupError(ref)
        return images.for_service(files.read_bytes(store, file))

    def _work(self, store: Store, job_id: str) -> None:
        job = edits.get_job(store, job_id)
        if job is None or job.state != edits.QUEUED:
            return  # cancelled while it waited
        cfg = self.settings.get()
        job = edits.start(store, job_id)

        photo = photos.get_photo(store, job.photo_id)
        parent = None if photo is None or photo.deleted else photo.version(job.parent_id)
        file = None if parent is None else files.get_file(store, parent.file_id)
        if parent is None or file is None:
            edits.finish(store, job_id, [], "the photo or version was deleted before the edit started", edits.KIND_PHOTO)
            return
        try:
            source = images.for_service(files.read_bytes(store, file))
            extra = [self._input(store, job, each) for each in job.inputs]
        except (files.FileMissingError, images.ImageError) as error:
            edits.finish(store, job_id, [], f"could not read the photo: {error}", edits.KIND_PHOTO)
            return
        except LookupError:
            edits.finish(store, job_id, [], "a photo it uses was deleted before the edit started", edits.KIND_PHOTO)
            return
        provider = BY_ID.get(job.provider)
        cutout = job.mode == edits.MODE_CUTOUT
        model = (provider.cutout_model(job.model) if cutout else None) if provider else None
        model = model or (ai_models.model_of(store, provider, job.model) if provider else None)
        model = model or (provider.model(job.model) if provider else None)
        max_images = model.max_images if model else 1 + len(extra)
        _, guide = compose.plan(job.mode, job.prompt, job.box, len(extra), max_images)
        person, likeness = self._person(store, job, compose.ref_budget(job.mode, len(extra), guide, max_images))
        if job.mode == edits.MODE_SWAP and person is not None and extra:
            # The face to swap in, close up, rather than its whole photo.
            source_face = next((face for face in people.faces_of_photo(store, job.inputs[0].get("photo_id", ""))
                                if face.person_id == person.id), None)
            if source_face is not None:
                try:
                    extra[0] = compose.face_picture(extra[0].data, source_face.box, margin=0.8)
                except (OSError, ValueError):
                    pass
        headcount = self._headcount(source) if job.mode == edits.MODE_INSERT else None
        prompt, guide = compose.plan(job.mode, job.prompt, job.box, len(extra), max_images, len(likeness),
                                     person.description if person else "", headcount)
        sent = [source, *extra]
        if guide and job.box is not None:
            try:
                sent.append(compose.guide_image(source, job.box))
            except (OSError, ValueError) as error:
                edits.finish(store, job_id, [], f"could not mark where the person goes: {error}", edits.KIND_PHOTO)
                return
        sent.extend(likeness)

        label = provider.label if provider else job.provider
        title = photo.title if photo else "photo"

        def on_start(key_source: str, month: str) -> None:
            edits.started(store, job_id, key_source, month)

        def on_result(result: Image) -> None:
            current = edits.get_job(store, job_id)
            first = current is None or not current.made
            name = f"{title}-{job.provider}-{len(current.made) + 1 if current else 1}"
            image = images.result_image(store, cfg, job.user_id, name, result)
            ai = {"provider": job.provider, "model": job.model, "prompt": job.prompt, "job": job_id, "preset_id": job.preset_id}
            if job.mode:
                ai.update(mode=job.mode, inputs=[dict(each) for each in job.inputs], box=job.box)
            if job.person_id:
                ai.update(person_id=job.person_id, identity=self._identity(store, job, result))
            try:
                _, version = photos.add_version(
                    store, cfg, job.photo_id, job.user_id, job.parent_id, photos.OP_AI, image, None, ai=ai, make_current=first,
                )
            except photos.PhotoError:
                for file_id in (image.file_id, image.thumb_id):
                    files.delete_file(store, file_id, job.user_id)
                raise
            edits.add_result(store, job_id, version.id)

        try:
            outcome = run.edit(
                store, job.user_id, job.provider, job.model, prompt, sent, job.count,
                on_start=on_start, on_result=on_result, stop=lambda: edits.stopping(store, job_id),
                cutout=cutout,
            )
        except run.EditError as error:
            edits.finish(store, job_id, [], str(error), FAIL_FAILED)
            return
        except ai_keys.AiKeyError as error:
            edits.finish(store, job_id, [], str(error), "key")
            return
        except ProviderError as error:
            edits.finish(store, job_id, [], str(error), error.kind)
            return
        except photos.PhotoError as error:
            edits.finish(store, job_id, [], f"{label}'s result could not be saved: {error}", edits.KIND_PHOTO)
            return
        except (images.ImageError, files.FileQuotaError, files.FileTooLargeError) as error:
            if isinstance(error, files.FileQuotaError):
                message = "your storage is full: delete some photos or versions"
            elif isinstance(error, files.FileTooLargeError):
                message = "the result is larger than a file may be here"
            else:
                message = str(error)
            edits.finish(store, job_id, [], f"{label}'s result could not be saved: {message}", FAIL_FAILED)
            return
        edits.finish(store, job_id, outcome.failures)
