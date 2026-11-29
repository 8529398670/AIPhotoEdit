"""The AI services a photo can be sent to, in the order the picker shows them.

Each module is one adapter (base.py says what an adapter is). Adding a model
is one line in its provider's list; adding a provider is a module here and a
line below. Keys, allowances and the run itself are app/providers/run.py and
app/models/ai_keys.py.
"""
from __future__ import annotations

from app.providers import fal, gemini, meta, openai, photocraft, replicate
from app.providers.base import Provider

PROVIDERS: list[Provider] = [gemini.PROVIDER, openai.PROVIDER, meta.PROVIDER, replicate.PROVIDER, fal.PROVIDER, photocraft.PROVIDER]
BY_ID: dict[str, Provider] = {provider.id: provider for provider in PROVIDERS}
# The ones that take a key, for validating a key's provider.
KEYED: tuple[str, ...] = tuple(provider.id for provider in PROVIDERS if provider.needs_key)


def get(provider_id: str) -> Provider | None:
    return BY_ID.get(provider_id)


def offered(provider: Provider) -> bool:
    """PhotoCraft is offered only where it is installed."""
    return provider.available() if isinstance(provider, photocraft.PhotoCraft) else True
