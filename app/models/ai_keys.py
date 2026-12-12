"""Keys for the AI services, and who may spend the server's.

Two kinds of key, one record each in BUCKET_AI_KEYS, the key itself sealed
with its own subkey of secret.key (like a webhook secret) on top of the
record's encryption:

- a server key ("server:<provider>"), which the owner adds; and
- a person's own key ("user:<id>:<provider>"), which anyone adds for
  themselves and which is used in place of the server's.

No route ever hands a key back: only its last four characters (hint).

Who may use the server's keys is the allowance: a number of AI edits a month,
per person, set by the owner (BUCKET_AI_USAGE, "limit:<id>"), or the default
everyone gets ("default"). 0 means none. The owner is never limited; it is
their bill. Use is counted per calendar month (UTC) in "use:<id>:<YYYY-MM>".
An edit on a person's own key, or on PhotoCraft, is not counted.

Each result counts as one edit, so "more like this" with four results is
four. An edit is reserved before the call and handed back if it fails, so two
edits at once cannot both take the last one.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from app.core import encryption
from app.core.db import BUCKET_AI_KEYS, BUCKET_AI_USAGE, Record, Store
from app.models import deleted_long_ago, from_iso, mark_deleted, to_iso, unmark_deleted, utc_now
from app.models import users

KEY_MAX = 400
# What a new account gets on the server's keys each month until the owner
# says otherwise.
DEFAULT_MONTHLY = 20
MONTHLY_MAX = 100000
# How many months of use are kept, for the owner's screen.
KEEP_MONTHS = 13

SOURCE_OWN = "own"
SOURCE_SERVER = "server"
SOURCE_NONE = "none"  # PhotoCraft: no key at all


class AiKeyError(Exception):
    """A rule saying no. The message is shown as it is."""


class BadKeyError(AiKeyError):
    def __init__(self) -> None:
        super().__init__(f"a key is 8-{KEY_MAX} characters with no spaces")


class NoKeyError(AiKeyError):
    def __init__(self) -> None:
        super().__init__("no such key")


class NoServiceError(AiKeyError):
    def __init__(self, service: str) -> None:
        super().__init__(f"{service} is not set up: add your own key on the AI services screen, or ask the owner to add one")


class AllowanceUsedError(AiKeyError):
    def __init__(self, limit: int, wanted: int, left: int) -> None:
        if limit == 0:
            message = "you have no AI edits on the shared keys; add your own key, or ask the owner for some"
        else:
            message = f"that needs {wanted} AI edit{'s' if wanted != 1 else ''} and you have {left} left this month on the shared keys"
        super().__init__(message)


@dataclass
class Key:
    provider: str
    user_id: int | None  # None for a server key
    secret: str  # sealed
    hint: str
    created_at: datetime
    created_by: int
    # Whether the provider accepted it when it was added. fal and the like
    # have no way to ask, so their keys are first proven by an edit.
    checked: bool = True
    # Why it is not checked yet, in the service's words ("the account is
    # locked: no balance"), or "" when there is nothing to say.
    note: str = ""
    deleted_at: datetime | None = None
    deleted_by: int | None = None

    @classmethod
    def from_record(cls, record: Record) -> "Key":
        return cls(
            provider=record["provider"],
            user_id=record.get("user_id"),
            secret=record["secret"],
            hint=record.get("hint", ""),
            created_at=from_iso(record["created_at"]),  # type: ignore[arg-type]
            created_by=record.get("created_by", 0),
            checked=record.get("checked", True),
            note=record.get("note", ""),
            deleted_at=from_iso(record.get("deleted_at")),
            deleted_by=record.get("deleted_by"),
        )

    def to_record(self) -> Record:
        return {
            "provider": self.provider,
            "user_id": self.user_id,
            "secret": self.secret,
            "hint": self.hint,
            "created_at": to_iso(self.created_at),
            "created_by": self.created_by,
            "checked": self.checked,
            "note": self.note,
            "deleted_at": to_iso(self.deleted_at) if self.deleted_at else None,
            "deleted_by": self.deleted_by,
        }


def server_slot(provider: str) -> str:
    return f"server:{provider}"


def user_slot(user_id: int, provider: str) -> str:
    return f"user:{user_id}:{provider}"


def valid_key(value: object) -> bool:
    return isinstance(value, str) and 8 <= len(value) <= KEY_MAX and value.isprintable() and not any(char.isspace() for char in value)


def hint_of(value: str) -> str:
    return value[-4:]


def put_key(store: Store, slot: str, provider: str, user_id: int | None, value: str, actor_id: int, checked: bool, note: str = "") -> Key:
    """Adds or replaces the key in a slot. Replacing is final, like rotating
    a password: the old one is not kept. Sealed under store.root, the root key
    of the database it is stored in (its instance's own), so a key copied to
    another instance does not open there."""
    if not valid_key(value):
        raise BadKeyError()
    key = Key(
        provider=provider,
        user_id=user_id,
        secret=encryption.xchacha_encrypt_string(encryption.subkey(store.root, encryption.PURPOSE_AI_KEYS), value),
        hint=hint_of(value),
        created_at=utc_now(),
        created_by=actor_id,
        checked=checked,
        note="" if checked else note[:300],
    )
    store.put(BUCKET_AI_KEYS, slot, key.to_record())
    return key


def get_key(store: Store, slot: str) -> Key | None:
    """A live key, or None."""
    record = store.get(BUCKET_AI_KEYS, slot)
    if record is None or record.get("deleted_at") is not None:
        return None
    return Key.from_record(record)


def open_key(store: Store, key: Key) -> str:
    """The key in the clear. store is the database key was read from: it was
    sealed under that database's root key (see put_key)."""
    return encryption.xchacha_decrypt_string(encryption.subkey(store.root, encryption.PURPOSE_AI_KEYS), key.secret)


def mark_checked(store: Store, slot: str) -> None:
    def mark(record: Record) -> None:
        record["checked"] = True
        record["note"] = ""

    store.update_value(BUCKET_AI_KEYS, slot, mark)


def delete_key(store: Store, slot: str, actor_id: int) -> None:
    if get_key(store, slot) is None:
        raise NoKeyError()
    store.update_value(BUCKET_AI_KEYS, slot, lambda record: mark_deleted(record, actor_id))


def restore_key(store: Store, slot: str, actor_id: int, actor_is_admin: bool) -> None:
    """Undo for delete_key. Raises a RestoreError when it may not happen."""
    if store.get(BUCKET_AI_KEYS, slot) is None:
        raise NoKeyError()
    owner = users.get_owner_id(store)
    store.update_value(BUCKET_AI_KEYS, slot, lambda record: unmark_deleted(record, actor_id, actor_is_admin, owner))


def server_keys(store: Store) -> dict[str, Key]:
    """Live server keys, by provider."""
    found: dict[str, Key] = {}
    for slot, record in store.all(BUCKET_AI_KEYS):
        if str(slot).startswith("server:") and record.get("deleted_at") is None:
            found[record["provider"]] = Key.from_record(record)
    return found


def own_keys(store: Store, user_id: int) -> dict[str, Key]:
    """A person's live keys, by provider."""
    prefix = f"user:{user_id}:"
    found: dict[str, Key] = {}
    for slot, record in store.all(BUCKET_AI_KEYS):
        if str(slot).startswith(prefix) and record.get("deleted_at") is None:
            found[record["provider"]] = Key.from_record(record)
    return found


# -- allowance ------------------------------------------------------------


def month_of(moment: datetime | None = None) -> str:
    return (moment or utc_now()).strftime("%Y-%m")


def default_monthly(store: Store) -> int:
    record = store.get(BUCKET_AI_USAGE, "default")
    return DEFAULT_MONTHLY if record is None else int(record["monthly"])


def set_default_monthly(store: Store, monthly: int) -> None:
    store.put(BUCKET_AI_USAGE, "default", {"monthly": monthly})


def own_monthly(store: Store, user_id: int) -> int | None:
    """The owner's choice for this person, or None to use the default."""
    record = store.get(BUCKET_AI_USAGE, f"limit:{user_id}")
    return None if record is None else record.get("monthly")


def set_monthly(store: Store, user_id: int, monthly: int | None) -> None:
    """None goes back to the default."""
    if monthly is None:
        store.delete(BUCKET_AI_USAGE, f"limit:{user_id}")
    else:
        store.put(BUCKET_AI_USAGE, f"limit:{user_id}", {"monthly": monthly})


def keeps_instance(store: Store, user_id: int) -> bool:
    """Whether this account keeps this instance's shared presets: the owner
    (as the instance's seat) or an instance admin. Not the shared AI keys or
    allowances: those are the owner's bill, so only the owner keeps them and
    only the owner is unlimited (see unlimited)."""
    if users.get_owner_id(store) == user_id:
        return True
    user = users.get_user(store, user_id)
    return user is not None and user.is_instance_admin and not user.disabled


def unlimited(store: Store, user_id: int) -> bool:
    """Only the owner (as the instance's seat): the shared keys are the
    owner's bill, so an instance admin has an allowance like anyone else."""
    return users.get_owner_id(store) == user_id


def monthly_limit(store: Store, user_id: int) -> int | None:
    """This person's allowance this month, or None for no limit (the owner)."""
    if unlimited(store, user_id):
        return None
    chosen = own_monthly(store, user_id)
    return default_monthly(store) if chosen is None else chosen


def used(store: Store, user_id: int, month: str | None = None) -> int:
    record = store.get(BUCKET_AI_USAGE, f"use:{user_id}:{month or month_of()}")
    return 0 if record is None else int(record["count"])


def reserve(store: Store, user_id: int, count: int) -> str:
    """Takes count edits from this month's allowance, or raises
    AllowanceUsedError. Answers the month taken from, for give_back."""
    month = month_of()
    slot = f"use:{user_id}:{month}"
    limit = monthly_limit(store, user_id)
    with store.transaction() as tx:
        record = tx.get(BUCKET_AI_USAGE, slot) or {"count": 0}
        if limit is not None and record["count"] + count > limit:
            raise AllowanceUsedError(limit, count, max(0, limit - record["count"]))
        record["count"] += count
        tx.put(BUCKET_AI_USAGE, slot, record)
    return month


def give_back(store: Store, user_id: int, month: str, count: int) -> None:
    """Returns edits that were reserved and not made."""
    if count <= 0:
        return

    def back(record: Record) -> None:
        record["count"] = max(0, record["count"] - count)

    store.update_value(BUCKET_AI_USAGE, f"use:{user_id}:{month}", back)


# -- choosing a key -------------------------------------------------------


@dataclass
class Choice:
    """The key an edit would use, and where it came from."""

    source: str
    slot: str = ""
    key: Key | None = None


def choose(store: Store, user_id: int, provider: str, needs_key: bool, label: str = "") -> Choice:
    """A person's own key first, then the server's. Raises NoServiceError
    when neither is there. Whether the allowance covers it is reserve's
    question, asked when the edit is made."""
    if not needs_key:
        return Choice(SOURCE_NONE)
    slot = user_slot(user_id, provider)
    key = get_key(store, slot)
    if key is not None:
        return Choice(SOURCE_OWN, slot, key)
    slot = server_slot(provider)
    key = get_key(store, slot)
    if key is not None:
        return Choice(SOURCE_SERVER, slot, key)
    raise NoServiceError(label or provider)


def sweep_ai(store: Store) -> int:
    """Housekeeping: keys deleted past their undo window, keys and limits of
    accounts that have gone, and use older than KEEP_MONTHS. Answers how many
    records went."""
    accounts = {user.id for user in users.list_users(store)}
    removed = store.delete_where(
        BUCKET_AI_KEYS,
        lambda slot, record: deleted_long_ago(record) or (record.get("user_id") is not None and record["user_id"] not in accounts),
    )
    now = utc_now()
    index = now.year * 12 + now.month - 1 - KEEP_MONTHS
    oldest = f"{index // 12:04d}-{index % 12 + 1:02d}"

    def stale(slot: object, record: Record) -> bool:
        parts = str(slot).split(":")
        if parts[0] in ("limit", "use") and parts[1].isdigit() and int(parts[1]) not in accounts:
            return True
        return parts[0] == "use" and len(parts) == 3 and parts[2] < oldest

    return removed + store.delete_where(BUCKET_AI_USAGE, stale)


def _register() -> None:
    """A person's own AI keys are secrets and are never registered, so never
    copied. Their allowance and use are the owner's to set, per account."""
    from app.models.user_data import register_user_data_not_copied

    register_user_data_not_copied("ai_allowance", "set by the owner for each account, and counted per account")


_register()
