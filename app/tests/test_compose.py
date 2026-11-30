"""Adding a person: the guide image and prompts (app/models/compose.py), and
edit jobs that carry other photos and a box (mode insert, blend, cutout)."""
from __future__ import annotations

import io
import unittest
from datetime import datetime, timezone
from unittest import mock

from PIL import Image as Pil

from app.models import ai_keys, compose, edits, photos
from app.models.images import result_image
from app.providers.base import Image
from app.tests.route_support import RoutesTestCase

BOX = {"x": 0.7, "y": 0.2, "w": 0.2, "h": 0.6}


def jpeg(width: int = 200, height: int = 100) -> bytes:
    out = io.BytesIO()
    Pil.new("RGB", (width, height), (40, 160, 60)).save(out, "JPEG")
    return out.getvalue()


class ComposeTest(unittest.TestCase):
    def test_guide_outlines_the_box_in_red_and_keeps_the_size(self) -> None:
        guide = compose.guide_image(Image(jpeg(), "image/jpeg"), BOX)
        picture = Pil.open(io.BytesIO(guide.data)).convert("RGB")
        self.assertEqual(picture.size, (200, 100))
        red, green, _ = picture.getpixel((141, 50))  # on the left edge of the box
        self.assertGreater(red, 200)
        self.assertLess(green, 80)
        self.assertEqual(picture.getpixel((160, 50))[1] > 120, True)  # inside stays the photo
        self.assertEqual(picture.getpixel((20, 50))[1] > 120, True)  # outside too

    def test_box_in_words(self) -> None:
        self.assertTrue(compose.box_words(BOX).startswith("on the right, in the middle row, standing full height"))
        self.assertTrue(compose.box_words({"x": 0.0, "y": 0.1, "w": 0.2, "h": 0.2}).startswith("on the left, at the back, small"))
        self.assertIn("in the middle", compose.box_words({"x": 0.4, "y": 0.5, "w": 0.2, "h": 0.45}))

    def test_plan_sends_the_guide_only_when_the_model_takes_it(self) -> None:
        prompt, guide = compose.plan("insert", "next to Grandma", BOX, 1, 6)
        self.assertTrue(guide)
        self.assertIn("image 3", prompt)
        self.assertTrue(prompt.endswith("Also: next to Grandma"))
        prompt, guide = compose.plan("insert", "", BOX, 1, 2)
        self.assertFalse(guide)
        self.assertIn("on the right", prompt)
        self.assertNotIn("image 3", prompt)
        prompt, guide = compose.plan("blend", "", BOX, 0, 3)
        self.assertTrue(guide)
        self.assertIn("image 2", prompt)
        self.assertEqual(compose.plan("", "warmer", None, 0, 6), ("warmer", False))
        self.assertIn("not a replacement", compose.plan("insert", "", BOX, 1, 6)[0])
        self.assertEqual(compose.plan("cutout", "", None, 0, 1), ("", False))


    def test_insert_is_told_the_headcount_when_known(self) -> None:
        prompt, _ = compose.plan("insert", "", BOX, 1, 6, people=4)
        self.assertIn("Image 1 has 4 people; the result must have 5 people", prompt)
        prompt, _ = compose.plan("insert", "", BOX, 1, 6, people=1)
        self.assertIn("Image 1 has 1 person; the result must have 2 people", prompt)
        self.assertNotIn("the result must have", compose.plan("insert", "", BOX, 1, 6)[0])
        self.assertNotIn("the result must have", compose.plan("swap", "", BOX, 1, 6, people=4)[0])


class JobRecordTest(unittest.TestCase):
    def test_an_old_record_loads_as_a_plain_edit(self) -> None:
        job = edits.Job("j", 1, "p", "v", "gemini", "m", "warmer", 1, datetime.now(timezone.utc))
        record = job.to_record()
        for key in ("mode", "inputs", "box"):
            record.pop(key)
        old = edits.Job.from_record(record)
        self.assertEqual((old.mode, old.inputs, old.box), ("", [], None))

    def test_inputs_and_box_round_trip(self) -> None:
        job = edits.Job("j", 1, "p", "v", "gemini", "m", "", 1, datetime.now(timezone.utc),
                        mode="insert", inputs=[{"photo_id": "q", "version_id": "w"}], box=dict(BOX))
        back = edits.Job.from_record(job.to_record())
        self.assertEqual((back.mode, back.inputs, back.box), ("insert", [{"photo_id": "q", "version_id": "w"}], BOX))


