"""Runs AI edit jobs (app/models/edits.py) on a few worker threads.

A job is blocking work: reading the photo, a network call per result that can
take a minute, writing each result as a version. So each runs on its own
thread from a small pool, and the request that asked for it has long since
answered. The database is the queue: the pool only holds ids, so a job that
never reached a thread (the server stopped) is still queued at the next start
and runs then, while one that was mid-way is marked interrupted.

Nothing here may take the server down: whatever a job raises ends that job.
"""
from __future__ import annotations

import traceback
from concurrent.futures import ThreadPoolExecutor

from app.core import config_live
from app.core.config import Config
from app.core.db import Store
from app.models import ai_keys, ai_models, compose, edits, files, images, photos
from app.providers import BY_ID, run
from app.providers.base import FAIL_FAILED, Image, ProviderError

WORKERS = 3


class EditQueue:
    def __init__(self, store: Store, settings: config_live.Holder, workers: int = WORKERS) -> None:
        self.store = store
        self.settings = settings
        self.workers = workers
        self.pool: ThreadPoolExecutor | None = None

    def start(self) -> None:
        """Finish off what a stopped server left running, then queue what was
        waiting."""
        self.pool = ThreadPoolExecutor(max_workers=self.workers, thread_name_prefix="edit")
        for job in edits.unfinished(self.store):
            if job.state == edits.RUNNING:
                self._interrupted(job)
            else:
                self.submit(job.id)

    def stop(self) -> None:
        """Jobs still waiting stay queued for the next start. One mid-call is
        left to finish or die with the process; the next start tidies it."""
        if self.pool is not None:
            self.pool.shutdown(wait=False, cancel_futures=True)
            self.pool = None

    def submit(self, job_id: str) -> None:
        if self.pool is not None:
            self.pool.submit(self._run, job_id)

    def _interrupted(self, job: edits.Job) -> None:
        if job.month:
            ai_keys.give_back(self.store, job.user_id, job.month, job.count - len(job.made))
        edits.interrupted(self.store, job.id)

    def _run(self, job_id: str) -> None:
        try:
            self._work(job_id)
        except Exception as error:  # noqa: BLE001 -- see the module docstring
            print(f"[edits] job {job_id} broke: {error!r}\n{traceback.format_exc()}", flush=True)
            try:
                edits.finish(self.store, job_id, [], "something went wrong on the server: try again", FAIL_FAILED)
            except Exception:  # noqa: BLE001
                pass

    def _input(self, cfg: Config, job: edits.Job, ref: dict) -> Image:
        """Another of the person's photo versions, ready to send, or
        LookupError when it is gone or not theirs."""
        photo = photos.get_photo(self.store, ref.get("photo_id", ""))
        if photo is None or photo.deleted or photo.user_id != job.user_id:
            raise LookupError(ref)
        version = photo.version(ref.get("version_id", ""))
        file = None if version is None or version.deleted else files.get_file(self.store, version.file_id)
        if file is None:
            raise LookupError(ref)
        return images.for_service(files.read_bytes(cfg, file))

    def _work(self, job_id: str) -> None:
        job = edits.get_job(self.store, job_id)
        if job is None or job.state != edits.QUEUED:
            return  # cancelled while it waited
        cfg = self.settings.get()
        job = edits.start(self.store, job_id)

        photo = photos.get_photo(self.store, job.photo_id)
        parent = None if photo is None or photo.deleted else photo.version(job.parent_id)
        file = None if parent is None else files.get_file(self.store, parent.file_id)
        if parent is None or file is None:
            edits.finish(self.store, job_id, [], "the photo or version was deleted before the edit started", edits.KIND_PHOTO)
            return
        try:
            source = images.for_service(files.read_bytes(cfg, file))
            extra = [self._input(cfg, job, each) for each in job.inputs]
        except (files.FileMissingError, images.ImageError) as error:
            edits.finish(self.store, job_id, [], f"could not read the photo: {error}", edits.KIND_PHOTO)
            return
        except LookupError:
            edits.finish(self.store, job_id, [], "a photo it uses was deleted before the edit started", edits.KIND_PHOTO)
            return
        provider = BY_ID.get(job.provider)
        cutout = job.mode == edits.MODE_CUTOUT
        model = (provider.cutout_model(job.model) if cutout else None) if provider else None
        model = model or (ai_models.model_of(self.store, provider, job.model) if provider else None)
        model = model or (provider.model(job.model) if provider else None)
        max_images = model.max_images if model else 1 + len(extra)
        prompt, guide = compose.plan(job.mode, job.prompt, job.box, len(extra), max_images)
        sent = [source, *extra]
        if guide and job.box is not None:
            try:
                sent.append(compose.guide_image(source, job.box))
            except (OSError, ValueError) as error:
                edits.finish(self.store, job_id, [], f"could not mark where the person goes: {error}", edits.KIND_PHOTO)
                return

        label = provider.label if provider else job.provider
        title = photo.title if photo else "photo"

        def on_start(key_source: str, month: str) -> None:
            edits.started(self.store, job_id, key_source, month)

        def on_result(result: Image) -> None:
            current = edits.get_job(self.store, job_id)
            first = current is None or not current.made
            name = f"{title}-{job.provider}-{len(current.made) + 1 if current else 1}"
            image = images.result_image(self.store, cfg, job.user_id, name, result)
            ai = {"provider": job.provider, "model": job.model, "prompt": job.prompt, "job": job_id, "preset_id": job.preset_id}
            if job.mode:
                ai.update(mode=job.mode, inputs=[dict(each) for each in job.inputs], box=job.box)
            try:
                _, version = photos.add_version(
                    self.store, cfg, job.photo_id, job.user_id, job.parent_id, photos.OP_AI, image, None, ai=ai, make_current=first,
                )
            except photos.PhotoError:
                for file_id in (image.file_id, image.thumb_id):
                    files.delete_file(self.store, file_id, job.user_id)
                raise
            edits.add_result(self.store, job_id, version.id)

        try:
            outcome = run.edit(
                self.store, cfg.secret_key, job.user_id, job.provider, job.model, prompt, sent, job.count,
                on_start=on_start, on_result=on_result, stop=lambda: edits.stopping(self.store, job_id),
                cutout=cutout,
            )
        except run.EditError as error:
            edits.finish(self.store, job_id, [], str(error), FAIL_FAILED)
            return
        except ai_keys.AiKeyError as error:
            edits.finish(self.store, job_id, [], str(error), "key")
            return
        except ProviderError as error:
            edits.finish(self.store, job_id, [], str(error), error.kind)
            return
        except photos.PhotoError as error:
            edits.finish(self.store, job_id, [], f"{label}'s result could not be saved: {error}", edits.KIND_PHOTO)
            return
        except (images.ImageError, files.FileQuotaError, files.FileTooLargeError) as error:
            if isinstance(error, files.FileQuotaError):
                message = "your storage is full: delete some photos or versions"
            elif isinstance(error, files.FileTooLargeError):
                message = "the result is larger than a file may be here"
            else:
                message = str(error)
            edits.finish(self.store, job_id, [], f"{label}'s result could not be saved: {message}", FAIL_FAILED)
            return
        edits.finish(self.store, job_id, outcome.failures)
