"""What every provider adapter is: a few facts for the picker, a way to check a
key, and one call that turns a prompt and some images into new images.

An adapter knows nothing about users, keys on file or allowances; that is
app/providers/run.py. It is handed a key (or none, for PhotoCraft) and either
returns images or raises ProviderError with a message a person can read.
"""
from __future__ import annotations

import base64
import re
from dataclasses import dataclass, field
from typing import ClassVar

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
    # Replicate and fal name the image input differently per model: the
    # field the image(s) go in, and whether it takes a list.
    input: str = ""
    many: bool = False
    # Replicate: the version to run, for a model that is not one of its
    # official ones (those run by name).
    version: str = ""
    # A cutout made by a general image model: the words it is always sent
    # (in place of the person's), and how the background comes back.
    # "green": flat green, removed here (app/models/compose.py key_out).
    fixed_prompt: str = ""
    background: str = ""


@dataclass
class Found:
    """A model a service's own list offers, from a refresh. Not offered to
    anyone until the owner adds it (app/models/ai_models.py)."""
    id: str
    label: str
    description: str = ""
    # When the service says it goes away (YYYY-MM-DD), or "".
    retires: str = ""
    # In the service's list but unlikely to be an editor (an upscaler, say):
    # not shown as new, but its being there means a model is not gone.
    hidden: bool = False
    # How new it is, to sort by: higher is newer. A release time where the
    # service gives one, else its place in the service's list.
    rank: float = 0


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
    # One-job background-removal tools, kept apart from models because the
    # daily refresh deliberately skips one-job tools (not_by_itself). Each
    # returns an image with transparency, takes no prompt (prompt=False) and
    # one photo (max_images=1). A general model listed here (Gemini)
    # gets its words from fixed_prompt.
    cutout_models: list[Model] = field(default_factory=list)

    def model(self, model_id: str) -> Model | None:
        return next((model for model in self.models if model.id == model_id), None)

    def cutout_model(self, model_id: str) -> Model | None:
        return next((model for model in self.cutout_models if model.id == model_id), None)

    def check(self, key: str) -> None:
        """Raises ProviderError(kind=FAIL_KEY) when the provider refuses the key."""
        raise NotImplementedError

    # Services change their models every few months, so the list above is
    # only where a new server starts: the owner refreshes it from the service.
    can_discover: ClassVar[bool] = True

    def discover(self, key: str) -> list[Found]:
        """The image-editing models the service offers this key now, best
        guess first. A name does not prove a model makes pictures, which is
        what the owner's Test is for."""
        raise NotImplementedError

    def describe(self, key: str, found: Found) -> Model:
        """A model to offer, from one the owner picked. Most services take
        every model the same way; Replicate and fal look up its inputs."""
        return Model(found.id, found.label or found.id, max_images=self.new_max_images, description=found.description)

    # Whether discover() lists everything the service runs, so a model
    # missing from it is gone. Replicate's is one collection, so it is not.
    complete_list: ClassVar[bool] = True

    # How many photos a model found by a refresh is offered with.
    new_max_images: ClassVar[int] = 1

    # Names a model taken on by itself must not have: cheap cut-downs and
    # previews stay something the owner adds by hand.
    not_by_itself: ClassVar[tuple[str, ...]] = ("preview", "lite", "mini", "latest")

    def auto_pick(self, found: list[Found], limit: int) -> list[Found]:
        """The newest models worth trying by themselves, newest first: the
        server keeps each service on its latest models without anyone
        knowing their names (app/models/ai_models.py tests each first)."""
        fit = [each for each in found if not each.hidden and not any(word in each.id.lower() for word in self.not_by_itself)]
        return sorted(fit, key=lambda each: -each.rank)[:limit]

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


def short(text: str, limit: int = 200) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def date_part(value: object) -> str:
    """YYYY-MM-DD from a date, a timestamp string or epoch seconds, or ""."""
    if isinstance(value, (int, float)) and value > 0:
        from datetime import datetime, timezone
        return datetime.fromtimestamp(value, timezone.utc).strftime("%Y-%m-%d")
    match = re.match(r"\d{4}-\d{2}-\d{2}", str(value or ""))
    return match.group(0) if match else ""


def get_json(url: str, headers: dict[str, str], service: str, read=None):  # noqa: ANN001, ANN201
    """GET a vendor's JSON, or ProviderError. read is the error reader."""
    from app.providers import http
    try:
        reply = http.request("GET", url, headers, timeout=60)
    except http.HttpError as error:
        raise ProviderError(f"could not reach {service}: {error}") from error
    if reply.status != 200:
        raise status_error(reply.status, read(reply) if read else reply.body[:200].decode("utf-8", "replace"), service)
    data = reply.json()
    if not isinstance(data, dict):
        raise ProviderError(f"{service} sent back a list it did not explain")
    return data


def image_input(schema: dict) -> tuple[str, bool, int]:
    """From a model's OpenAPI input schema: the field its photo(s) go in,
    whether it takes a list, and how many it takes. ("", False, 0) if none.
    A field called image_url(s) / input_image(s) / image_input wins over any
    other with "image" in its name; masks and references to a style do not."""
    properties = schema.get("properties") or {}
    best: tuple[int, str, bool, int] | None = None
    for name, spec in properties.items():
        lowered = name.lower()
        if "image" not in lowered or any(word in lowered for word in ("mask", "style", "size", "format", "num_", "resolution", "aspect", "prompt", "safety")):
            continue
        spec = spec if isinstance(spec, dict) else {}
        kinds = [spec] + [each for each in spec.get("anyOf") or [] if isinstance(each, dict)]
        many = any(each.get("type") == "array" for each in kinds)
        limit = next((each.get("maxItems") for each in kinds if isinstance(each.get("maxItems"), int)), 0)
        rank = 0 if lowered in ("image_url", "image_urls", "input_image", "input_images", "image_input", "image") else 1
        if name in (schema.get("required") or []):
            rank -= 1
        if best is None or rank < best[0]:
            best = (rank, name, many, limit if many else 1)
    if best is None:
        return "", False, 0
    return best[1], best[2], best[3] or (4 if best[2] else 1)


def epoch(value: object) -> float:
    """Seconds since 1970 from epoch seconds or an ISO time, or 0."""
    if isinstance(value, (int, float)):
        return float(value)
    from datetime import datetime
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0
