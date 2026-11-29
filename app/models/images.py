"""The few things the server does to an image itself, with Pillow.

The page makes the thumbnail for everything it uploads (static/js/photo_images.js),
so the server never had to decode an image. An AI edit is different: its
result arrives on the server, nobody's browser is waiting to make the
thumbnail, and the photo sent out may be bigger than a service takes. So:

- for_service: the photo as an AI service should get it. Turned upright
  (phones store that as an EXIF note, and services ignore it), and, past
  SERVICE_EDGE pixels or SERVICE_BYTES, shrunk to a JPEG. Nothing is lost:
  the original stays as it was; this copy is only sent.
- result_image: what came back, measured and given a thumbnail, stored as the
  two files a version names.
"""
from __future__ import annotations

import io

from PIL import Image as Pil
from PIL import ImageOps

from app.core.config import Config
from app.core.db import Store
from app.models import files
from app.models.photos import Image as VersionImage
from app.models.photos import sniff
from app.providers.base import Image

# The services work at about 1-2 megapixels and charge (or refuse) by size,
# so a 12 MP phone photo gains nothing but upload time.
SERVICE_EDGE = 2048
SERVICE_BYTES = 8 * 1024 * 1024
# The same as the page's PhotoImages.thumbEdge.
THUMB_EDGE = 480
JPEG_QUALITY = 90
EXTENSIONS = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp", "image/gif": ".gif"}


class ImageError(Exception):
    """An image Pillow could not read. The message is shown as it is."""


def _open(data: bytes) -> Pil.Image:
    try:
        image = Pil.open(io.BytesIO(data))
        image.load()
    except (OSError, ValueError, Pil.DecompressionBombError) as error:
        raise ImageError(f"could not read the image: {error}") from None
    return image


def _jpeg(image: Pil.Image, quality: int = JPEG_QUALITY) -> bytes:
    if image.mode not in ("RGB", "L"):
        # Transparency becomes white, which is what a JPEG of a cutout looks
        # like anywhere else.
        background = Pil.new("RGB", image.size, (255, 255, 255))
        rgba = image.convert("RGBA")
        background.paste(rgba, mask=rgba.getchannel("A"))
        image = background
    out = io.BytesIO()
    image.save(out, "JPEG", quality=quality, optimize=True)
    return out.getvalue()


def for_service(data: bytes) -> Image:
    """The photo to send: upright, and no bigger than the services want."""
    kind = sniff(data[:16])
    if kind is None:
        raise ImageError("not a supported image")
    image = _open(data)
    # 274 is EXIF Orientation; 1 (or none) means already upright.
    turned = image.getexif().get(274, 1) != 1
    upright = ImageOps.exif_transpose(image)
    too_big = max(upright.size) > SERVICE_EDGE or len(data) > SERVICE_BYTES
    if kind == "image/gif":
        # Not every service takes a GIF; its first frame as a PNG they all do.
        out = io.BytesIO()
        if too_big:
            upright.thumbnail((SERVICE_EDGE, SERVICE_EDGE), Pil.Resampling.LANCZOS)
        upright.convert("RGBA").save(out, "PNG")
        return Image(out.getvalue(), "image/png")
    if not turned and not too_big:
        return Image(data, kind)
    if too_big:
        upright.thumbnail((SERVICE_EDGE, SERVICE_EDGE), Pil.Resampling.LANCZOS)
    if kind == "image/png" and upright.mode in ("RGBA", "LA", "P") and not too_big:
        out = io.BytesIO()
        upright.save(out, "PNG")
        return Image(out.getvalue(), "image/png")
    return Image(_jpeg(upright), "image/jpeg")


def size_of(data: bytes) -> tuple[int, int]:
    return _open(data).size


def thumbnail(data: bytes) -> bytes:
    image = ImageOps.exif_transpose(_open(data))
    image.thumbnail((THUMB_EDGE, THUMB_EDGE), Pil.Resampling.LANCZOS)
    return _jpeg(image, 85)


def result_image(store: Store, cfg: Config, user_id: int, name: str, result: Image) -> VersionImage:
    """Store an AI result and its thumbnail as photo files, ready for a version
    to take. name is the download name without its extension."""
    kind = sniff(result.data[:16])
    if kind is None:
        raise ImageError("the service sent back something that is not an image")
    width, height = size_of(result.data)
    thumb = thumbnail(result.data)
    full = files.save_bytes(store, cfg, user_id, name + EXTENSIONS.get(kind, ""), kind, result.data, files.PURPOSE_PHOTO)
    try:
        small = files.save_bytes(store, cfg, user_id, "thumb-" + name + ".jpg", "image/jpeg", thumb, files.PURPOSE_PHOTO)
    except Exception:
        files.delete_file(store, full.id, user_id)
        raise
    return VersionImage(full.id, small.id, width, height)
