"""Background removal: the cutout models, which of them a person can run, and
that a transparent result stays a transparent PNG."""
from __future__ import annotations

import io
import json
from unittest import mock

from PIL import Image as Pil

from app.models import ai_keys, files
from app.models.images import result_image
from app.providers import BY_ID, fal, http, photocraft, replicate
from app.providers import run as ai_run
from app.providers.base import Image, ProviderError
from app.tests.route_support import RoutesTestCase


def rgba_png() -> bytes:
    out = io.BytesIO()
    Pil.new("RGBA", (8, 8), (255, 0, 0, 0)).save(out, "PNG")
    return out.getvalue()


def reply(body: object) -> http.Reply:
    return http.Reply(200, {}, json.dumps(body).encode())


class CutoutTest(RoutesTestCase):
    def put_key(self, provider: str, user_id: int | None = None) -> None:
        slot = ai_keys.user_slot(user_id, provider) if user_id else ai_keys.server_slot(provider)
        ai_keys.put_key(self.store, self.cfg.secret_key, slot, provider, user_id, "test-key-12345", self.owner.id, True)

    def installed(self, yes: bool):  # noqa: ANN201
        return mock.patch.object(photocraft, "cli_path", return_value="/bin/photocraft-cli" if yes else None)

    def test_check_request_accepts_a_cutout_model(self) -> None:
        with self.installed(True):
            for provider, model in (("fal", "fal-ai/birefnet"), ("replicate", "851-labs/background-remover"), ("photocraft", "remove-background")):
                with self.subTest(provider):
                    found, chosen, prompt = ai_run.check_request(self.store, provider, model, "", 1, 1)
                    self.assertEqual((found.id, chosen.id, prompt), (provider, model, ""))
                    self.assertFalse(chosen.prompt)

    def test_check_request_still_refuses_an_unknown_model(self) -> None:
        with self.assertRaises(ai_run.EditError):
            ai_run.check_request(self.store, "fal", "fal-ai/nothing", "", 1, 1)

    def test_choices_are_best_first_and_only_what_can_run(self) -> None:
        with self.installed(False):
            self.assertEqual(ai_run.cutout_choices(self.store, self.user.id), [])
        with self.installed(True):
            self.assertEqual([(p.id, m.id) for p, m in ai_run.cutout_choices(self.store, self.user.id)], [("photocraft", "remove-background")])
            self.put_key("replicate")
            self.put_key("fal", self.user.id)
            self.assertEqual([p.id for p, _ in ai_run.cutout_choices(self.store, self.user.id)], ["fal", "replicate", "photocraft"])
            # Someone else's own key is no use to this person, and the server has none for fal.
            self.assertEqual([p.id for p, _ in ai_run.cutout_choices(self.store, self.admin.id)], ["replicate", "photocraft"])

    def test_an_alpha_png_stays_a_png_with_alpha(self) -> None:
        stored = result_image(self.store, self.cfg, self.user.id, "cutout", Image(rgba_png(), "image/png"))
        record = files.get_file(self.store, stored.file_id)
        self.assertIsNotNone(record)
        self.assertEqual(record.type, "image/png")
        self.assertEqual(Pil.open(io.BytesIO(files.read_bytes(self.cfg, record))).mode, "RGBA")


class OutputShapeTest(RoutesTestCase):
    def test_fal_reads_a_single_image_and_a_list(self) -> None:
        self.assertEqual(fal.result_url({"image": {"url": "https://x/a.png"}}), "https://x/a.png")
        self.assertEqual(fal.result_url({"images": [{"url": "https://x/b.png"}]}), "https://x/b.png")
        self.assertEqual(fal.result_url({}), "")

    def test_replicate_reads_a_string_and_a_list(self) -> None:
        self.assertEqual(replicate.output_url("https://x/a.png"), "https://x/a.png")
        self.assertEqual(replicate.output_url(["https://x/b.png"]), "https://x/b.png")
        self.assertEqual(replicate.output_url(None), "")

    def test_fal_edit_sends_only_the_photo_and_follows_image(self) -> None:
        model = BY_ID["fal"].cutout_models[0]
        sent: dict = {}

        def post(url: str, payload: dict, headers: dict, timeout: float) -> http.Reply:
            sent.update(url=url, payload=payload)
            return reply({"image": {"url": "https://x/a.png"}})

        done = Image(b"x", "image/png")
        with mock.patch.object(http, "post_json", post), mock.patch.object(fal, "fetch_result", return_value=done) as fetched:
            self.assertIs(BY_ID["fal"].edit("k", model, "", [Image(b"p", "image/png")]), done)
        fetched.assert_called_once_with("https://x/a.png", "fal")
        self.assertEqual(list(sent["payload"]), ["image_url"])
        self.assertTrue(sent["url"].endswith("/fal-ai/birefnet"))

    def test_fal_edit_with_no_picture_fails(self) -> None:
        model = BY_ID["fal"].cutout_models[0]
        with mock.patch.object(http, "post_json", return_value=reply({})):
            with self.assertRaises(ProviderError):
                BY_ID["fal"].edit("k", model, "", [Image(b"p", "image/png")])

    def test_openai_and_gemini_cut_out_with_their_own_words(self) -> None:
        for provider, model in (("gemini", "gemini-3.1-flash-image"),):
            with self.subTest(provider):
                _, chosen, prompt = ai_run.check_request(self.store, provider, model, "", 1, 1, cutout=True)
                self.assertTrue(chosen.background)
                self.assertEqual(prompt, chosen.fixed_prompt)
                # The same id as a plain edit is still the edit model, which needs words.
                _, plain, _ = ai_run.check_request(self.store, provider, model, "warmer", 1, 1)
                self.assertFalse(plain.background)

    def test_gemini_joins_the_choices_and_openai_never_does(self) -> None:
        with mock.patch.object(photocraft, "cli_path", return_value=None):
            ai_keys.put_key(self.store, self.cfg.secret_key, ai_keys.server_slot("gemini"), "gemini", None, "test-key-12345", self.owner.id, True)
            slot = ai_keys.user_slot(self.user.id, "openai")
            ai_keys.put_key(self.store, self.cfg.secret_key, slot, "openai", self.user.id, "test-key-12345", self.owner.id, True)
            self.assertEqual([p.id for p, _ in ai_run.cutout_choices(self.store, self.user.id)], ["gemini"])

    def test_green_is_keyed_out_and_the_person_kept(self) -> None:
        from app.models import compose
        picture = Pil.new("RGB", (40, 40), (0, 255, 0))
        picture.paste((200, 150, 120), (10, 5, 30, 35))  # a skin-coloured person
        out = io.BytesIO()
        picture.save(out, "PNG")
        cut = Pil.open(io.BytesIO(compose.key_out(Image(out.getvalue(), "image/png")).data))
        self.assertEqual((cut.mode, cut.size), ("RGBA", (20, 30)))  # cropped to the person
        self.assertEqual(cut.getpixel((10, 15)), (200, 150, 120, 255))
        with self.assertRaises(ProviderError):
            compose.key_out(Image(rgba_png_green(), "image/png"))


def rgba_png_green() -> bytes:
    out = io.BytesIO()
    Pil.new("RGB", (8, 8), (0, 255, 0)).save(out, "PNG")
    return out.getvalue()
