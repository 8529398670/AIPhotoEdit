"""Saved prompts, offered as one-tap buttons beside the prompt box.

Two kinds in one bucket: the shared list everyone sees, kept by the owner
(user_id None), and each person's own (user_id theirs). A preset is a label
and a prompt, nothing more: which service runs it stays the picker's choice.

The shared list starts with SEEDS the first time anyone asks for it; the
marker record SEEDED_KEY says that has happened, so an owner who deletes them
all is not given them back.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from app.core import encryption
from app.core.db import BUCKET_PRESETS, Record, Store
from app.models import RestoreGoneError, deleted_long_ago, from_iso, mark_deleted, to_iso, unmark_deleted, utc_now

LABEL_MAX = 40
PROMPT_MAX = 2000
MAX_OWN = 50
MAX_SHARED = 50
SEEDED_KEY = "_seeded"

SEEDS = (
    ("Fix lighting", "Fix the lighting and colours so the photo looks natural and well exposed. Keep everyone's faces, expressions and clothes exactly as they are."),
    ("Sharper", "Make the photo sharper and clearer, and remove noise and blur. Change nothing else."),
    ("Christmas background", "Replace the background with a cosy Christmas scene with a decorated tree and warm lights. Keep the people, their faces, poses and clothes exactly as they are."),
    ("Restore old photo", "Restore this old photo: remove scratches, dust, creases and fading, and bring back natural colour. Keep every face exactly as it is."),
    ("Remove clutter", "Remove distracting clutter from the background, such as cables, outlets and stray objects. Keep the people exactly as they are."),
)


class PresetError(Exception):
    """A rule saying no. The message is shown as it is."""


class NoSuchPresetError(PresetError):
    def __init__(self) -> None:
        super().__init__("no such preset")


class BadPresetError(PresetError):
    def __init__(self) -> None:
        super().__init__(f"a preset needs a label of 1-{LABEL_MAX} characters and a prompt of 1-{PROMPT_MAX}")


class TooManyPresetsError(PresetError):
    def __init__(self, limit: int) -> None:
        super().__init__(f"there can be at most {limit} presets here: delete one first")


@dataclass
class Preset:
    id: str
    user_id: int | None
    label: str
    prompt: str
    created_at: datetime
    created_by: int | None
    deleted_at: datetime | None = None
    deleted_by: int | None = None

    @property
    def shared(self) -> bool:
        return self.user_id is None

    def to_record(self) -> Record:
        return {
            "id": self.id,
            "user_id": self.user_id,
            "label": self.label,
            "prompt": self.prompt,
            "created_at": to_iso(self.created_at),
            "created_by": self.created_by,
            "deleted_at": to_iso(self.deleted_at),
            "deleted_by": self.deleted_by,
        }

    @classmethod
    def from_record(cls, record: Record) -> "Preset":
        return cls(
            id=record["id"],
            user_id=record.get("user_id"),
            label=record["label"],
            prompt=record["prompt"],
            created_at=from_iso(record["created_at"]),
            created_by=record.get("created_by"),
            deleted_at=from_iso(record.get("deleted_at")),
            deleted_by=record.get("deleted_by"),
        )


def _clean(label: str, prompt: str) -> tuple[str, str]:
    label = " ".join(label.split())
    prompt = prompt.strip()
    if not 1 <= len(label) <= LABEL_MAX or not 1 <= len(prompt) <= PROMPT_MAX:
        raise BadPresetError()
    return label, prompt


def _seed(store: Store) -> None:
    if store.get(BUCKET_PRESETS, SEEDED_KEY) is not None:
        return
    with store.transaction() as transaction:
        if transaction.get(BUCKET_PRESETS, SEEDED_KEY) is not None:
            return
        now = utc_now()
        for label, prompt in SEEDS:
            preset = Preset(id=encryption.url_token(9), user_id=None, label=label, prompt=prompt, created_at=now, created_by=None)
            transaction.put(BUCKET_PRESETS, preset.id, preset.to_record())
        transaction.put(BUCKET_PRESETS, SEEDED_KEY, {"seeded_at": to_iso(now)})


def _all(store: Store) -> list[Preset]:
    return [Preset.from_record(record) for key, record in store.all(BUCKET_PRESETS) if key != SEEDED_KEY]


def list_presets(store: Store, user_id: int) -> list[Preset]:
    """The shared presets, then the person's own, each oldest first."""
    _seed(store)
    found = [preset for preset in _all(store) if preset.deleted_at is None and preset.user_id in (None, user_id)]
    found.sort(key=lambda preset: (not preset.shared, preset.created_at))
    return found


def get_preset(store: Store, preset_id: str) -> Preset | None:
    if preset_id == SEEDED_KEY:
        return None
    record = store.get(BUCKET_PRESETS, preset_id)
    return None if record is None else Preset.from_record(record)


def create_preset(store: Store, owner: int | None, label: str, prompt: str, actor_id: int) -> Preset:
    """owner None is a shared preset; the caller has checked the actor may."""
    label, prompt = _clean(label, prompt)
    preset = Preset(id=encryption.url_token(9), user_id=owner, label=label, prompt=prompt, created_at=utc_now(), created_by=actor_id)
    limit = MAX_SHARED if owner is None else MAX_OWN
    with store.transaction() as transaction:
        live = sum(
            1 for key, record in transaction.all(BUCKET_PRESETS)
            if key != SEEDED_KEY and record.get("user_id") == owner and record.get("deleted_at") is None
        )
        if live >= limit:
            raise TooManyPresetsError(limit)
        transaction.put(BUCKET_PRESETS, preset.id, preset.to_record())
    return preset


def delete_preset(store: Store, preset_id: str, actor_id: int) -> Preset:
    def apply(record: Record) -> None:
        if record.get("deleted_at") is not None:
            raise NoSuchPresetError()
        mark_deleted(record, actor_id)

    record = store.update_value(BUCKET_PRESETS, preset_id, apply)
    if record is None:
        raise NoSuchPresetError()
    return Preset.from_record(record)


def restore_preset(store: Store, preset_id: str, actor_id: int) -> Preset:
    def apply(record: Record) -> None:
        unmark_deleted(record, actor_id, False, None)

    record = store.update_value(BUCKET_PRESETS, preset_id, apply)
    if record is None:
        raise RestoreGoneError()
    return Preset.from_record(record)


def sweep_presets(store: Store, accounts: set[int]) -> int:
    """Presets past their undo window, and those of accounts that are gone."""
    removed = 0
    for key, record in store.all(BUCKET_PRESETS):
        if key == SEEDED_KEY:
            continue
        owner = record.get("user_id")
        if deleted_long_ago(record) or (owner is not None and owner not in accounts):
            store.delete(BUCKET_PRESETS, key)
            removed += 1
    return removed


def _register() -> None:
    """A person's own presets go with a copy and a mirror, labels by the clash
    rule. The shared list (user_id None) is everyone's and is never touched."""
    from app.models.user_data import register_user_data_records

    register_user_data_records("presets", BUCKET_PRESETS, name_field="label", name_max=LABEL_MAX)


_register()
