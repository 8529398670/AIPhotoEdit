"""fal.ai: open and partner models behind one synchronous endpoint per model.
The images go in as data URIs, and the result is a URL that is downloaded.
https://docs.fal.ai/model-apis/model-endpoints
"""
from __future__ import annotations

import base64

from app.providers import http
from app.providers.base import FAIL_REFUSED, Image, Model, Provider, ProviderError, image_from, status_error
from app.providers.replicate import fetch_result

BASE = "https://fal.run"
SERVICE = "fal"


def _detail(reply: http.Reply) -> str:
    data = reply.json()
    if isinstance(data, dict):
        detail = data.get("detail")
        if isinstance(detail, list) and detail:
            detail = detail[0].get("msg", "") if isinstance(detail[0], dict) else detail[0]
        return str(detail or data.get("message") or "")
    return reply.body[:200].decode("utf-8", "replace")


class Fal(Provider):
    inputs: dict[str, tuple[str, bool]] = {}

    def check(self, key: str) -> None:
        """fal has no cheap "who am I". A request with no input is refused
        for the input (422) when the key is good, and 401 when it is not."""
        try:
            reply = http.post_json(f"{BASE}/{self.models[0].id}", {}, {"Authorization": f"Key {key}"}, timeout=30)
        except http.HttpError as error:
            raise ProviderError(f"could not reach {SERVICE}: {error}") from error
        if reply.status in (401, 402, 403):
            # A locked account (no balance) is a billing problem, not a bad
            # key: status_error tells them apart by the words fal uses.
            raise status_error(reply.status, _detail(reply), SERVICE)

    def edit(self, key: str, model: Model, prompt: str, images: list[Image]) -> Image:
        field, many = self.inputs[model.id]
        uris = [image.data_uri() for image in images]
        payload = {"prompt": prompt, field: uris if many else uris[0], "num_images": 1, "output_format": "png"}
        try:
            reply = http.post_json(f"{BASE}/{model.id}", payload, {"Authorization": f"Key {key}"}, timeout=300)
        except http.HttpError as error:
            raise ProviderError(f"could not reach {SERVICE}: {error}") from error
        if reply.status != 200:
            detail = _detail(reply)
            if reply.status == 422 and "nsfw" in detail.lower():
                raise ProviderError(f"{SERVICE} would not make this picture: {detail[:300]}", FAIL_REFUSED)
            raise status_error(reply.status, detail, SERVICE)
        data = reply.json() or {}
        if any(data.get("has_nsfw_concepts") or []):
            raise ProviderError(f"{SERVICE} would not make this picture", FAIL_REFUSED)
        result = (data.get("images") or [{}])[0].get("url", "")
        if result.startswith("data:"):
            return image_from(base64.b64decode(result.split(",", 1)[1]))
        if not result:
            raise ProviderError(f"{SERVICE} sent back no picture")
        return fetch_result(result, SERVICE)


PROVIDER = Fal(
    id="fal",
    label="fal.ai",
    sends_to="fal.ai (and the model's maker)",
    key_url="https://fal.ai/dashboard/keys",
    models=[
        Model("fal-ai/flux-pro/kontext", "Flux Kontext Pro", max_images=1, description="Precise edits to one photo."),
        Model("fal-ai/nano-banana/edit", "Nano Banana", max_images=3, description="Google's model, billed through fal."),
    ],
)
PROVIDER.inputs = {
    "fal-ai/flux-pro/kontext": ("image_url", False),
    "fal-ai/nano-banana/edit": ("image_urls", True),
}
