"""The AI services: which there are, whose key an edit would use, and how many
edits on the shared keys a person has left this month. See
app/models/ai_keys.py for the rules and app/providers/ for the services.

Keys are added, removed and put back from a browser session only, like
webhook endpoints and API keys themselves: a leaked API key must not be able
to swap in a key of its own (and see every photo sent through it) or spend
someone's. Nothing ever hands a key back, only its last four characters.
Listing what is available is open to keys and has an MCP tool, for step 3's
edits.
"""
from __future__ import annotations

from typing import Annotated, ClassVar, Literal

from msgspec import Meta
from starlette.requests import Request

from app.apidocs import OWNER, PATH, SESSION_ONLY, Reply, route
from app.apidocs import Request as RequestType
from app.core.logs import KIND_ADMIN
from app.core.security import actor_from
from app.models import RestoreError, to_iso
from app.models import ai_keys as models
from app.models import ai_models
from app.models import users
from app.providers import BY_ID, KEYED, PROVIDERS, offered
from app.providers import run as ai_run
from app.providers.base import FAIL_KEY, ProviderError
from app.routes.helpers import DateTime, Refused, get_config, get_store, restore_refusal, run
from app.routes.logs import audit

KeyedProvider = Literal["gemini", "openai", "meta", "replicate", "fal"]
assert set(KeyedProvider.__args__) == set(KEYED), "KeyedProvider must list app.providers.KEYED"  # type: ignore[attr-defined]


class AiModel(Reply):
    api_name: ClassVar[str] = "AiModel"
    id: str
    label: str
    max_images: Annotated[int, Meta(description="How many photos one edit takes: the photo, then any to add.")]
    prompt: Annotated[bool, Meta(description="Whether it uses the prompt. PhotoCraft's fixes do not.")]
    description: str


class AiKey(Reply):
    api_name: ClassVar[str] = "AiKey"
    hint: Annotated[str, Meta(description="The key's last four characters.")]
    checked: Annotated[bool, Meta(description="Whether the service has accepted it yet.")]
    note: Annotated[str, Meta(description="Why it is not checked yet, in the service's words; empty when there is nothing to say.")]
    created_at: DateTime


class AiService(Reply):
    api_name: ClassVar[str] = "AiService"
    id: str
    label: str
    sends_to: Annotated[str, Meta(description="Who receives the photo, to show beside the picker.")]
    needs_key: bool
    key_url: Annotated[str, Meta(description="Where to get a key; empty when none is needed.")]
    models: list[AiModel]
    own_key: Annotated[AiKey | None, Meta(description="Your own key for it, if you added one.")]
    shared_key: Annotated[bool, Meta(description="Whether the owner has added a key everyone may use.")]
    uses: Annotated[
        Literal["own", "server", "none", ""],
        Meta(description="Whose key your edits would use: yours, the shared one (counted), none needed, or \"\" for not set up."),
    ]


class Allowance(Reply):
    api_name: ClassVar[str] = "AiAllowance"
    month: Annotated[str, Meta(description="The calendar month counted, YYYY-MM (UTC).")]
    limit: Annotated[int | None, Meta(description="AI edits a month on the shared keys; null for no limit.")]
    used: int
    left: Annotated[int | None, Meta(description="null for no limit.")]


class Cutout(Reply):
    """A background-removal model, for cutting a person out of their photo."""

    api_name: ClassVar[str] = "AiCutout"
    provider: str
    model: str
    label: str
    service_label: str


class AiStatus(Reply):
    api_name: ClassVar[str] = "AiStatus"
    services: list[AiService]
    allowance: Allowance
    cutouts: Annotated[list[Cutout], Meta(description="Background removal you can run now, best first: photos_edit with mode cutout.")] = []


def _key_row(key: models.Key) -> AiKey:
    return AiKey(hint=key.hint, checked=key.checked, note=key.note, created_at=to_iso(key.created_at))


def allowance_of(store, user_id: int) -> Allowance:  # noqa: ANN001
    limit = models.monthly_limit(store, user_id)
    used = models.used(store, user_id)
    return Allowance(month=models.month_of(), limit=limit, used=used, left=None if limit is None else max(0, limit - used))