class InsertRouteTest(RoutesTestCase):
    def setUp(self) -> None:
        super().setUp()
        # The queue would call Gemini for real; these tests only check what is asked.
        patcher = mock.patch.object(self.app.state.edits, "submit")
        patcher.start()
        self.addCleanup(patcher.stop)
        ai_keys.put_key(self.store, self.cfg.secret_key, ai_keys.server_slot("gemini"), "gemini", None, "test-key-12345", self.owner.id, True)
        self.group = self.photo("Group")
        self.person = self.photo("Aunt May")

    def photo(self, title: str) -> photos.Photo:
        image = result_image(self.store, self.cfg, self.owner.id, title, Image(jpeg(), "image/jpeg"))
        return photos.create_photo(self.store, self.cfg, self.owner.id, title, image)

    def start(self, **fields: object) -> tuple[int, dict]:
        body = {"version_id": self.group.current, "provider": "gemini", "model": "gemini-3.1-flash-image", **fields}
        return self.call("POST", f"/api/photos/{self.group.id}/edits", key=self.admin_key, body=body)

    def person_ref(self) -> dict:
        return {"photo_id": self.person.id, "version_id": self.person.current}

    def test_insert_queues_with_inputs_and_box_and_needs_no_words(self) -> None:
        status, job = self.start(mode="insert", inputs=[self.person_ref()], box=BOX)
        self.assertEqual(status, 201, job)
        self.assertEqual((job["mode"], job["inputs"], job["box"], job["prompt"]), ("insert", [self.person_ref()], BOX, ""))

    def test_insert_needs_a_person_and_a_box(self) -> None:
        self.assertEqual(self.start(mode="insert", box=BOX)[0], 400)
        self.assertEqual(self.start(mode="insert", inputs=[self.person_ref()])[0], 400)

    def test_a_plain_edit_still_needs_words(self) -> None:
        self.assertEqual(self.start(prompt="")[0], 400)

    def test_someone_elses_photo_cannot_be_an_input(self) -> None:
        theirs = photos.create_photo(
            self.store, self.cfg, self.user.id, "Theirs", result_image(self.store, self.cfg, self.user.id, "t", Image(jpeg(), "image/jpeg")),
        )
        status, _ = self.start(mode="insert", inputs=[{"photo_id": theirs.id, "version_id": theirs.current}], box=BOX)
        self.assertEqual(status, 404)

    def test_a_one_photo_model_is_refused_for_insert(self) -> None:
        ai_keys.put_key(self.store, self.cfg.secret_key, ai_keys.server_slot("fal"), "fal", None, "test-key-12345", self.owner.id, True)
        status, reply = self.call("POST", f"/api/photos/{self.group.id}/edits", key=self.admin_key, body={
            "version_id": self.group.current, "provider": "fal", "model": "fal-ai/flux-pro/kontext",
            "mode": "insert", "inputs": [self.person_ref()], "box": BOX,
        })
        self.assertEqual(status, 400, reply)

    def test_a_place_version_records_what_went_where(self) -> None:
        image = result_image(self.store, self.cfg, self.owner.id, "placed", Image(jpeg(), "image/jpeg"))
        status, reply = self.call("POST", f"/api/photos/{self.group.id}/versions", key=self.admin_key, body={
            "parent_id": self.group.current, "op": "place", "file_id": image.file_id, "thumb_id": image.thumb_id,
            "width": 200, "height": 100, "place": {"inputs": [self.person_ref()], "box": BOX},
        })
        self.assertEqual(status, 201, reply)
        made = next(each for each in reply["versions"] if each["id"] == reply["version_id"])
        self.assertEqual((made["op"], made["place"]["box"]), ("place", BOX))
