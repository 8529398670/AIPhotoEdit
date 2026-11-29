"""fal.ai: open and partner models behind one synchronous endpoint per model.
The images go in as data URIs, and the result is a URL that is downloaded.
https://docs.fal.ai/model-apis/model-endpoints
"""
from __future__ import annotations

import base64
from urllib.parse import quote

from app.providers import http
from app.providers.base import FAIL_REFUSED, Found, Image, Model, Provider, ProviderError, date_part, epoch, get_json, image_from, image_input, short, status_error
from app.providers.replicate import fetch_result

BASE = "https://fal.run"
# The catalog: what models there are, and each one's inputs.
CATALOG = "https://api.fal.ai/v1/models"
CATALOG_PAGES = 8
SERVICE = "fal"


def _detail(reply: http.Reply) -> str:
    data = reply.json()
    if isinstance(data, dict):
        detail = data.get("detail")
        if isinstance(detail, list) and detail:
            detail = detail[0].get("msg", "") if isinstance(detail[0], dict) else detail[0]
        return str(detail or data.get("message") or "")
    return reply.body[:200].decode("utf-8", "replace")


def result_url(data: dict) -> str:
    """Where the picture is, from a reply: {"images": [{"url"}]} for an
    editor, {"image": {"url"}} for a one-job tool such as a background remover."""
    single = data.get("image")
    if isinstance(single, dict) and single.get("url"):
        return str(single["url"])
    listed = data.get("images") or [{}]
    return str((listed[0] if isinstance(listed[0], dict) else {}).get("url", ""))


class Fal(Provider):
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

    def discover(self, key: str) -> list[Found]:
        """fal's image-to-image catalog, most used first. Only endpoints that
        say they edit are shown as new; upscalers, LoRA trainers and the like
        are kept hidden, so a model in use is not taken for gone."""
        found: list[Found] = []
        cursor = ""
        for _ in range(CATALOG_PAGES):
            data = get_json(f"{CATALOG}?category=image-to-image&status=active&limit=100" + (f"&cursor={cursor}" if cursor else ""), {"Authorization": f"Key {key}"}, SERVICE, _detail)
            for model in data.get("models") or []:
                endpoint = str(model.get("endpoint_id", ""))
                if not endpoint:
                    continue
                meta = model.get("metadata") or {}
                hidden = "edit" not in endpoint or "lora" in endpoint
                found.append(Found(endpoint, str(meta.get("display_name") or endpoint), "" if hidden else short(meta.get("description", "")), date_part(model.get("retires_at")), hidden, epoch(meta.get("date") or 0)))
            cursor = str(data.get("next_cursor") or "")
            if not data.get("has_more") or not cursor:
                break
        return found

    # Tools for one job (restoring, relighting, trying clothes on), not
    # general editors.
    not_by_itself = Provider.not_by_itself + ("restoration", "removal", "reframe", "relight", "try-on", "expand", "angles", "inpaint", "background", "character", "/base/", "turbo", "flash", "klein")
    # fal lists hundreds; only the most used are candidates, newest first.
    POPULAR = 15

    def auto_pick(self, found: list[Found], limit: int) -> list[Found]:
        popular = [each for each in found if not each.hidden][: self.POPULAR]
        return super().auto_pick(popular, limit)

    def describe(self, key: str, found: Found) -> Model:
        """Where this endpoint takes its photo, from its OpenAPI schema."""
        data = get_json(f"{CATALOG}?endpoint_id={quote(found.id, safe='/')}&expand=openapi-3.0", {"Authorization": f"Key {key}"}, SERVICE, _detail)
        models = data.get("models") or []
        if not models:
            raise ProviderError(f"{SERVICE} has no model called {found.id}")
        model = models[0]
        schemas = ((model.get("openapi") or {}).get("components") or {}).get("schemas") or {}
        schema = next((each for name, each in schemas.items() if name.endswith("Input") and "prompt" in (each.get("properties") or {})), {})
        field, many, limit = image_input(schema)
        if not field:
            raise ProviderError(f"{found.id} takes no photo, so it can't edit one")
        meta = model.get("metadata") or {}
        return Model(found.id, str(meta.get("display_name") or found.label or found.id), max_images=limit,
                     description=short(meta.get("description") or found.description), input=field, many=many)

    def edit(self, key: str, model: Model, prompt: str, images: list[Image]) -> Image:
        uris = [image.data_uri() for image in images]
        if model.prompt:
            payload = {"prompt": prompt, model.input: uris if model.many else uris[0], "num_images": 1, "output_format": "png"}
        else:
            payload = {model.input: uris if model.many else uris[0]}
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
        result = result_url(data)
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
        Model("fal-ai/flux-pro/kontext", "Flux Kontext Pro", max_images=1, description="Precise edits to one photo.", input="image_url"),
        Model("fal-ai/nano-banana/edit", "Nano Banana", max_images=3, description="Google's model, billed through fal.", input="image_urls", many=True),
    ],
    cutout_models=[
        Model("fal-ai/birefnet", "BiRefNet", prompt=False, description="Cuts the subject out, with a transparent background.", input="image_url"),
    ],
)