def status_of(request: Request) -> AiStatus:
    store = get_store(request)
    user_id = actor_from(request).user.id
    own = models.own_keys(store, user_id)
    shared = models.server_keys(store)
    services = []
    for provider in PROVIDERS:
        if not offered(provider):
            continue
        mine = own.get(provider.id)
        if not provider.needs_key:
            uses = "none"
        elif mine is not None:
            uses = "own"
        elif provider.id in shared:
            uses = "server"
        else:
            uses = ""
        services.append(AiService(
            id=provider.id,
            label=provider.label,
            sends_to=provider.sends_to,
            needs_key=provider.needs_key,
            key_url=provider.key_url,
            models=[AiModel(id=model.id, label=model.label, max_images=model.max_images, prompt=model.prompt, description=model.description) for model in ai_models.models_of(store, provider)],
            own_key=None if mine is None else _key_row(mine),
            shared_key=provider.id in shared,
            uses=uses,  # type: ignore[arg-type]
        ))
    cutouts = [
        Cutout(provider=provider.id, model=model.id, label=model.label, service_label=provider.label)
        for provider, model in ai_run.cutout_choices(store, user_id)
    ]
    return AiStatus(services=services, allowance=allowance_of(store, user_id), cutouts=cutouts)


@route(
    "GET /api/ai", summary="AI services and your allowance",
    tag="AI services",
    description="Every AI service an edit can use here, with its models; whose key your edits on each would "
    "use; and how many edits on the shared keys you have left this month.",
    mcp="ai_services", read_only=True,
)
def get_status(request: Request) -> AiStatus:
    return status_of(request)


class ProviderPath(RequestType):
    provider: Annotated[KeyedProvider, PATH, Meta(description="The service: gemini, openai, meta, replicate or fal.")]


class SetKey(ProviderPath):
    key: Annotated[str, Meta(min_length=8, max_length=models.KEY_MAX, description="The key, as the service gave it.", extra={"error": str(models.BadKeyError())})]


async def _checked(provider_id: str, key: str) -> tuple[bool, str]:
    """Asks the service whether it takes the key: (checked, note). Only a key
    it says is wrong is refused, a 400 with its words. A real key on an
    account that can't pay yet (fal locks one with no balance), or a service
    that could not be reached, is saved unchecked with the reason as its note,
    so topping up later is all it takes."""
    if not models.valid_key(key):
        raise Refused(400, str(models.BadKeyError()))
    provider = BY_ID[provider_id]
    try:
        await run(provider.check, key)
    except ProviderError as error:
        if error.kind == FAIL_KEY:
            raise Refused(400, str(error)) from None
        return False, str(error)
    return True, ""


@route(
    "POST /api/ai/keys/{provider}", summary="Add your own key for a service",
    tag="AI services", access=SESSION_ONLY,
    description="Checks the key with the service, then keeps it (encrypted). Your edits on that service use "
    "it from then on, in place of the shared key, and do not count against your allowance. Replaces any key "
    "you had for it.",
)
async def set_own_key(request: Request, body: SetKey) -> AiStatus:
    checked, note = await _checked(body.provider, body.key)
    user_id = actor_from(request).user.id
    models.put_key(get_store(request), get_config(request).secret_key, models.user_slot(user_id, body.provider), body.provider, user_id, body.key, user_id, checked, note)
    audit(request, KIND_ADMIN, "own AI key added", {"provider": body.provider})
    return status_of(request)


@route(
    "POST /api/ai/keys/{provider}/delete", summary="Remove your own key for a service",
    tag="AI services", access=SESSION_ONLY,
    description="Your edits on that service go back to the shared key, if there is one. Can be undone for a "
    "few minutes with the restore route.",
)
def delete_own_key(request: Request, body: ProviderPath) -> AiStatus:
    user_id = actor_from(request).user.id
    try:
        models.delete_key(get_store(request), models.user_slot(user_id, body.provider), user_id)
    except models.NoKeyError as error:
        raise Refused(404, str(error)) from None
    audit(request, KIND_ADMIN, "own AI key removed", {"provider": body.provider})
    return status_of(request)


@route(
    "POST /api/ai/keys/{provider}/restore", summary="Put back your removed key",
    tag="AI services", access=SESSION_ONLY,
    description="Undo for removing your key, within a few minutes of it.",
)
def restore_own_key(request: Request, body: ProviderPath) -> AiStatus:
    actor = actor_from(request)
    try:
        models.restore_key(get_store(request), models.user_slot(actor.user.id, body.provider), actor.user.id, False)
    except models.NoKeyError as error:
        raise Refused(404, str(error)) from None
    except RestoreError as refusal:
        raise restore_refusal(refusal) from None
    return status_of(request)


# -- the owner's side -------------------------------------------------------


class SharedKey(Reply):
    api_name: ClassVar[str] = "AiSharedKey"
    provider: str
    label: str
    key_url: str
    key: AiKey | None


