"""Replicate: open models (Flux Kontext and others) run on someone else's GPUs.
The images go up through its files API first, a prediction runs with them,
and the result is a URL that is downloaded.
https://replicate.com/docs/reference/http
"""
from __future__ import annotations

import time

from app.providers import http
from app.providers.base import FAIL_FAILED, FAIL_REFUSED, Found, Image, Model, Provider, ProviderError, epoch, get_json, image_from, image_input, short, status_error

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


def output_url(output: object) -> str:
    """The picture's URL from a prediction's output: a list of URLs for an
    editor, a single URL string for a one-job tool such as a background remover."""
    url = output[0] if isinstance(output, list) and output else output
    return url if isinstance(url, str) else ""


class Replicate(Provider):
    def _auth(self, key: str) -> dict[str, str]:
        return {"Authorization": f"Bearer {key}"}

    def check(self, key: str) -> None:
        try:
            reply = http.request("GET", f"{BASE}/account", self._auth(key), timeout=30)
        except http.HttpError as error:
            raise ProviderError(f"could not reach {SERVICE}: {error}") from error
        if reply.status != 200:
            raise status_error(reply.status, _detail(reply), SERVICE)

    def discover(self, key: str) -> list[Found]:
        """Replicate's own "image editing" collection, most run first."""
        data = get_json(f"{BASE}/collections/image-editing", self._auth(key), SERVICE, _detail)
        models = sorted(data.get("models") or [], key=lambda each: -int(each.get("run_count") or 0))
        return [
            Found(f"{model['owner']}/{model['name']}", f"{model['owner']}/{model['name']}", short(model.get("description", "")), "", False,
                  epoch((model.get("latest_version") or {}).get("created_at") or model.get("created_at") or 0))
            for model in models if model.get("owner") and model.get("name")
        ]

    complete_list = False
    # Its collection is sorted by runs above; only the most run are candidates.
    POPULAR = 15

    def auto_pick(self, found: list[Found], limit: int) -> list[Found]:
        return super().auto_pick(found[: self.POPULAR], limit)

    def describe(self, key: str, found: Found) -> Model:
        """Where this model takes its photo, from its input schema."""
        data = get_json(f"{BASE}/models/{found.id}", self._auth(key), SERVICE, _detail)
        version = data.get("latest_version") or {}
        schema = ((version.get("openapi_schema") or {}).get("components") or {}).get("schemas", {}).get("Input") or {}
        field, many, limit = image_input(schema)
        if not field:
            raise ProviderError(f"{found.id} takes no photo, so it can't edit one")
        official = bool(data.get("is_official")) or not version.get("id")
        return Model(found.id, found.label or found.id, max_images=limit, description=short(data.get("description") or found.description),
                     input=field, many=many, version="" if official else str(version["id"]))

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
        urls = [self._upload(key, image, index) for index, image in enumerate(images)]
        given = urls if model.many else urls[0]
        # A one-job tool takes the photo alone; its other inputs have defaults.
        payload: dict = {"input": {"prompt": prompt, model.input: given, "output_format": "png"} if model.prompt else {model.input: given}}
        target = f"{BASE}/models/{model.id}/predictions"
        if model.version:
            payload["version"] = model.version
            target = f"{BASE}/predictions"
        started = time.monotonic()
        try:
            reply = http.post_json(target, payload, {**self._auth(key), "Prefer": "wait=60"}, timeout=90)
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
        url = output_url(prediction.get("output"))
        if not url:
            raise ProviderError(f"{SERVICE} sent back no picture")
        return fetch_result(url, SERVICE)


PROVIDER = Replicate(
    id="replicate",
    label="Replicate",
    sends_to="Replicate (and the model's maker)",
    key_url="https://replicate.com/account/api-tokens",
    models=[
        Model("black-forest-labs/flux-kontext-pro", "Flux Kontext Pro", max_images=1, description="Precise edits to one photo.", input="input_image"),
        Model("google/nano-banana", "Nano Banana", max_images=3, description="Google's model, billed through Replicate.", input="image_input", many=True),
    ],
    cutout_models=[
        Model("851-labs/background-remover", "Background remover", prompt=False, description="Cuts the subject out, with a transparent background.", input="image",
              version="a029dff38972b5fda4ec5d75d7d1cd25aeff621d2cf4946a41055d7db66b80bc"),
    ],
)
