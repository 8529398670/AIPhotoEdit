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


def _headcount(people: int | None) -> str:
    """The count to hold the model to, when the faces in the photo are known."""
    if not people:
        return ""
    have = "1 person" if people == 1 else f"{people} people"
    want = f"{people + 1} people"
    return f" Image 1 has {have}; the result must have {want}: all {have} from image 1 plus the new one."


def insert_prompt(words: str, box: dict, has_guide: bool, people: int | None = None) -> str:
    if has_guide:
        place = (
            "standing inside the area outlined in red in image 3, filling that area at the same scale as the people "
            "around it. Image 3 only shows where; the red outline must not appear in the result."
        )
    else:
        place = f"placed {box_words(box)}."
    # Models told only "add them here" tend to turn whoever is nearest the
    # box into the new person; every line below is there to stop that.
    text = (
        "Image 1 is a group photo. Add the person from image 2 into image 1 as one extra person, " + place + " "
        "This is an addition, not a replacement: do not remove, replace, cover or change anyone already in image 1, "
        "and do not give anyone in image 1 the new person's face, hair or clothes. If the area overlaps someone "
        "already there, put the new person beside or just behind them so both stay fully recognisable."
        + _headcount(people) + " "
        "If image 2 shows more than one person, add only the one the photo is of (the most prominent, or the one "
        "matching any face close-ups). "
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


def likeness_words(first: int, refs: int, description: str) -> str:
    """What to say about a person's extra face pictures and description."""
    text = ""
    if refs == 1:
        text += f" Image {first} is a close-up of the same person's face from another photo: use it to get their face exactly right."
    elif refs > 1:
        text += (f" Images {first} to {first + refs - 1} are close-ups of the same person's face from other photos: "
                 "use them to get their face exactly right.")
    if description:
        text += f" They look like this: {description.strip()}."
    return text


def ref_budget(mode: str, inputs: int, guide: bool, max_images: int) -> int:
    """How many face pictures fit after the photo, the inputs and the guide."""
    if mode not in ("insert", "swap"):
        return 0
    return max(0, max_images - 1 - inputs - int(guide))


def swap_prompt(words: str, box: dict, has_guide: bool) -> str:
    where = "inside the area outlined in red in image 3" if has_guide else box_words(box)
    text = (
        f"Image 1 is a group photo. Replace only the face of the person {where} with their face from image 2 "
        "(the same person, with a better expression). Keep their head angle, hair, size and position as in image 1, "
        "and match image 1's lighting, colour, focus and skin tone. Change nothing else: everyone else, the "
        "background, the size and the framing stay exactly as they are."
        + (" The red outline must not appear in the result." if has_guide else "")
    )
    return _with(words, text)


def plan(mode: str, words: str, box: dict | None, inputs: int, max_images: int, refs: int = 0, description: str = "",
         people: int | None = None) -> tuple[str, bool]:
    """The prompt to send and whether to send the guide, for an edit with
    inputs other photos. refs face pictures of the person follow the guide.
    people is how many faces are in the photo, when known (insert only).
    A plain or cutout edit is sent as asked."""
    if mode in ("insert", "swap") and box is not None:
        guide = max_images >= 2 + inputs
        text = insert_prompt(words, box, guide, people) if mode == "insert" else swap_prompt(words, box, guide)
        extra = likeness_words(2 + inputs + int(guide), refs, description)
        if extra:
            text = text.replace(" Also: ", extra + " Also: ", 1) if " Also: " in text else text + extra
        return text, guide
    if mode == "blend" and box is not None:
        guide = max_images >= 2
        return blend_prompt(words, box, guide), guide
    return words, False


# How green a pixel must be, over its red and blue, to count as background:
# at KEY_LOW or less it is the person, at KEY_HIGH or more it is gone, and in
# between (hair, soft edges) it is see-through in step.
KEY_LOW = 40
KEY_HIGH = 110


def key_out(result: Image) -> Image:
    """A person on flat green (a Gemini cutout) as a PNG with the green made
    transparent, the green spill taken off the edges, and cropped to the
    person."""
    from PIL import ImageChops, ImageFilter

    from app.providers.base import ProviderError

    try:
        picture = Pil.open(io.BytesIO(result.data))
        picture.load()
    except OSError as error:
        raise ProviderError(f"the cutout could not be read: {error}") from error
    red, green, blue = picture.convert("RGB").split()
    other = ImageChops.lighter(red, blue)
    greenness = ImageChops.subtract(green, other)
    span = KEY_HIGH - KEY_LOW
    alpha = greenness.point(lambda value: 255 if value <= KEY_LOW else 0 if value >= KEY_HIGH else round(255 * (KEY_HIGH - value) / span))
    # Near the edge, green light on hair and skin is pulled down to the
    # other channels; inside the person colours stay as they were.
    edge = alpha.filter(ImageFilter.MinFilter(5)).point(lambda value: 255 if value < 255 else 0)
    green = Pil.composite(ImageChops.darker(green, other), green, edge)
    out = Pil.merge("RGBA", (red, green, blue, alpha))
    return _trimmed(out)


def _trimmed(out: Pil.Image) -> Image:
    from app.providers.base import ProviderError

    bounds = out.getchannel("A").point(lambda value: 255 if value > 16 else 0).getbbox()
    if bounds is None:
        raise ProviderError("the cutout came back with nobody in it")
    buffer = io.BytesIO()
    out.crop(bounds).save(buffer, "PNG")
    return Image(buffer.getvalue(), "image/png")


def face_picture(data: bytes, box: dict, margin: float = 0.6, size: int = 512) -> Image:
    """A close-up of one face (box, as fractions of the upright photo) with
    room around it for hair, at most size pixels, to send as a likeness."""
    from PIL import ImageOps

    picture = ImageOps.exif_transpose(Pil.open(io.BytesIO(data))).convert("RGB")
    width, height = picture.size
    cx, cy = (box["x"] + box["w"] / 2) * width, (box["y"] + box["h"] / 2) * height
    side = max(box["w"] * width, box["h"] * height) * (1 + 2 * margin)
    area = (max(0, cx - side / 2), max(0, cy - side / 2), min(width, cx + side / 2), min(height, cy + side / 2))
    face = picture.crop(tuple(round(v) for v in area))
    face.thumbnail((size, size))
    out = io.BytesIO()
    face.save(out, "JPEG", quality=90)
    return Image(out.getvalue(), "image/jpeg")


def inside(face_box: dict, box: dict, slack: float = 0.15) -> bool:
    """Whether a face's centre is within box, give or take slack of its size."""
    cx, cy = face_box["x"] + face_box["w"] / 2, face_box["y"] + face_box["h"] / 2
    x, y, w, h = _clamp(box)
    return x - w * slack <= cx <= x + w * (1 + slack) and y - h * slack <= cy <= y + h * (1 + slack)