class PersonAllowance(Reply):
    api_name: ClassVar[str] = "AiPersonAllowance"
    user_id: int
    display_name: str
    role: str
    disabled: bool
    monthly: Annotated[int | None, Meta(description="The owner's choice for this person; null means the default.")]
    limit: Annotated[int | None, Meta(description="What applies this month; null for no limit (the owner).")]
    used: Annotated[int, Meta(description="Edits on the shared keys this month.")]
    own_keys: Annotated[list[str], Meta(description="Services this person has their own key for.")]


class OwnerAi(Reply):
    api_name: ClassVar[str] = "AiOwner"
    month: str
    default_monthly: Annotated[int, Meta(description="What anyone without their own number gets a month.")]
    keys: list[SharedKey]
    people: list[PersonAllowance]


def owner_view(request: Request) -> OwnerAi:
    store = get_store(request)
    shared = models.server_keys(store)
    keys = [
        SharedKey(provider=provider.id, label=provider.label, key_url=provider.key_url, key=None if provider.id not in shared else _key_row(shared[provider.id]))
        for provider in PROVIDERS if provider.needs_key
    ]
    people = []
    for user in users.list_users(store):
        if user.kind == users.KIND_SERVICE:
            continue
        people.append(PersonAllowance(
            user_id=user.id,
            display_name=user.display_name,
            role=user.role,
            disabled=user.disabled,
            monthly=models.own_monthly(store, user.id),
            limit=models.monthly_limit(store, user.id),
            used=models.used(store, user.id),
            own_keys=sorted(models.own_keys(store, user.id)),
        ))
    return OwnerAi(month=models.month_of(), default_monthly=models.default_monthly(store), keys=keys, people=people)


@route(
    "GET /api/owner/ai", summary="Shared AI keys and allowances",
    tag="AI services", role=OWNER,
    description="The keys everyone may use, and each person's monthly allowance on them and use this month.",
)
def get_owner_view(request: Request) -> OwnerAi:
    return owner_view(request)


@route(
    "POST /api/owner/ai/keys/{provider}", summary="Add the shared key for a service",
    tag="AI services", role=OWNER,
    description="Checks the key with the service, then keeps it (encrypted) for everyone with an allowance. "
    "Replaces the one there was.",
)
async def set_shared_key(request: Request, body: SetKey) -> OwnerAi:
    checked, note = await _checked(body.provider, body.key)
    owner_id = actor_from(request).user.id
    models.put_key(get_store(request), get_config(request).secret_key, models.server_slot(body.provider), body.provider, None, body.key, owner_id, checked, note)
    audit(request, KIND_ADMIN, "shared AI key added", {"provider": body.provider})
    return owner_view(request)


@route(
    "POST /api/owner/ai/keys/{provider}/delete", summary="Remove the shared key for a service",
    tag="AI services", role=OWNER,
    description="Nobody's edits use it from then on; their own keys still work. Can be undone for a few minutes.",
)
def delete_shared_key(request: Request, body: ProviderPath) -> OwnerAi:
    try:
        models.delete_key(get_store(request), models.server_slot(body.provider), actor_from(request).user.id)
    except models.NoKeyError as error:
        raise Refused(404, str(error)) from None
    audit(request, KIND_ADMIN, "shared AI key removed", {"provider": body.provider})
    return owner_view(request)


@route(
    "POST /api/owner/ai/keys/{provider}/restore", summary="Put back the removed shared key",
    tag="AI services", role=OWNER,
    description="Undo for removing the shared key, within a few minutes of it.",
)
def restore_shared_key(request: Request, body: ProviderPath) -> OwnerAi:
    try:
        models.restore_key(get_store(request), models.server_slot(body.provider), actor_from(request).user.id, True)
    except models.NoKeyError as error:
        raise Refused(404, str(error)) from None
    except RestoreError as refusal:
        raise restore_refusal(refusal) from None
    return owner_view(request)


Monthly = Annotated[int, Meta(ge=0, le=models.MONTHLY_MAX, extra={"error": f"an allowance is 0 to {models.MONTHLY_MAX} edits a month"})]


class SetDefault(RequestType):
    monthly: Annotated[Monthly, Meta(description="AI edits a month for anyone without their own number. 0 is none.")]


@route(
    "POST /api/owner/ai/default", summary="Set the default monthly allowance",
    tag="AI services", role=OWNER,
    description="What everyone without their own number gets on the shared keys each month.",
)
def set_default(request: Request, body: SetDefault) -> OwnerAi:
    models.set_default_monthly(get_store(request), body.monthly)
    audit(request, KIND_ADMIN, "default AI allowance set", {"monthly": body.monthly})
    return owner_view(request)


