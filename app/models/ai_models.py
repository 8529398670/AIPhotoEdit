"""Which models each AI service offers here, kept current by itself.

Services rename and replace their models every few months, and nobody here
should need to know their names. So the lists in app/providers/ are only
where a new server starts. Every day (the ai-models job, or Refresh on
/admin/ai) each service with a key is asked what it has now, and:

  - the newest models it lists that look like general editors
    (Provider.auto_pick) are each tried once with a real edit of a small
    picture; one that sends a picture back is taken on and switched on.
    A name does not prove a model makes pictures (Gemini 4 Neon answers in
    text), which is why nothing is taken on untried;
  - a model the service says has gone away (its retire date passed), or that
    left its list, is switched off;
  - at most MAX_ON stay on, the newest ones.

The picker lists the models newest first, and the first is the default.

The owner can still add a model by name, test one, and switch any on or off;
those choices stick: one switched on by hand is never switched off for being
old, and one switched off by hand is never switched back on.

One record per service in BUCKET_AI_MODELS, keyed by its id:

    added          models taken on, by the owner or by the refresh
    off            ids switched off
    pinned         ids the owner switched on by hand
    owner_off      ids the owner switched off by hand
    found          the service's own list at the last refresh
    refreshed_at   when that was, and refresh_error if it failed
    tests          id -> {ok, note, at}: the last test of a model
"""
from __future__ import annotations

import io
import re
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta

from app.core.db import BUCKET_AI_MODELS, Record, Store
from app.models import ai_keys, from_iso, to_iso, utc_now
from app.providers import BY_ID, PROVIDERS
from app.providers.base import FAIL_BILLING, FAIL_BUSY, FAIL_KEY, Found, Image, Model, Provider, ProviderError

ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,199}$")
ID_MAX = 200
FOUND_MAX = 800
DAY_SECONDS = 24 * 3600
TEST_PROMPT = "Make the circle red. Keep everything else exactly the same."
# How many models a service keeps on, newest first.
MAX_ON = 4
# How many new models one refresh tries per service: each try is one edit.
TRIES = 3
# A model that failed its try is tried again after this long.
RETRY_AFTER = timedelta(days=30)
# Failures that say nothing about the model, so it is tried again next time.
STUCK = (FAIL_BILLING, FAIL_KEY, FAIL_BUSY)


class ModelError(Exception):
    """A rule saying no. The message is shown as it is."""


@dataclass
class Test:
    ok: bool
    note: str
    at: datetime


@dataclass
class State:
    provider: str
    added: list[Model] = field(default_factory=list)
    off: set[str] = field(default_factory=set)
    pinned: set[str] = field(default_factory=set)
    owner_off: set[str] = field(default_factory=set)
    found: list[Found] = field(default_factory=list)
    refreshed_at: datetime | None = None
    refresh_error: str = ""
    tests: dict[str, Test] = field(default_factory=dict)

    @classmethod
    def from_record(cls, provider: str, record: Record | None) -> "State":
        record = record or {}
        return cls(
            provider=provider,
            added=[Model(**{k: v for k, v in each.items() if k in Model.__dataclass_fields__}) for each in record.get("added") or []],
            off=set(record.get("off") or []),
            pinned=set(record.get("pinned") or []),
            owner_off=set(record.get("owner_off") or []),
            found=[Found(**{k: v for k, v in each.items() if k in Found.__dataclass_fields__}) for each in record.get("found") or []],
            refreshed_at=from_iso(record["refreshed_at"]) if record.get("refreshed_at") else None,
            refresh_error=str(record.get("refresh_error") or ""),
            tests={key: Test(bool(value["ok"]), str(value.get("note") or ""), from_iso(value["at"])) for key, value in (record.get("tests") or {}).items()},
        )

    def to_record(self) -> Record:
        return {
            "added": [vars(model) for model in self.added],
            "off": sorted(self.off),
            "pinned": sorted(self.pinned),
            "owner_off": sorted(self.owner_off),
            "found": [vars(each) for each in self.found],
            "refreshed_at": to_iso(self.refreshed_at) if self.refreshed_at else None,
            "refresh_error": self.refresh_error,
            "tests": {key: {"ok": test.ok, "note": test.note, "at": to_iso(test.at)} for key, test in self.tests.items()},
        }

    def rank(self, model_id: str, builtin_place: int) -> float:
        """How new a model is: the service's own rank when it lists it, else
        below every listed one, in the order the app lists its built-ins."""
        found = next((each for each in self.found if each.id == model_id), None)
        return found.rank if found is not None else -1.0 - builtin_place

    def every(self, provider: Provider) -> list[tuple[Model, bool]]:
        """Each model with whether it came with the app, newest first."""
        builtin_ids = {model.id for model in provider.models}
        added = [model for model in self.added if model.id not in builtin_ids]
        # A service that takes every model the same way (no per-model lookup
        # in describe) gives each its new_max_images. Models saved before that
        # existed say 1, which would stop them taking a person to add.
        if type(provider).describe is Provider.describe:
            added = [replace(model, max_images=max(model.max_images, provider.new_max_images)) for model in added]
        rows = [(model, True) for model in provider.models] + [(model, False) for model in added]
        places = {model.id: index for index, model in enumerate(provider.models)}
        return sorted(rows, key=lambda row: -self.rank(row[0].id, places.get(row[0].id, len(places))))

    def new(self, provider: Provider) -> list[Found]:
        """What the last refresh found that is not here yet."""
        known = {model.id for model, _ in self.every(provider)}
        return [each for each in self.found if each.id not in known and not each.hidden]

    def retired(self, model_id: str, today: str, complete: bool) -> bool:
        """The service says it has gone, or it has left the service's list
        (when that list is everything the service runs)."""
        if self.refreshed_at is None:
            return False
        found = next((each for each in self.found if each.id == model_id), None)
        if found is None:
            return complete
        return bool(found.retires and found.retires <= today)


