"""Replicate: open models (Flux Kontext and others) run on someone else's GPUs.
The images go up through its files API first, a prediction runs with them,
and the result is a URL that is downloaded.
https://replicate.com/docs/reference/http
"""
from __future__ import annotations

import time

from app.providers import http
from app.providers.base import FAIL_FAILED, FAIL_REFUSED, Image, Model, Provider, ProviderError, image_from, status_error

BASE = "https://api.replicate.com/v1"
SERVICE = "Replicate"
# How long a prediction may take in all, polling every POLL_SECONDS once the
# first call's own wait is over.
TOTAL_SECONDS = 300
POLL_SECONDS = 2


def _detail(reply: http.Reply) -> str:
    data = reply.json()
    if isinstance(data, dict):
        return str(data.get("detail") or data.get("title") or "")
    return ""


def fetch_result(url: str, service: str) -> Image:
    """A result a provider points at, downloaded through the guarded client."""
    try:
        reply = http.request("GET", url, timeout=120)
    except http.HttpError as error:
        raise ProviderError(f"could not download the picture from {service}: {error}") from error
    if reply.status != 200:
        raise ProviderError(f"could not download the picture from {service} (status {reply.status})")
    return image_from(reply.body)


class Replicate(Provider):
    # Each model's input names: where the image(s) go, and whether it takes a list.
    inputs: dict[str, tuple[str, bool]] = {}

    def _auth(self, key: str) -> dict[str, str]:
        return {"Authorization": f"Bearer {key}"}

    def check(self, key: str) -> None:
        try:
            reply = http.request("GET", f"{BASE}/account", self._auth(key), timeout=30)
        except http.HttpError as error:
            raise ProviderError(f"could not reach {SERVICE}: {error}") from error
        if reply.status != 200:
            raise status_error(reply.status, _detail(reply), SERVICE)

    def _upload(self, key: str, image: Image, index: int) -> str:
        body, kind = http.multipart([], [("content", f"image{index}", image.type, image.data)])
        try:
            reply = http.request("POST", f"{BASE}/files", {**self._auth(key), "Content-Type": kind}, body, timeout=120)
        except http.HttpError as error:
            raise ProviderError(f"could not send the photo to {SERVICE}: {error}") from error
        if reply.status not in (200, 201):
            raise status_error(reply.status, _detail(reply), SERVICE)
        url = ((reply.json() or {}).get("urls") or {}).get("get", "")
        if not url:
            raise ProviderError(f"{SERVICE} did not say where the photo went")
        return url

    def edit(self, key: str, model: Model, prompt: str, images: list[Image]) -> Image:
        field, many = self.inputs[model.id]
        urls = [self._upload(key, image, index) for index, image in enumerate(images)]
        payload = {"input": {"prompt": prompt, field: urls if many else urls[0], "output_format": "png"}}
        started = time.monotonic()
        try:
            reply = http.post_json(f"{BASE}/models/{model.id}/predictions", payload, {**self._auth(key), "Prefer": "wait=60"}, timeout=90)
        except http.HttpError as error:
            raise ProviderError(f"could not reach {SERVICE}: {error}") from error
        if reply.status not in (200, 201):
            raise status_error(reply.status, _detail(reply), SERVICE)
        prediction = reply.json() or {}
        while prediction.get("status") in ("starting", "processing"):
            if time.monotonic() - started > TOTAL_SECONDS:
                raise ProviderError(f"{SERVICE} took too long")
            time.sleep(POLL_SECONDS)
            link = (prediction.get("urls") or {}).get("get", "")
            if not link.startswith(BASE + "/"):
                raise ProviderError(f"{SERVICE} gave no way to follow the edit")
            try:
                reply = http.request("GET", link, self._auth(key), timeout=30)
            except http.HttpError as error:
                raise ProviderError(f"could not reach {SERVICE}: {error}") from error
            if reply.status != 200:
                raise status_error(reply.status, _detail(reply), SERVICE)
            prediction = reply.json() or {}
        if prediction.get("status") != "succeeded":
            error = str(prediction.get("error") or prediction.get("status") or "no result")
            kind = FAIL_REFUSED if "sensitive" in error.lower() or "nsfw" in error.lower() else FAIL_FAILED
            raise ProviderError(f"{SERVICE}: {error[:300]}", kind)
        output = prediction.get("output")
        url = output[0] if isinstance(output, list) and output else output
        if not isinstance(url, str) or not url:
            raise ProviderError(f"{SERVICE} sent back no picture")
        return fetch_result(url, SERVICE)


PROVIDER = Replicate(
    id="replicate",
    label="Replicate",
    sends_to="Replicate (and the model's maker)",
    key_url="https://replicate.com/account/api-tokens",
    models=[
        Model("black-forest-labs/flux-kontext-pro", "Flux Kontext Pro", max_images=1, description="Precise edits to one photo."),
        Model("google/nano-banana", "Nano Banana", max_images=3, description="Google's model, billed through Replicate."),
    ],
)
PROVIDER.inputs = {
    "black-forest-labs/flux-kontext-pro": ("input_image", False),
    "google/nano-banana": ("image_input", True),
}
