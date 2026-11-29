"""Which models each AI service offers here. The lists in app/providers/ are
only where a new server starts: services rename and replace their models
every few months, so the owner refreshes each list from the service itself,
adds what is new, tests it, and switches off what is old.

One record per service in BUCKET_AI_MODELS, keyed by its id:

    added          models the owner added from a refresh (or by name)
    off            ids switched off, built-in or added
    found          what the service's own list offered at the last refresh
    refreshed_at   when that was, and refresh_error if it failed
    tests          id -> {ok, note, at}: the owner's last Test of a model

Nothing a refresh finds is offered to anyone until the owner adds it: a name
does not prove a model makes pictures (Gemini 4 Neon answers in text).
"""
from __future__ import annotations

import io
import re
from dataclasses import dataclass, field
from datetime import datetime

from app.core.db import BUCKET_AI_MODELS, Record, Store
from app.models import ai_keys, from_iso, to_iso, utc_now
from app.providers import BY_ID, PROVIDERS
from app.providers.base import Found, Image, Model, Provider, ProviderError

ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,199}$")
ID_MAX = 200
FOUND_MAX = 800
WEEK_SECONDS = 7 * 24 * 3600
TEST_PROMPT = "Make the circle red. Keep everything else exactly the same."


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
            found=[Found(**{k: v for k, v in each.items() if k in Found.__dataclass_fields__}) for each in record.get("found") or []],
            refreshed_at=from_iso(record["refreshed_at"]) if record.get("refreshed_at") else None,
            refresh_error=str(record.get("refresh_error") or ""),
            tests={key: Test(bool(value["ok"]), str(value.get("note") or ""), from_iso(value["at"])) for key, value in (record.get("tests") or {}).items()},
        )

    def to_record(self) -> Record:
        return {
            "added": [vars(model) for model in self.added],
            "off": sorted(self.off),
            "found": [vars(each) for each in self.found],
            "refreshed_at": to_iso(self.refreshed_at) if self.refreshed_at else None,
            "refresh_error": self.refresh_error,
            "tests": {key: {"ok": test.ok, "note": test.note, "at": to_iso(test.at)} for key, test in self.tests.items()},
        }

    def every(self, provider: Provider) -> list[tuple[Model, bool]]:
        """Each model with whether it came with the app: built-ins first,
        then the added ones, newest first."""
        builtin_ids = {model.id for model in provider.models}
        return [(model, True) for model in provider.models] + [(model, False) for model in reversed(self.added) if model.id not in builtin_ids]

    def new(self, provider: Provider) -> list[Found]:
        """What the last refresh found that is not here yet."""
        known = {model.id for model, _ in self.every(provider)}
        return [each for each in self.found if each.id not in known and not each.hidden]


def state_of(store: Store, provider_id: str) -> State:
    return State.from_record(provider_id, store.get(BUCKET_AI_MODELS, provider_id))


def _change(store: Store, provider_id: str, change) -> State:  # noqa: ANN001
    with store.transaction() as tx:
        state = State.from_record(provider_id, tx.get(BUCKET_AI_MODELS, provider_id))
        change(state)
        tx.put(BUCKET_AI_MODELS, provider_id, state.to_record())
    return state


def models_of(store: Store, provider: Provider) -> list[Model]:
    """The models offered in the picker, in order."""
    state = state_of(store, provider.id)
    return [model for model, _ in state.every(provider) if model.id not in state.off]


def model_of(store: Store, provider: Provider, model_id: str) -> Model | None:
    return next((model for model in models_of(store, provider) if model.id == model_id), None)


def _provider(provider_id: str) -> Provider:
    provider = BY_ID.get(provider_id)
    if provider is None:
        raise ModelError("no such AI service here")
    return provider


def set_on(store: Store, provider_id: str, model_id: str, on: bool) -> State:
    provider = _provider(provider_id)

    def change(state: State) -> None:
        ids = [model.id for model, _ in state.every(provider)]
        if model_id not in ids:
            raise ModelError(f"{provider.label} has no model called {model_id} here")
        if on:
            state.off.discard(model_id)
            return
        if all(other == model_id or other in state.off for other in ids):
            raise ModelError("keep at least one model on; switch another on first")
        state.off.add(model_id)

    return _change(store, provider_id, change)


def add(store: Store, provider_id: str, model: Model) -> State:
    provider = _provider(provider_id)

    def change(state: State) -> None:
        if all(each.id != model.id for each, _ in state.every(provider)):
            state.added.append(model)
        state.off.discard(model.id)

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


def run_test(provider: Provider, model: Model, key: str) -> tuple[bool, str]:
    """One real edit of test_image(): does this model send a picture back?"""
    started = utc_now()
    try:
        image = provider.edit(key, model, TEST_PROMPT, [test_image()])
    except ProviderError as error:
        return False, str(error)
    seconds = (utc_now() - started).total_seconds()
    return True, f"sent back a picture ({image.type.split('/')[-1].upper()}, {seconds:.0f} s)"


def refresh(store: Store, secret_key: str, provider: Provider, owner_id: int) -> State:
    """Asks the service for its list now. Raises ModelError for no key; a
    service that fails is saved as refresh_error and raised as ModelError."""
    if not provider.can_discover:
        raise ModelError(f"{provider.label} has no list to refresh")
    key = key_for(store, secret_key, provider, owner_id)
    try:
        found = provider.discover(key)
    except ProviderError as error:
        save_found(store, provider.id, None, str(error))
        raise ModelError(str(error)) from None
    return save_found(store, provider.id, found)


def refresh_all(store: Store, secret_key: str) -> tuple[str, str]:
    """The weekly job: refresh every service with a key. Adds nothing; the
    owner sees what is new on the Shared AI keys screen."""
    from app.models import users

    owner_id = users.get_owner_id(store)
    done, new, failed = [], 0, []
    for provider in PROVIDERS:
        if not provider.can_discover:
            continue
        try:
            state = refresh(store, secret_key, provider, owner_id or 0)
        except ModelError as error:
            if "add a" not in str(error):
                failed.append(f"{provider.label}: {error}")
            continue
        done.append(provider.label)
        new += len(state.new(provider))
    summary = f"refreshed {', '.join(done) or 'nothing'}; {new} new models to look at"
    return summary, "; ".join(failed)
