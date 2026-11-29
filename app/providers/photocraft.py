"""PhotoCraft, on this machine: exact, non-AI fixes run by photocraft-cli. No
key, nothing leaves the server, and it never counts against an allowance.

Each "model" is a recipe: one or more engine commands (photocraft-cli
commands lists them). The prompt is not used. The provider is offered only
where the CLI is installed, so the Docker image simply goes without it.
"""
from __future__ import annotations

import shutil
import subprocess
import tempfile
from pathlib import Path

from app.providers.base import Image, Model, Provider, ProviderError, image_from

CLI = "photocraft-cli"
TIMEOUT_SECONDS = 120
EXTENSIONS = {"image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp", "image/gif": ".png"}

# Recipe id -> the engine commands, run in order.
RECIPES: dict[str, list[str]] = {
    "auto-tone": ["image.autoTone"],
    "auto-color": ["image.autoColor"],
    "auto-contrast": ["image.autoContrast"],
    "sharpen": ["filter.sharpen.sharpen"],
    "black-white": ["image.adjustments.desaturate"],
    "remove-background": ["layer.removeBackground"],
}
# These keep transparency, so they are saved as PNG whatever came in.
TRANSPARENT = {"remove-background"}


def cli_path() -> str | None:
    return shutil.which(CLI) or (f"/usr/local/bin/{CLI}" if Path(f"/usr/local/bin/{CLI}").exists() else None)


class PhotoCraft(Provider):
    # Its recipes come from the installed program, not a list online.
    can_discover = False

    def available(self) -> bool:
        return cli_path() is not None

    def check(self, key: str) -> None:
        if not self.available():
            raise ProviderError("PhotoCraft is not installed on this server")

    def edit(self, key: str, model: Model, prompt: str, images: list[Image]) -> Image:
        cli = cli_path()
        if cli is None:
            raise ProviderError("PhotoCraft is not installed on this server")
        source = images[0]
        out_extension = ".png" if model.id in TRANSPARENT or source.type in ("image/png", "image/gif") else ".jpg"
        with tempfile.TemporaryDirectory(prefix="photocraft-") as folder:
            given = Path(folder) / ("in" + EXTENSIONS.get(source.type, ".png"))
            given.write_bytes(source.data)
            made = Path(folder) / ("out" + out_extension)
            command = [cli, "run", str(given)]
            for step in RECIPES[model.id]:
                command += ["--cmd", step]
            command += ["--out", str(made)]
            if out_extension == ".jpg":
                command += ["--quality", "92"]
            try:
                finished = subprocess.run(command, capture_output=True, timeout=TIMEOUT_SECONDS, cwd=folder)  # noqa: S603 -- fixed arguments
            except subprocess.TimeoutExpired as error:
                raise ProviderError("PhotoCraft took too long") from error
            if finished.returncode != 0 or not made.exists():
                detail = (finished.stderr or finished.stdout).decode("utf-8", "replace").strip()[-300:]
                raise ProviderError("PhotoCraft could not do that" + (f": {detail}" if detail else ""))
            return image_from(made.read_bytes())


PROVIDER = PhotoCraft(
    id="photocraft",
    label="PhotoCraft (on this server)",
    sends_to="nobody: it runs here",
    needs_key=False,
    models=[
        Model("auto-tone", "Auto tone", prompt=False, description="Fixes dull or dark photos."),
        Model("auto-color", "Auto color", prompt=False, description="Removes a color cast."),
        Model("auto-contrast", "Auto contrast", prompt=False),
        Model("sharpen", "Sharpen", prompt=False),
        Model("black-white", "Black and white", prompt=False),
        Model("remove-background", "Remove background", prompt=False, description="Rough; best on plain backgrounds."),
    ],
    # The free rough fallback, also listed above.
    cutout_models=[
        Model("remove-background", "Remove background", prompt=False, description="Rough; best on plain backgrounds."),
    ],
)
