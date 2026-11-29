"""OpenAI's gpt-image models, through the Images API's edits endpoint: the
images as multipart files, the prompt beside them, one base64 image back.
https://platform.openai.com/docs/api-reference/images/createEdit
"""
from __future__ import annotations

import base64

from app.providers import http
from app.providers.base import FAIL_REFUSED, Image, Model, Provider, ProviderError, image_from, status_error

BASE = "https://api.openai.com/v1"
SERVICE = "OpenAI"
EXTENSIONS = {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp", "image/gif": "gif"}


def _error(reply: http.Reply) -> tuple[str, str]:
    data = reply.json()
    if isinstance(data, dict) and isinstance(data.get("error"), dict):
        return str(data["error"].get("message", "")), str(data["error"].get("code") or "")
    return reply.body[:200].decode("utf-8", "replace"), ""


class OpenAI(Provider):
    def check(self, key: str) -> None:
        try:
            reply = http.request("GET", f"{BASE}/models", {"Authorization": f"Bearer {key}"}, timeout=30)
        except http.HttpError as error:
            raise ProviderError(f"could not reach {SERVICE}: {error}") from error
        if reply.status != 200:
            raise status_error(reply.status, _error(reply)[0], SERVICE)

    def edit(self, key: str, model: Model, prompt: str, images: list[Image]) -> Image:
        files = [("image[]", f"image{index}.{EXTENSIONS.get(image.type, 'png')}", image.type, image.data) for index, image in enumerate(images)]
        body, kind = http.multipart([("model", model.id), ("prompt", prompt), ("n", "1")], files)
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


PROVIDER = OpenAI(
    id="openai",
    label="OpenAI",
    sends_to="OpenAI",
    key_url="https://platform.openai.com/api-keys",
    models=[
        Model("gpt-image-1", "GPT Image", max_images=4, description="Careful with instructions; can change faces a little."),
        Model("gpt-image-1-mini", "GPT Image mini", max_images=4, description="Cheaper and quicker."),
    ],
)
