"""Presets: saved prompts shown as buttons beside the prompt box. See
app/models/presets.py. Everyone sees the shared list and their own; anyone
keeps their own; only the owner or an instance admin, from a browser, changes
the shared list of their instance.
"""
from __future__ import annotations

from typing import Annotated, ClassVar

from msgspec import Meta
from starlette.requests import Request

from app.apidocs import INSTANCE_ADMIN, PATH, Reply, route
from app.apidocs import Request as RequestType
from app.core.logs import KIND_ADMIN
from app.core.security import actor_from
from app.models import RestoreError, ai_keys, to_iso
from app.models import presets as models
from app.routes.helpers import DateTime, Refused, get_store, restore_refusal
from app.routes.logs import audit


class Preset(Reply):
    api_name: ClassVar[str] = "Preset"
    id: str
    label: str
    prompt: str
    shared: Annotated[bool, Meta(description="On everyone's list, kept by the owner; false for one of your own.")]
    created_at: DateTime


class PresetsReply(Reply):
    api_name: ClassVar[str] = "Presets"
    presets: Annotated[list[Preset], Meta(description="The shared ones, then yours, each oldest first.")]
    can_share: Annotated[bool, Meta(description="Whether you keep the shared list (you are the owner or an instance admin).")]


def _row(preset: models.Preset) -> Preset:
    return Preset(id=preset.id, label=preset.label, prompt=preset.prompt, shared=preset.shared, created_at=to_iso(preset.created_at))


def _list(request: Request) -> PresetsReply:
    store = get_store(request)
    user_id = actor_from(request).user.id
    return PresetsReply(
        presets=[_row(preset) for preset in models.list_presets(store, user_id)],
        can_share=ai_keys.keeps_instance(store, user_id),
    )


def _refusal(error: models.PresetError) -> Refused:
    if isinstance(error, models.NoSuchPresetError):
        return Refused(404, str(error))
    if isinstance(error, models.TooManyPresetsError):
        return Refused(409, str(error))
    return Refused(400, str(error))


@route(
    "GET /api/presets", summary="Presets",
    tag="Presets",
    description="The saved prompts offered beside the prompt box: the shared list, then your own.",
    mcp="presets_list", read_only=True,
)
def list_presets(request: Request) -> PresetsReply:
    return _list(request)


class NewPreset(RequestType):
    label: Annotated[str, Meta(description=f"The button's words, 1-{models.LABEL_MAX} characters.", extra={"error": str(models.BadPresetError())})]
    prompt: Annotated[str, Meta(description=f"The prompt it fills in, 1-{models.PROMPT_MAX} characters.", extra={"error": str(models.BadPresetError())})]


class PresetPath(RequestType):
    preset_id: Annotated[str, PATH, Meta(description="A preset's id, from GET /api/presets (presets_list).")]


@route(
    "POST /api/presets", summary="Save a preset of your own",
    tag="Presets", status=201, errors=(409,),
    description=f"A prompt of yours to reuse with one tap. Up to {models.MAX_OWN}.",
    reply_description="Created",
    mcp="presets_create",
)
def create_preset(request: Request, body: NewPreset) -> PresetsReply:
    user_id = actor_from(request).user.id
    try:
        models.create_preset(get_store(request), user_id, body.label, body.prompt, user_id)
    except models.PresetError as error:
        raise _refusal(error) from None
    return _list(request)


def _own(request: Request, preset_id: str, deleted: bool) -> models.Preset:
    preset = models.get_preset(get_store(request), preset_id)
    if preset is None or preset.user_id != actor_from(request).user.id or (preset.deleted_at is not None) != deleted:
        raise Refused(404, str(models.NoSuchPresetError()))
    return preset


@route(
    "POST /api/presets/{preset_id}/delete", summary="Delete a preset of your own",
    tag="Presets",
    description="It can be put back for a few minutes with the restore route.",
    mcp="presets_delete", destructive=True,
)
def delete_preset(request: Request, body: PresetPath) -> PresetsReply:
    _own(request, body.preset_id, False)
    try:
        models.delete_preset(get_store(request), body.preset_id, actor_from(request).user.id)
    except models.PresetError as error:
        raise _refusal(error) from None
    return _list(request)


@route(
    "POST /api/presets/{preset_id}/restore", summary="Put back a deleted preset",
    tag="Presets",
    description="Undo for deleting one of your presets, within a few minutes of it.",
    mcp="presets_restore",
)
def restore_preset(request: Request, body: PresetPath) -> PresetsReply:
    _own(request, body.preset_id, True)
    try:
        models.restore_preset(get_store(request), body.preset_id, actor_from(request).user.id)
    except RestoreError as refusal:
        raise restore_refusal(refusal) from None
    return _list(request)


# -- the shared list (owner) ----------------------------------------------


def _shared(request: Request, preset_id: str, deleted: bool) -> models.Preset:
    preset = models.get_preset(get_store(request), preset_id)
    if preset is None or not preset.shared or (preset.deleted_at is not None) != deleted:
        raise Refused(404, str(models.NoSuchPresetError()))
    return preset


@route(
    "POST /api/owner/presets", summary="Add a shared preset",
    tag="Presets", role=INSTANCE_ADMIN, status=201, errors=(409,),
    description=f"A preset on everyone's list. Up to {models.MAX_SHARED}.",
    reply_description="Created",
)
def create_shared(request: Request, body: NewPreset) -> PresetsReply:
    try:
        models.create_preset(get_store(request), None, body.label, body.prompt, actor_from(request).user.id)
    except models.PresetError as error:
        raise _refusal(error) from None
    audit(request, KIND_ADMIN, "shared preset added", {"label": body.label})
    return _list(request)


@route(
    "POST /api/owner/presets/{preset_id}/delete", summary="Delete a shared preset",
    tag="Presets", role=INSTANCE_ADMIN,
    description="Takes it off everyone's list. It can be put back for a few minutes.",
)
def delete_shared(request: Request, body: PresetPath) -> PresetsReply:
    _shared(request, body.preset_id, False)
    models.delete_preset(get_store(request), body.preset_id, actor_from(request).user.id)
    audit(request, KIND_ADMIN, "shared preset deleted", {"preset_id": body.preset_id})
    return _list(request)


@route(
    "POST /api/owner/presets/{preset_id}/restore", summary="Put back a shared preset",
    tag="Presets", role=INSTANCE_ADMIN,
    description="Undo for deleting a shared preset, within a few minutes of it.",
)
def restore_shared(request: Request, body: PresetPath) -> PresetsReply:
    _shared(request, body.preset_id, True)
    try:
        models.restore_preset(get_store(request), body.preset_id, actor_from(request).user.id)
    except RestoreError as refusal:
        raise restore_refusal(refusal) from None
    return _list(request)