def state_of(store: Store, provider_id: str) -> State:
    return State.from_record(provider_id, store.get(BUCKET_AI_MODELS, provider_id))


def _change(store: Store, provider_id: str, change) -> State:  # noqa: ANN001
    with store.transaction() as tx:
        state = State.from_record(provider_id, tx.get(BUCKET_AI_MODELS, provider_id))
        change(state)
        tx.put(BUCKET_AI_MODELS, provider_id, state.to_record())
    return state


def models_of(store: Store, provider: Provider) -> list[Model]:
    """The models offered in the picker, newest first: the first is the default."""
    state = state_of(store, provider.id)
    return [model for model, _ in state.every(provider) if model.id not in state.off]


def model_of(store: Store, provider: Provider, model_id: str) -> Model | None:
    """The model to run. One that was switched off since (an edit queued
    before, an agent that remembers an old name) runs on the newest instead:
    nobody here is meant to care which model it is."""
    offered = models_of(store, provider)
    model = next((model for model in offered if model.id == model_id), None)
    if model is None and offered and any(each.id == model_id for each, _ in state_of(store, provider.id).every(provider)):
        return offered[0]
    return model


def _provider(provider_id: str) -> Provider:
    provider = BY_ID.get(provider_id)
    if provider is None:
        raise ModelError("no such AI service here")
    return provider


def set_on(store: Store, provider_id: str, model_id: str, on: bool) -> State:
    """The owner's own switch, which the daily refresh leaves alone."""
    provider = _provider(provider_id)

    def change(state: State) -> None:
        ids = [model.id for model, _ in state.every(provider)]
        if model_id not in ids:
            raise ModelError(f"{provider.label} has no model called {model_id} here")
        if on:
            state.off.discard(model_id)
            state.owner_off.discard(model_id)
            state.pinned.add(model_id)
            return
        if all(other == model_id or other in state.off for other in ids):
            raise ModelError("keep at least one model on; switch another on first")
        state.off.add(model_id)
        state.owner_off.add(model_id)
        state.pinned.discard(model_id)

    return _change(store, provider_id, change)


def add(store: Store, provider_id: str, model: Model, by_owner: bool = True) -> State:
    provider = _provider(provider_id)

    def change(state: State) -> None:
        if all(each.id != model.id for each, _ in state.every(provider)):
            state.added.append(model)
        state.off.discard(model.id)
        if by_owner:
            state.owner_off.discard(model.id)
            state.pinned.add(model.id)

    return _change(store, provider_id, change)


def save_found(store: Store, provider_id: str, found: list[Found] | None, error: str = "") -> State:
    """A refresh's result: the list, or why there is none (the old list stays)."""
    def change(state: State) -> None:
        if found is not None:
            state.found = found[:FOUND_MAX]
            state.refreshed_at = utc_now()
        state.refresh_error = error[:300]

    return _change(store, provider_id, change)


def save_test(store: Store, provider_id: str, model_id: str, ok: bool, note: str) -> State:
    def change(state: State) -> None:
        state.tests[model_id] = Test(ok, note[:300], utc_now())

    return _change(store, provider_id, change)


def lookup(state: State, provider: Provider, model_id: str) -> Found:
    """What the refresh said about a model, or a bare one for a typed id."""
    model_id = model_id.strip()
    if not ID_PATTERN.match(model_id):
        raise ModelError("a model id is letters, digits and . _ : / -, up to 200 characters")
    return next((each for each in state.found if each.id == model_id), Found(model_id, model_id))


