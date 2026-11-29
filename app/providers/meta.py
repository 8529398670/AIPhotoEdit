"""Meta's Muse Image, through the Meta Model API: the images edits endpoint,
which mirrors OpenAI's, with Meta's JSON body (images as data URIs) and one
base64 image back. Up to 10 images go in one edit, so a person or two can be
added to a group photo in one call.
https://dev.meta.ai/docs/api-reference/images/edit-image
"""
from __future__ import annotations

import base64

from app.providers import http
from app.providers.base import FAIL_REFUSED, Found, Image, Model, Provider, ProviderError, date_part, epoch, get_json, image_from, short, status_error
from app.providers.replicate import fetch_result

BASE = "https://api.meta.ai/v1"
SERVICE = "Meta"


def _error(reply: http.Reply) -> tuple[str, str]:
    data = reply.json()
    if isinstance(data, dict) and isinstance(data.get("error"), dict):
        return str(data["error"].get("message", "")), str(data["error"].get("code") or "")
    return reply.body[:200].decode("utf-8", "replace"), ""


class Meta(Provider):
    def check(self, key: str) -> None:
        try:
            reply = http.request("GET", f"{BASE}/models", {"Authorization": f"Bearer {key}"}, timeout=30)
        except http.HttpError as error:
            raise ProviderError(f"could not reach {SERVICE}: {error}") from error
        if reply.status != 200:
            raise status_error(reply.status, _error(reply)[0], SERVICE)

    new_max_images = 10

    def discover(self, key: str) -> list[Found]:
        """The Muse image models on the account (the list mirrors OpenAI's)."""
        data = get_json(f"{BASE}/models", {"Authorization": f"Bearer {key}"}, SERVICE, lambda reply: _error(reply)[0])
        found = []
        for model in data.get("data") or data.get("models") or []:
            name = str(model.get("id") or model.get("name") or "")
            if "image" not in name.lower():
                continue
            rank = epoch(model.get("created") or model.get("created_at") or 0) or float(len(found))
            found.append(Found(name, str(model.get("display_name") or name), short(model.get("description", "")), date_part(model.get("shutdown_date") or model.get("deprecation_date")), False, rank))
        return found

    def edit(self, key: str, model: Model, prompt: str, images: list[Image]) -> Image:
        payload = {
            "model": model.id,
            "prompt": prompt,
            "images": [{"image_url": image.data_uri()} for image in images],
            "n": 1,
            "output_format": "png",
        }
        try:
            reply = http.post_json(f"{BASE}/images/edits", payload, {"Authorization": f"Bearer {key}"})
        except http.HttpError as error:
            raise ProviderError(f"could not reach {SERVICE}: {error}") from error
        if reply.status != 200:
            message, code = _error(reply)
            if code == "content_policy_violation":
                raise ProviderError(f"{SERVICE} would not make this picture: {message[:300]}", FAIL_REFUSED)
            raise status_error(reply.status, message, SERVICE)
        for item in (reply.json() or {}).get("data") or []:
            if item.get("b64_json"):
                return image_from(base64.b64decode(item["b64_json"]))
            if item.get("url"):
                return fetch_result(item["url"], SERVICE)
        raise ProviderError(f"{SERVICE} sent back no picture")


PROVIDER = Meta(
    id="meta",
    label="Meta Muse",
    sends_to="Meta",
    key_url="https://dev.meta.ai/",
    models=[
        Model("muse-image-1.0", "Muse Image", max_images=10, description="Takes up to 10 photos at once; good for adding people."),
    ],
)