class SetAllowance(RequestType):
    user_id: Annotated[int, PATH, Meta(description="The account, from GET /api/owner/ai.")]
    monthly: Annotated[Monthly | None, Meta(description="AI edits a month on the shared keys; null for the default. 0 is none.")]


@route(
    "POST /api/owner/ai/people/{user_id}", summary="Set one person's monthly allowance",
    tag="AI services", role=OWNER,
    description="A number of its own for this account, or null to follow the default. The owner is never limited.",
)
def set_allowance(request: Request, body: SetAllowance) -> OwnerAi:
    store = get_store(request)
    if users.get_user(store, body.user_id) is None:
        raise Refused(404, "no such user")
    models.set_monthly(store, body.user_id, body.monthly)
    audit(request, KIND_ADMIN, "AI allowance set", {"user_id": body.user_id, "monthly": body.monthly})
    return owner_view(request)


# -- the models each service offers ------------------------------------------


class AiTest(Reply):
    api_name: ClassVar[str] = "AiModelTest"
    ok: Annotated[bool, Meta(description="Whether the model sent a picture back.")]
    note: Annotated[str, Meta(description="What happened, in a line: how long it took, or the service's refusal.")]
    at: DateTime


class OwnedModel(Reply):
    api_name: ClassVar[str] = "AiOwnedModel"
    id: str
    label: str
    description: str
    max_images: int
    on: Annotated[bool, Meta(description="Offered in everyone's picker.")]
    builtin: Annotated[bool, Meta(description="Came with the app, rather than added from a refresh.")]
    listed: Annotated[
        bool | None,
        Meta(description="Whether the service's list still has it at the last refresh; null before any refresh."),
    ]
    retires: Annotated[str, Meta(description="When the service says it goes away, YYYY-MM-DD, or \"\".")]
    test: Annotated[AiTest | None, Meta(description="The owner's last Test of it.")]


class FoundModel(Reply):
    api_name: ClassVar[str] = "AiFoundModel"
    id: str
    label: str
    description: str
    retires: str


class ServiceModels(Reply):
    api_name: ClassVar[str] = "AiServiceModels"
    provider: str
    label: str
    can_refresh: Annotated[bool, Meta(description="Whether the service has a list to refresh from (PhotoCraft does not).")]
    has_key: Annotated[bool, Meta(description="Whether there is a key to ask with: the shared one or the owner's own.")]
    refreshed_at: DateTime | None
    refresh_error: Annotated[str, Meta(description="Why the last refresh failed; empty when it worked.")]
    models: list[OwnedModel]
    new: Annotated[list[FoundModel], Meta(description="What the last refresh found that is not here yet, best guess first.")]


class OwnerModels(Reply):
    api_name: ClassVar[str] = "AiOwnerModels"
    services: list[ServiceModels]
    changes: Annotated[list[str], Meta(description="What a refresh just changed, a line each: models taken on or switched off.")] = []


def _service_models(request: Request, provider) -> ServiceModels:  # noqa: ANN001
    store = get_store(request)
    owner_id = actor_from(request).user.id
    state = ai_models.state_of(store, provider.id)
    found = {each.id: each for each in state.found}
    has_key = provider.id in models.server_keys(store) or provider.id in models.own_keys(store, owner_id)
    rows = []
    for model, builtin in state.every(provider):
        test = state.tests.get(model.id)
        rows.append(OwnedModel(
            id=model.id, label=model.label, description=model.description, max_images=model.max_images,
            on=model.id not in state.off, builtin=builtin,
            listed=None if state.refreshed_at is None or not provider.complete_list else model.id in found,
            retires=found[model.id].retires if model.id in found else "",
            test=None if test is None else AiTest(ok=test.ok, note=test.note, at=to_iso(test.at)),
        ))
    return ServiceModels(
        provider=provider.id, label=provider.label, can_refresh=provider.can_discover,
        has_key=has_key or not provider.needs_key,
        refreshed_at=to_iso(state.refreshed_at) if state.refreshed_at else None, refresh_error=state.refresh_error,
        models=rows,
        new=[FoundModel(id=each.id, label=each.label, description=each.description, retires=each.retires) for each in state.new(provider)],
    )


def models_view(request: Request, changes: list[str] | None = None) -> OwnerModels:
    return OwnerModels(services=[_service_models(request, provider) for provider in PROVIDERS if offered(provider)], changes=changes or [])


