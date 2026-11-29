"""Putting a person from one photo into another: the images an AI service is
sent and the words it is told, for the two edit modes that need them.

insert: the photo, the person's photo, and a guide (the photo with a red
outline where the person goes). Image models follow a box drawn on a picture
far better than words such as "back row, left", but a model that takes only
two images gets the box in words instead.

blend: a photo with a person already placed in by hand (op "place"), and the
guide, so only the outlined part is changed: light, colour and shadow, never
the face.
"""
from __future__ import annotations

import io

from PIL import Image as Pil
from PIL import ImageDraw

from app.providers.base import Image

RED = (255, 0, 0)


def _clamp(box: dict) -> tuple[float, float, float, float]:
    x = min(max(float(box["x"]), 0.0), 1.0)
    y = min(max(float(box["y"]), 0.0), 1.0)
    w = min(max(float(box["w"]), 0.0), 1.0 - x)
    h = min(max(float(box["h"]), 0.0), 1.0 - y)
    return x, y, w, h


def guide_image(source: Image, box: dict) -> Image:
    """The photo with a thick red outline (no fill) around box."""
    picture = Pil.open(io.BytesIO(source.data))
    picture.load()
    picture = picture.convert("RGB")
    width, height = picture.size
    x, y, w, h = _clamp(box)
    line = max(3, round(min(width, height) / 120))
    left, top = round(x * width), round(y * height)
    right, bottom = round((x + w) * width) - 1, round((y + h) * height) - 1
    ImageDraw.Draw(picture).rectangle((left, top, max(left, right), max(top, bottom)), outline=RED, width=line)
    out = io.BytesIO()
    picture.save(out, "JPEG", quality=90)
    return Image(out.getvalue(), "image/jpeg")


def box_words(box: dict) -> str:
    """Where box is, in words, for a model that cannot be sent the guide."""
    x, y, w, h = _clamp(box)
    middle = x + w / 2
    side = "on the left" if middle < 0.36 else "on the right" if middle > 0.64 else "in the middle"
    bottom = y + h
    depth = "at the back" if bottom < 0.6 else "at the front" if bottom > 0.85 else "in the middle row"
    if h >= 0.6:
        size = "standing full height, about as tall as the people near them"
    elif h >= 0.3:
        size = "seen from about the waist up"
    else:
        size = "small, as if further away"
    percent = f"(roughly {round(x * 100)}-{round((x + w) * 100)}% across and {round(y * 100)}-{round(bottom * 100)}% down)"
    return f"{side}, {depth}, {size} {percent}"


def _with(words: str, text: str) -> str:
    words = words.strip()
    return f"{text} Also: {words}" if words else text


def insert_prompt(words: str, box: dict, has_guide: bool) -> str:
    if has_guide:
        place = (
            "standing inside the area outlined in red in image 3, filling that area at the same scale as the people "
            "around it. Image 3 only shows where; the red outline must not appear in the result."
        )
    else:
        place = f"placed {box_words(box)}."
    text = (
        "Image 1 is a group photo. Add the person from image 2 into image 1, " + place + " "
        "Keep their face, hair, clothes and body exactly as in image 2. Match the lighting, colour, focus and grain "
        "of image 1, with natural shadows. Keep everyone else and the background exactly as they are, and keep "
        "image 1's size and framing."
    )
    return _with(words, text)


def blend_prompt(words: str, box: dict, has_guide: bool) -> str:
    where = "inside the area outlined in red in image 2" if has_guide else f"{box_words(box)}"
    text = (
        f"In image 1, the person {where} was pasted in. Blend them in so the photo looks taken at once: match the "
        "lighting direction, colour, contrast, focus and grain of the rest of the photo, soften the cut edges and add "
        "natural shadows and contact with the floor or people around them. Do not change their face, hair, clothes or "
        "pose, and change nothing outside that area. Keep image 1's size and framing."
        + (" The red outline must not appear in the result." if has_guide else "")
    )
    return _with(words, text)


def plan(mode: str, words: str, box: dict | None, inputs: int, max_images: int) -> tuple[str, bool]:
    """The prompt to send and whether to send the guide, for an edit with
    inputs other photos. A plain or cutout edit is sent as asked."""
    if mode == "insert" and box is not None:
        guide = max_images >= 2 + inputs
        return insert_prompt(words, box, guide), guide
    if mode == "blend" and box is not None:
        guide = max_images >= 2
        return blend_prompt(words, box, guide), guide
    return words, False