def key_for(store: Store, secret_key: str, provider: Provider, owner_id: int) -> str:
    """The key a refresh or test uses: the shared one, else the owner's own."""
    key = ai_keys.server_keys(store).get(provider.id) or ai_keys.own_keys(store, owner_id).get(provider.id)
    if key is None:
        raise ModelError(f"add a {provider.label} key first: the list comes from the service, through a key")
    return ai_keys.open_key(key, secret_key)


def test_image() -> Image:
    """A small picture any image model can edit: a dark circle on grey."""
    from PIL import Image as PilImage
    from PIL import ImageDraw

    picture = PilImage.new("RGB", (256, 256), (225, 225, 225))
    ImageDraw.Draw(picture).ellipse((72, 72, 184, 184), fill=(40, 40, 40))
    buffer = io.BytesIO()
    picture.save(buffer, "PNG")
    return Image(buffer.getvalue(), "image/png")


def try_model(provider: Provider, model: Model, key: str) -> tuple[bool, str, str]:
    """One real edit of test_image(): (sent a picture back, a line on how it
    went, the failure's kind or "")."""
    started = utc_now()
    try:
        image = provider.edit(key, model, TEST_PROMPT, [test_image()])
    except ProviderError as error:
        return False, str(error), error.kind
    seconds = (utc_now() - started).total_seconds()
    return True, f"sent back a picture ({image.type.split('/')[-1].upper()}, {seconds:.0f} s)", ""


def run_test(provider: Provider, model: Model, key: str) -> tuple[bool, str]:
    ok, note, _ = try_model(provider, model, key)
    return ok, note


def keep_current(store: Store, provider: Provider, key: str) -> list[str]:
    """After a refresh: try the newest models, take on the ones that work,
    switch off the gone ones, keep MAX_ON on. Answers what changed, a line
    each. Slow (a real edit per new model): call it off the event loop."""
    changes: list[str] = []
    state = state_of(store, provider.id)
    now = utc_now()
    known = {model.id: model for model, _ in state.every(provider)}
    for found in provider.auto_pick(state.found, TRIES):
        if found.id in state.owner_off or (found.id in known and found.id not in state.off):
            continue
        last = state.tests.get(found.id)
        if last is not None and not last.ok and now - last.at < RETRY_AFTER:
            continue
        try:
            model = known.get(found.id) or provider.describe(key, found)
            ok, note, kind = try_model(provider, model, key)
        except ProviderError as error:
            ok, note, kind = False, str(error), error.kind
        if kind in STUCK:
            # The account, not the model: try again tomorrow.
            changes.append(f"could not try {found.label}: {note}")
            break
        save_test(store, provider.id, found.id, ok, note)
        if ok:
            add(store, provider.id, model, by_owner=False)
            changes.append(f"took on {model.label}")

    today = now.strftime("%Y-%m-%d")

    def tidy(state: State) -> None:
        for model, _ in state.every(provider):
            if model.id not in state.off and model.id not in state.pinned and state.retired(model.id, today, provider.complete_list):
                state.off.add(model.id)
                changes.append(f"switched off {model.label} (gone from {provider.label})")
        on = [model for model, _ in state.every(provider) if model.id not in state.off]
        for model in reversed(on):  # oldest first
            if len(on) <= MAX_ON:
                break
            if model.id not in state.pinned:
                state.off.add(model.id)
                on.remove(model)
                changes.append(f"switched off {model.label} (older)")
        if not on:  # never none
            newest = state.every(provider)[0][0]
            state.off.discard(newest.id)

    _change(store, provider.id, tidy)
    return changes


def refresh(store: Store, secret_key: str, provider: Provider, owner_id: int) -> list[str]:
    """Asks the service for its list now and keeps the models current.
    Raises ModelError for no key, or a service that failed (saved as
    refresh_error)."""
    if not provider.can_discover:
        raise ModelError(f"{provider.label} has no list to refresh")
    key = key_for(store, secret_key, provider, owner_id)
    try:
        found = provider.discover(key)
    except ProviderError as error:
        save_found(store, provider.id, None, str(error))
        raise ModelError(str(error)) from None
    save_found(store, provider.id, found)
    return keep_current(store, provider, key)


def refresh_all(store: Store, secret_key: str) -> tuple[str, str]:
    """The daily job: every service with a key."""
    from app.models import users

    owner_id = users.get_owner_id(store)
    changes, failed = [], []
    for provider in PROVIDERS:
        if not provider.can_discover:
            continue
        try:
            changes += refresh(store, secret_key, provider, owner_id or 0)
        except ModelError as error:
            if "add a" not in str(error):
                failed.append(f"{provider.label}: {error}")
    return ("; ".join(changes) or "all services already on their newest models"), "; ".join(failed)