@route(
    "GET /api/owner/ai/models", summary="Models each AI service offers here",
    tag="AI services", role=OWNER,
    description="For each service: its models newest first (the first one on is everyone's default), and what "
    "the service's own list had at the last refresh that is not here.",
)
def get_models(request: Request) -> OwnerModels:
    return models_view(request)


class ModelProvider(RequestType):
    provider: Annotated[KeyedProvider, PATH, Meta(description="The service: gemini, openai, meta, replicate or fal.")]


ModelId = Annotated[str, Meta(min_length=1, max_length=ai_models.ID_MAX, description="The model's id, as the service names it.")]


class ModelPick(ModelProvider):
    model: ModelId


class ModelSwitch(ModelPick):
    on: Annotated[bool, Meta(description="true offers it in everyone's picker; false takes it out.")]


async def _refuse_model_errors(call, *args):  # noqa: ANN001, ANN002, ANN202
    try:
        return await run(call, *args)
    except ai_models.ModelError as error:
        raise Refused(400, str(error)) from None
    except ProviderError as error:
        raise Refused(400, str(error)) from None


@route(
    "POST /api/owner/ai/models/{provider}/refresh", summary="Refresh a service's model list",
    tag="AI services", role=OWNER,
    description="Asks the service, through the shared key (or the owner's own), which image models it offers "
    "now, then keeps the picker on the newest: the newest editors it lists are each tried with one real edit of "
    "a small picture and taken on if they send one back, and models it has retired are switched off. A daily job "
    "does the same. Can take a minute when there are new models to try.",
)
async def refresh_models(request: Request, body: ModelProvider) -> OwnerModels:
    provider = BY_ID[body.provider]
    changes = await _refuse_model_errors(ai_models.refresh, get_store(request), get_config(request).secret_key, provider, actor_from(request).user.id)
    return models_view(request, changes)


@route(
    "POST /api/owner/ai/models/{provider}/add", summary="Offer a model",
    tag="AI services", role=OWNER,
    description="Adds a model to everyone's picker: one the last refresh found, or any id typed by hand. For "
    "Replicate and fal this reads the model's inputs from the service first. Test it before relying on it.",
)
async def add_model(request: Request, body: ModelPick) -> OwnerModels:
    store = get_store(request)
    provider = BY_ID[body.provider]
    try:
        found = ai_models.lookup(ai_models.state_of(store, provider.id), provider, body.model)
    except ai_models.ModelError as error:
        raise Refused(400, str(error)) from None
    key = await _refuse_model_errors(ai_models.key_for, store, get_config(request).secret_key, provider, actor_from(request).user.id)
    model = await _refuse_model_errors(provider.describe, key, found)
    ai_models.add(store, provider.id, model)
    audit(request, KIND_ADMIN, "AI model added", {"provider": provider.id, "model": model.id})
    return models_view(request)


@route(
    "POST /api/owner/ai/models/{provider}/switch", summary="Switch a model on or off",
    tag="AI services", role=OWNER,
    description="The owner's own choice, which the daily refresh leaves alone: off takes it out of everyone's "
    "picker (an edit already queued on it runs on the newest instead), on keeps it in even once it is old. At "
    "least one model stays on.",
)
def switch_model(request: Request, body: ModelSwitch) -> OwnerModels:
    try:
        ai_models.set_on(get_store(request), body.provider, body.model, body.on)
    except ai_models.ModelError as error:
        raise Refused(400, str(error)) from None
    audit(request, KIND_ADMIN, "AI model switched", {"provider": body.provider, "model": body.model, "on": body.on})
    return models_view(request)


@route(
    "POST /api/owner/ai/models/{provider}/test", summary="Test a model",
    tag="AI services", role=OWNER,
    description="One real edit of a small test picture, on the shared key (or the owner's own), to see whether "
    "the model sends a picture back. It costs what one edit costs and is not counted against any allowance.",
)
async def test_model(request: Request, body: ModelPick) -> OwnerModels:
    store = get_store(request)
    provider = BY_ID[body.provider]
    state = ai_models.state_of(store, provider.id)
    model = next((each for each, _ in state.every(provider) if each.id == body.model), None)
    if model is None:
        raise Refused(404, f"{provider.label} has no model called {body.model} here")
    key = await _refuse_model_errors(ai_models.key_for, store, get_config(request).secret_key, provider, actor_from(request).user.id)
    ok, note = await run(ai_models.run_test, provider, model, key)
    ai_models.save_test(store, provider.id, model.id, ok, note)
    audit(request, KIND_ADMIN, "AI model tested", {"provider": provider.id, "model": model.id, "ok": ok})
    return models_view(request)
