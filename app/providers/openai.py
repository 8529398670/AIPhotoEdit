"""OpenAI's gpt-image models, through the Images API's edits endpoint: the
images as multipart files, the prompt beside them, one base64 image back.
https://platform.openai.com/docs/api-reference/images/createEdit
"""
from __future__ import annotations

import base64

from app.providers import http
import re

from app.providers.base import FAIL_REFUSED, Found, Image, Model, Provider, ProviderError, date_part, get_json, image_from, status_error

BASE = "https://api.openai.com/v1"
SERVICE = "OpenAI"
EXTENSIONS = {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp", "image/gif": "gif"}


def _error(reply: http.Reply) -> tuple[str, str]:
    data = reply.json()
    if isinstance(data, dict) and isinstance(data.get("error"), dict):
        return str(data["error"].get("message", "")), str(data["error"].get("code") or "")
    return reply.body[:200].decode("utf-8", "replace"), ""


def _pretty(name: str) -> str:
    """gpt-image-2.6-flare -> GPT Image 2.6 Flare."""
    words = ["ChatGPT" if word == "chatgpt" else "GPT" if word == "gpt" else word for word in name.split("-")]
    return " ".join(word if word[:1].isupper() or word[:1].isdigit() else word.capitalize() for word in words)


class OpenAI(Provider):
    def check(self, key: str) -> None:
        try:
            reply = http.request("GET", f"{BASE}/models", {"Authorization": f"Bearer {key}"}, timeout=30)
        except http.HttpError as error:
            raise ProviderError(f"could not reach {SERVICE}: {error}") from error
        if reply.status != 200:
            raise status_error(reply.status, _error(reply)[0], SERVICE)

    new_max_images = 4

    def discover(self, key: str) -> list[Found]:
        """Every gpt-image model on the account. Dated snapshots
        (gpt-image-2-2026-04-21) are left out: the plain name is the same
        model, kept current."""
        data = get_json(f"{BASE}/models", {"Authorization": f"Bearer {key}"}, SERVICE, lambda reply: _error(reply)[0])
        found = []
        for model in data.get("data") or []:
            name = str(model.get("id", ""))
            if "image" not in name or name.startswith(("dall-e", "tts", "whisper")) or re.search(r"-\d{4}-\d{2}-\d{2}$", name):
                continue
            found.append(Found(name, _pretty(name), "", date_part(model.get("shutdown_date")), False, float(model.get("created") or 0)))
        return sorted(found, key=lambda each: -each.rank)

    def edit(self, key: str, model: Model, prompt: str, images: list[Image]) -> Image:
        files = [("image[]", f"image{index}.{EXTENSIONS.get(image.type, 'png')}", image.type, image.data) for index, image in enumerate(images)]
        fields = [("model", model.id), ("prompt", prompt), ("n", "1")]
        if model.id in KEEPS_FACES:
            fields.append(("input_fidelity", "high"))
        body, kind = http.multipart(fields, files)
        try:
            reply = http.request("POST", f"{BASE}/images/edits", {"Authorization": f"Bearer {key}", "Content-Type": kind}, body)
        except http.HttpError as error:
            raise ProviderError(f"could not reach {SERVICE}: {error}") from error
        if reply.status != 200:
            message, code = _error(reply)
            if code in ("moderation_blocked", "content_policy_violation"):
                raise ProviderError(f"{SERVICE} would not make this picture: {message[:300]}", FAIL_REFUSED)
            raise status_error(reply.status, message, SERVICE)
        for item in (reply.json() or {}).get("data") or []:
            if item.get("b64_json"):
                return image_from(base64.b64decode(item["b64_json"]))
        raise ProviderError(f"{SERVICE} sent back no picture")


# Models that take input_fidelity=high: "match the faces in the photo". On
# gpt-image-1.5 it keeps faces far better; gpt-image-2 refuses the field (it
# keeps them anyway), and mini's results redraw faces either way.
KEEPS_FACES = {"gpt-image-1.5"}

PROVIDER = OpenAI(
    id="openai",
    label="OpenAI",
    sends_to="OpenAI",
    key_url="https://platform.openai.com/api-keys",
    models=[
        Model("gpt-image-2", "GPT Image 2 (best)", max_images=4, description="Keeps faces and the photo's shape; careful with instructions."),
        Model("gpt-image-1.5", "GPT Image 1.5", max_images=4, description="Good with faces, but crops to 3:2 or square."),
        Model("gpt-image-1-mini", "GPT Image mini (cheap)", max_images=4, description="Cheapest, but redraws faces: not for family photos."),
    ],
)
