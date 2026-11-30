"""One AI edit, start to finish, minus the photo: pick the key, take the
allowance, call the provider once per result, hand back what failed.

This is blocking work (network, or the PhotoCraft process), so a route runs
it off the event loop (helpers.run), and step 3's edit jobs call it from a
worker. It knows nothing about photos or versions: images in, images out.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable

from app.core.db import Store
from app.models import ai_keys, ai_models, compose
from app.providers import BY_ID, PROVIDERS, offered
from app.providers.base import FAIL_BILLING, FAIL_KEY, Image, Model, Provider, ProviderError

PROMPT_MAX = 2000
RESULTS_MAX = 4


class EditError(Exception):
    """Why an edit could not start. The message is shown as it is."""


@dataclass
class Outcome:
    images: list[Image]
    # Where the key came from: own, server, or none (PhotoCraft).
    source: str
    # What went wrong with the results that did not come, one line each.
    failures: list[str] = field(default_factory=list)
    # Edits taken from the allowance, after giving back the failed ones.
    counted: int = 0


def check_request(store: Store, provider_id: str, model_id: str, prompt: str, image_count: int, count: int, cutout: bool = False) -> tuple:
    """The provider and model, or EditError for a request that cannot run.
    For a cutout, the provider's cutout model of that id wins over its edit
    model of the same id (OpenAI and Gemini use one model for both)."""
    provider = BY_ID.get(provider_id)
    if provider is None or not offered(provider):
        raise EditError("no such AI service here")
    if cutout:
        model = provider.cutout_model(model_id) or ai_models.model_of(store, provider, model_id)
    else:
        model = ai_models.model_of(store, provider, model_id) or provider.cutout_model(model_id)
    if model is None:
        raise EditError(f"{provider.label} has no model called {model_id}")
    prompt = model.fixed_prompt or prompt.strip()
    if model.prompt and not 1 <= len(prompt) <= PROMPT_MAX:
        raise EditError(f"say what you want, in at most {PROMPT_MAX} characters")
    if not 1 <= image_count <= model.max_images:
        raise EditError(f"{model.label} takes {'one photo' if model.max_images == 1 else f'1 to {model.max_images} photos'}")
    if not 1 <= count <= RESULTS_MAX:
        raise EditError(f"ask for 1 to {RESULTS_MAX} results")
    return provider, model, prompt


# Best first: the one-job cutout tools are cleanest, then Gemini (green
# keyed out here; keeps the face), then PhotoCraft's rough one. OpenAI is
# not one: asked for a transparent cutout it drew a different person
# (gpt-image-1.5, tried 2026-11-29). The page puts the service chosen in the
# edit panel first.
CUTOUT_ORDER = ("fal", "replicate", "gemini", "photocraft")


def cutout_choices(store: Store, user_id: int) -> list[tuple[Provider, Model]]:
    """The background-removal models this person can run now, best first:
    only services that are offered and that have a key (theirs or the
    server's) or need none."""
    ranked = sorted(PROVIDERS, key=lambda each: CUTOUT_ORDER.index(each.id) if each.id in CUTOUT_ORDER else len(CUTOUT_ORDER))
    found: list[tuple[Provider, Model]] = []
    for provider in ranked:
        if not provider.cutout_models or not offered(provider):
            continue
        try:
            ai_keys.choose(store, user_id, provider.id, provider.needs_key, provider.label)
        except ai_keys.AiKeyError:
            continue
        found.extend((provider, model) for model in provider.cutout_models)
    return found


def edit(
    store: Store, secret_key: str, user_id: int, provider_id: str, model_id: str, prompt: str, images: list[Image], count: int = 1,
    on_start: Callable[[str, str], None] | None = None,
    on_result: Callable[[Image], None] | None = None,
    stop: Callable[[], bool] | None = None,
    cutout: bool = False,
) -> Outcome:
    """Raises EditError or an ai_keys.AiKeyError before anything is spent, and
    ProviderError when not one result came back.

    For an edit job: on_start(source, month) once the allowance is taken
    (month is "" when nothing was), on_result(image) as each result arrives,
    and stop() asked before each result after the first, to end early. An
    exception from on_result ends the edit; that result still counts."""
    provider, model, prompt = check_request(store, provider_id, model_id, prompt, len(images), count, cutout)
    choice = ai_keys.choose(store, user_id, provider.id, provider.needs_key, provider.label)
    month = ai_keys.reserve(store, user_id, count) if choice.source == ai_keys.SOURCE_SERVER else ""
    made: list[Image] = []
    failures: list[ProviderError] = []
    try:
        if on_start is not None:
            on_start(choice.source, month)
        key = ai_keys.open_key(choice.key, secret_key) if choice.key is not None else ""
        for index in range(count):
            if index and stop is not None and stop():
                break
            try:
                image = provider.edit(key, model, prompt, images)
                if model.background == "green":
                    image = compose.key_out(image)
            except ProviderError as error:
                failures.append(error)
                if error.kind in (FAIL_KEY, FAIL_BILLING):
                    break  # the rest would fail the same way
                continue
            made.append(image)
            if on_result is not None:
                on_result(image)
    finally:
        if month:
            ai_keys.give_back(store, user_id, month, count - len(made))
    if made and choice.key is not None and not choice.key.checked:
        ai_keys.mark_checked(store, choice.slot)
    if not made:
        if not failures:
            raise EditError("stopped before any result")
        raise failures[0]
    return Outcome(made, choice.source, [str(error) for error in failures], len(made) if month else 0)
