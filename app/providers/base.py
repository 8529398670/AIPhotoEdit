"""What every provider adapter is: a few facts for the picker, a way to check a
key, and one call that turns a prompt and some images into new images.

An adapter knows nothing about users, keys on file or allowances; that is
app/providers/run.py. It is handed a key (or none, for PhotoCraft) and either
returns images or raises ProviderError with a message a person can read.
"""
from __future__ import annotations

import base64
from dataclasses import dataclass, field

from app.models.photos import sniff

# Why a call failed, which decides what the person is told and whether the
# edit counts against their allowance (it never does when it failed).
FAIL_KEY = "key"  # the key was refused: wrong or revoked
# The key is real but the account cannot pay right now (no balance, locked
# for billing). Such a key is still saved, so topping up later just works.
FAIL_BILLING = "billing"
FAIL_REFUSED = "refused"  # the provider would not make this picture (its rules)
FAIL_BUSY = "busy"  # rate limited or overloaded: try again later
FAIL_FAILED = "failed"  # anything else


class ProviderError(Exception):
    def __init__(self, message: str, kind: str = FAIL_FAILED) -> None:
        super().__init__(message)
        self.kind = kind


@dataclass
class Image:
    data: bytes
    type: str

    def data_uri(self) -> str:
        return f"data:{self.type};base64," + base64.b64encode(self.data).decode("ascii")


@dataclass
class Model:
    id: str
    label: str
    # How many images one edit may take (the photo, plus a person or a
    # background to use). 1 means the photo alone.
    max_images: int = 1
    # Whether the prompt is used. PhotoCraft's recipes take none.
    prompt: bool = True
    description: str = ""


@dataclass
class Provider:
    id: str
    label: str
    # Where the photo goes, shown beside the picker: the company's name.
    sends_to: str
    needs_key: bool = True
    # Where a person gets a key, for the "Add your key" form.
    key_url: str = ""
    models: list[Model] = field(default_factory=list)

    def model(self, model_id: str) -> Model | None:
        return next((model for model in self.models if model.id == model_id), None)

    def check(self, key: str) -> None:
        """Raises ProviderError(kind=FAIL_KEY) when the provider refuses the key."""
        raise NotImplementedError

    def edit(self, key: str, model: Model, prompt: str, images: list[Image]) -> Image:
        """One new image. Several results are several calls (run.py), which
        keeps every adapter simple and lets each result fail on its own."""
        raise NotImplementedError


def image_from(data: bytes, said: str = "") -> Image:
    """An image a provider sent back, typed by its bytes rather than by what
    the reply claimed."""
    kind = sniff(data)
    if not kind:
        raise ProviderError("the service sent back something that is not an image" + (f" ({said})" if said else ""))
    return Image(data, kind)


# Words a refusal uses when the key is fine and the account is what is stuck.
BILLING_WORDS = ("locked", "balance", "billing", "credit", "quota", "payment", "insufficient", "top up", "exhausted")


def billing_problem(detail: str) -> bool:
    lowered = (detail or "").lower()
    return any(word in lowered for word in BILLING_WORDS)


def status_error(status: int, detail: str, service: str) -> ProviderError:
    """The usual reading of an HTTP status from a provider."""
    detail = (detail or "").strip()[:300]
    if status == 402 or (status in (401, 403, 429) and billing_problem(detail)):
        return ProviderError(f"{service} says the account can't pay right now" + (f": {detail}" if detail else ""), FAIL_BILLING)
    if status in (401, 403):
        return ProviderError(f"{service} refused the key" + (f": {detail}" if detail else ""), FAIL_KEY)
    if status == 429 or status in (502, 503, 504):
        return ProviderError(f"{service} is busy right now; try again in a minute" + (f" ({detail})" if detail else ""), FAIL_BUSY)
    return ProviderError(f"{service} answered {status}" + (f": {detail}" if detail else ""))
