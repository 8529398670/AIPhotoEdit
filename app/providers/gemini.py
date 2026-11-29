"""Google Gemini's image models ("Nano Banana"), through the Gemini API:
generateContent with the prompt and the images as inline parts, asking for an
image back. https://ai.google.dev/gemini-api/docs/image-generation
"""
from __future__ import annotations

import base64

from app.providers import http
from app.providers.base import FAIL_KEY, FAIL_REFUSED, Image, Model, Provider, ProviderError, image_from, status_error

BASE = "https://generativelanguage.googleapis.com/v1beta"
SERVICE = "Google Gemini"


def _detail(reply: http.Reply) -> str:
    data = reply.json()
    if isinstance(data, dict) and isinstance(data.get("error"), dict):
        return str(data["error"].get("message", ""))
    return reply.body[:200].decode("utf-8", "replace")


def _failure(reply: http.Reply) -> ProviderError:
    detail = _detail(reply)
    # A wrong key is a 400 here, not a 401.
    if reply.status == 400 and ("API key" in detail or "API_KEY" in detail):
        return ProviderError(f"{SERVICE} refused the key: {detail}", FAIL_KEY)
    return status_error(reply.status, detail, SERVICE)


class Gemini(Provider):
    def check(self, key: str) -> None:
        try:
            reply = http.request("GET", f"{BASE}/models?pageSize=1", {"x-goog-api-key": key}, timeout=30)
        except http.HttpError as error:
            raise ProviderError(f"could not reach {SERVICE}: {error}") from error
        if reply.status != 200:
            raise _failure(reply)

    def edit(self, key: str, model: Model, prompt: str, images: list[Image]) -> Image:
        parts: list[dict] = [{"text": prompt}]
        for image in images:
            parts.append({"inline_data": {"mime_type": image.type, "data": base64.b64encode(image.data).decode("ascii")}})
        payload = {
            "contents": [{"role": "user", "parts": parts}],
            "generationConfig": {"responseModalities": ["TEXT", "IMAGE"]},
        }
        try:
            reply = http.post_json(f"{BASE}/models/{model.id}:generateContent", payload, {"x-goog-api-key": key})
        except http.HttpError as error:
            raise ProviderError(f"could not reach {SERVICE}: {error}") from error
        if reply.status != 200:
            raise _failure(reply)
        data = reply.json() or {}
        blocked = (data.get("promptFeedback") or {}).get("blockReason")
        if blocked:
            raise ProviderError(f"{SERVICE} would not make this picture ({blocked})", FAIL_REFUSED)
        said = ""
        for candidate in data.get("candidates") or []:
            for part in (candidate.get("content") or {}).get("parts") or []:
                inline = part.get("inlineData") or part.get("inline_data")
                if inline and inline.get("data"):
                    return image_from(base64.b64decode(inline["data"]))
                if part.get("text"):
                    said = part["text"]
            reason = candidate.get("finishReason", "")
            if reason and reason not in ("STOP", "MAX_TOKENS"):
                raise ProviderError(f"{SERVICE} would not make this picture ({reason})" + (f": {said[:300]}" if said else ""), FAIL_REFUSED)
        raise ProviderError(f"{SERVICE} sent back no picture" + (f": {said[:300]}" if said else ""), FAIL_REFUSED)


PROVIDER = Gemini(
    id="gemini",
    label="Google Gemini",
    sends_to="Google",
    key_url="https://aistudio.google.com/apikey",
    models=[
        Model("gemini-3.1-flash-image", "Gemini 3.1 Flash Image (fast)", max_images=6, description="Quick, and good at keeping faces."),
        Model("gemini-3-pro-image", "Gemini 3 Pro Image (best)", max_images=6, description="Slower, more careful, better with several people."),
        Model("gemini-2.5-flash-image", "Nano Banana (older)", max_images=3, description="The first Nano Banana: quick, keeps faces, lower resolution."),
    ],
)
