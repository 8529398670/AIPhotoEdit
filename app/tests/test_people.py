"""People: grouping faces into people and what the user says about them
(app/models/people.py), and the People routes (app/routes/people.py). Faces are
synthetic unit vectors, so no face model is loaded."""
from __future__ import annotations

import io
import unittest

import numpy as np
from PIL import Image as Pil

from app.core.db import BUCKET_FACE_SCANS, BUCKET_PEOPLE
from app.models import people, photos
from app.models.images import result_image
from app.providers.base import Image
from app.tests.route_support import RoutesTestCase

DIM = 512
BOX = {"x": 0.1, "y": 0.1, "w": 0.2, "h": 0.3}


def unit(vector: np.ndarray) -> np.ndarray:
    return (vector / np.linalg.norm(vector)).astype(np.float32)


def bases(count: int, seed: int = 7) -> list[np.ndarray]:
    """One random unit vector per synthetic person; strangers sit near 0 cosine."""
    rng = np.random.default_rng(seed)
    return [unit(rng.normal(size=DIM)) for _ in range(count)]


class Noise:
    """Faces of a synthetic person: their base plus a little noise (cosine about 0.85 to it)."""

    def __init__(self, seed: int = 1) -> None:
        self.rng = np.random.default_rng(seed)

    def face(self, base: np.ndarray, quality: float = 0.5) -> dict:
        noise = unit(self.rng.normal(size=DIM)) * 0.6
        return {
            "box": dict(BOX), "landmarks": [[0, 0]] * 5, "score": 0.9, "quality": quality,
            "embedding": unit(base + noise), "crop": b"jpegbytes", "smile": 0.8,
        }


def jpeg() -> bytes:
    out = io.BytesIO()
    Pil.new("RGB", (60, 40), (40, 160, 60)).save(out, "JPEG")
    return out.getvalue()


class PeopleCase(RoutesTestCase):
    """A real store, an owner and a second user, and helpers that add scanned photos."""

    def setUp(self) -> None:
        super().setUp()
        self.noise = Noise()
        self.anna, self.ben, self.cara = bases(3)
        self.n = 0

    def photo(self, user_id: int | None = None, title: str = "Photo") -> photos.Photo:
        user_id = user_id or self.owner.id
        image = result_image(self.store, self.cfg, user_id, title, Image(jpeg(), "image/jpeg"))
        return photos.create_photo(self.store, self.cfg, user_id, title, image)

    def scan(self, who: list[tuple[np.ndarray, float]], user_id: int | None = None, photo: photos.Photo | None = None) -> tuple[photos.Photo, list[people.FaceRecord]]:
        """Adds a photo with one face per (base, quality) and groups them."""
        user_id = user_id or self.owner.id
        photo = photo or self.photo(user_id)
        found = [self.noise.face(base, quality) for base, quality in who]
        return photo, people.add_faces(self.store, user_id, photo.id, photo.versions[0].id, found)

    def one(self, base: np.ndarray, quality: float = 0.5, user_id: int | None = None) -> people.FaceRecord:
        return self.scan([(base, quality)], user_id)[1][0]

    def person_count(self, user_id: int | None = None) -> int:
        return len(people.people_of_user(self.store, user_id or self.owner.id))


class GroupingTest(PeopleCase):
    def test_same_person_across_photos_is_one_person_and_others_separate(self) -> None:
        a1, a2, a3 = (self.one(self.anna) for _ in range(3))
        b1, b2 = self.one(self.ben), self.one(self.ben)
        self.assertEqual(len({a1.person_id, a2.person_id, a3.person_id}), 1)
        self.assertEqual(b1.person_id, b2.person_id)
        self.assertNotEqual(a1.person_id, b1.person_id)
        self.assertEqual(self.person_count(), 2)

    def test_two_faces_in_one_photo_never_join_the_same_person(self) -> None:
        self.one(self.anna)
        _, faces = self.scan([(self.anna, 0.5), (self.anna, 0.5)])
        self.assertNotEqual(faces[0].person_id, faces[1].person_id)
        self.assertEqual(self.person_count(), 2)

    def test_a_users_faces_never_group_with_anothers(self) -> None:
        mine = self.one(self.anna)
        theirs = self.one(self.anna, user_id=self.user.id)
        self.assertNotEqual(mine.person_id, theirs.person_id)
        self.assertEqual(self.person_count(), 1)
        self.assertEqual(self.person_count(self.user.id), 1)
        self.assertEqual(len(people.faces_of_user(self.store, self.user.id)), 1)

    def test_a_rescan_replaces_the_photos_unpinned_faces(self) -> None:
        photo, first = self.scan([(self.anna, 0.5)])
        self.scan([(self.anna, 0.5)], photo=photo)
        self.assertEqual(len(people.faces_of_photo(self.store, photo.id)), 1)
        self.assertNotEqual(people.faces_of_photo(self.store, photo.id)[0].id, first[0].id)
        self.assertEqual(self.person_count(), 1)


class CorrectionsTest(PeopleCase):
    def test_move_face_pins_it_and_remembers_the_old_person(self) -> None:
        a1, a2 = self.one(self.anna), self.one(self.anna)
        b = self.one(self.ben)
        moved = people.move_face(self.store, self.owner.id, a2.id, b.person_id)
        self.assertEqual(moved.person_id, b.person_id)
        self.assertTrue(moved.pinned)
        self.assertEqual(moved.not_people, [a1.person_id])
        self.assertEqual(people.get_face(self.store, a2.id).person_id, b.person_id)

    def test_regroup_does_not_undo_a_move(self) -> None:
        a1, a2 = self.one(self.anna), self.one(self.anna)
        b = self.one(self.ben)
        people.move_face(self.store, self.owner.id, a2.id, b.person_id)
        people.regroup(self.store, self.owner.id)
        self.assertEqual(people.get_face(self.store, a2.id).person_id, b.person_id)
        # The pinned face counts towards its person, so a loose look-alike may join it.
        self.assertEqual(people.get_face(self.store, a1.id).person_id, b.person_id)

    def test_regroup_does_not_merge_a_pinned_face_back(self) -> None:
        a1, a2 = self.one(self.anna), self.one(self.anna)
        split = people.split_face(self.store, self.owner.id, a2.id)
        people.regroup(self.store, self.owner.id)
        after = people.get_face(self.store, a2.id)
        self.assertEqual(after.person_id, split.person_id)
        self.assertNotIn(after.person_id, after.not_people)
        # The old, unpinned group started again and its loose face joined the pinned one.
        self.assertEqual(people.get_face(self.store, a1.id).person_id, split.person_id)
        self.assertEqual(self.person_count(), 1)

    def test_regroup_groups_loose_faces_again(self) -> None:
        a1, a2, b = self.one(self.anna), self.one(self.anna), self.one(self.ben)
        self.assertEqual(people.regroup(self.store, self.owner.id), 2)
        self.assertEqual(people.get_face(self.store, a1.id).person_id, people.get_face(self.store, a2.id).person_id)
        self.assertNotEqual(people.get_face(self.store, a1.id).person_id, people.get_face(self.store, b.id).person_id)

    def test_move_refuses_a_person_already_in_that_photo(self) -> None:
        photo, (a, b) = self.scan([(self.anna, 0.5), (self.ben, 0.5)])
        with self.assertRaises(people.PeopleError):
            people.move_face(self.store, self.owner.id, a.id, b.person_id)

    def test_split_face_makes_a_new_unnamed_person(self) -> None:
        a1, a2 = self.one(self.anna), self.one(self.anna)
        split = people.split_face(self.store, self.owner.id, a2.id)
        self.assertNotEqual(split.person_id, a1.person_id)
        self.assertTrue(split.pinned)
        self.assertIn(a1.person_id, split.not_people)
        self.assertEqual(people.get_person(self.store, split.person_id).name, "")

    def test_merge_moves_faces_keeps_name_and_description_and_deletes_the_other(self) -> None:
        a, b = self.one(self.anna), self.one(self.ben)
        keep = people.rename(self.store, self.owner.id, a.person_id, "Anna")
        people.describe(self.store, self.owner.id, a.person_id, "red hair")
        people.rename(self.store, self.owner.id, b.person_id, "Ben")
        merged = people.merge(self.store, self.owner.id, keep.id, b.person_id)
        self.assertEqual((merged.name, merged.description), ("Anna", "red hair"))
        self.assertIsNone(people.get_person(self.store, b.person_id))
        self.assertEqual(people.get_face(self.store, b.id).person_id, keep.id)
        self.assertFalse(people.get_face(self.store, b.id).ignored)

    def test_merge_takes_the_others_name_when_keep_has_none(self) -> None:
        a, b = self.one(self.anna), self.one(self.ben)
        people.rename(self.store, self.owner.id, b.person_id, "Ben")
        self.assertEqual(people.merge(self.store, self.owner.id, a.person_id, b.person_id).name, "Ben")

    def test_merge_marks_a_second_face_in_the_same_photo_ignored(self) -> None:
        photo, (a, b) = self.scan([(self.anna, 0.5), (self.ben, 0.5)])
        people.merge(self.store, self.owner.id, a.person_id, b.person_id)
        self.assertTrue(people.get_face(self.store, b.id).ignored)
        self.assertFalse(people.get_face(self.store, a.id).ignored)
        self.assertEqual(people.get_face(self.store, b.id).person_id, a.person_id)

    def test_merge_refuses_the_same_person_and_someone_elses(self) -> None:
        a, theirs = self.one(self.anna), self.one(self.anna, user_id=self.user.id)
        with self.assertRaises(people.PeopleError):
            people.merge(self.store, self.owner.id, a.person_id, a.person_id)
        with self.assertRaises(people.NoSuchPersonError):
            people.merge(self.store, self.owner.id, a.person_id, theirs.person_id)

    def test_ignored_faces_are_left_out_of_who_is(self) -> None:
        a = self.one(self.anna)
        people.ignore_face(self.store, self.owner.id, a.id)
        self.assertEqual(people.who_is(self.store, self.owner.id, a.embedding)[0], "")


class EmptyPeopleTest(PeopleCase):
    def test_unnamed_people_with_no_faces_are_removed(self) -> None:
        a1, a2 = self.one(self.anna), self.one(self.anna)
        b = self.one(self.ben)
        people.move_face(self.store, self.owner.id, b.id, a1.person_id)
        self.assertIsNone(people.get_person(self.store, b.person_id))
        self.assertEqual(self.person_count(), 1)

    def test_named_people_with_no_faces_stay(self) -> None:
        a, b = self.one(self.anna), self.one(self.ben)
        people.rename(self.store, self.owner.id, b.person_id, "Ben")
        people.move_face(self.store, self.owner.id, b.id, a.person_id)
        self.assertIsNotNone(people.get_person(self.store, b.person_id))
        self.assertEqual(self.person_count(), 2)

    def test_forget_photo_removes_faces_scan_and_empty_people(self) -> None:
        photo, (a,) = self.scan([(self.anna, 0.5)])
        self.assertEqual(people.scanned(self.store, photo.id), photo.versions[0].id)
        people.forget_photo(self.store, photo.id)
        self.assertEqual(people.faces_of_photo(self.store, photo.id), [])
        self.assertEqual(people.scanned(self.store, photo.id), "")
        self.assertIsNone(self.store.get(BUCKET_FACE_SCANS, photo.id))
        self.assertIsNone(self.store.get(BUCKET_PEOPLE, a.person_id))

    def test_forget_photo_keeps_a_named_person(self) -> None:
        photo, (a,) = self.scan([(self.anna, 0.5)])
        people.rename(self.store, self.owner.id, a.person_id, "Anna")
        people.forget_photo(self.store, photo.id)
        self.assertIsNotNone(people.get_person(self.store, a.person_id))


class RefsTest(PeopleCase):
    def faces_of(self, qualities: list[float]) -> tuple[people.Person, list[people.FaceRecord]]:
        faces = [self.one(self.anna, quality) for quality in qualities]
        return people.get_person(self.store, faces[0].person_id), faces

    def test_best_quality_first_one_per_photo_at_most_refs_max(self) -> None:
        person, faces = self.faces_of([0.1, 0.9, 0.5, 0.8, 0.3, 0.7, 0.6])
        refs = people.refs_of(person, faces)
        self.assertEqual(len(refs), people.REFS_MAX)
        self.assertEqual([face.quality for face in refs], [0.9, 0.8, 0.7, 0.6, 0.5])
        self.assertEqual(len({face.photo_id for face in refs}), len(refs))

    def test_picked_refs_come_first(self) -> None:
        person, faces = self.faces_of([0.1, 0.9, 0.5])
        person = people.set_refs(self.store, self.owner.id, person.id, [faces[0].id])
        refs = people.refs_of(person, faces)
        self.assertEqual(refs[0].id, faces[0].id)
        self.assertEqual([face.quality for face in refs], [0.1, 0.9, 0.5])

    def test_only_one_face_per_photo(self) -> None:
        photo, (a, b) = self.scan([(self.anna, 0.9), (self.anna, 0.8)])
        person = people.Person(id="x", user_id=self.owner.id)
        self.assertEqual(len(people.refs_of(person, [a, b])), 1)

    def test_set_refs_limits(self) -> None:
        person, faces = self.faces_of([0.5, 0.5])
        other = self.one(self.ben)
        with self.assertRaises(people.PeopleError):
            people.set_refs(self.store, self.owner.id, person.id, [other.id])
        with self.assertRaises(people.PeopleError):
            people.set_refs(self.store, self.owner.id, person.id, [faces[0].id] * (people.REFS_MAX + 1))


class LikenessTest(PeopleCase):
    def test_who_is_and_likeness_for_the_same_person_and_a_stranger(self) -> None:
        a1, a2 = self.one(self.anna), self.one(self.anna)
        b = self.one(self.ben)
        same = self.noise.face(self.anna)["embedding"]
        stranger = self.noise.face(self.cara)["embedding"]
        who, score = people.who_is(self.store, self.owner.id, same)
        self.assertEqual(who, a1.person_id)
        self.assertGreater(score, 0.7)
        self.assertGreater(people.likeness(self.store, a1.person_id, same), 0.7)
        self.assertEqual(people.who_is(self.store, self.owner.id, stranger)[0], "")
        self.assertLess(people.who_is(self.store, self.owner.id, stranger)[1], people.MATCH)
        self.assertLess(people.likeness(self.store, a1.person_id, stranger), 0.3)
        self.assertEqual(people.who_is(self.store, self.user.id, same), ("", 0.0))
        self.assertEqual(people.likeness(self.store, "nobody", same), 0.0)


class PeopleRoutesTest(PeopleCase):
    def get(self, path: str, key: str = "") -> tuple[int, dict]:
        return self.call("GET", path, key=key or self.admin_key)

    def post(self, path: str, body: dict | None = None, key: str = "") -> tuple[int, dict]:
        return self.call("POST", path, key=key or self.admin_key, body=body or {})

    def setUp(self) -> None:
        super().setUp()
        # Anna in three photos, Ben in one, Cara in one: Anna is a suggestion,
        # Ben and Cara are single faces.
        self.anna_faces = [self.one(self.anna, 0.4 + 0.1 * i) for i in range(3)]
        self.ben_face = self.one(self.ben)
        self.cara_face = self.one(self.cara)

    def test_list_reports_the_queue_is_off_and_lists_suggestions_and_others(self) -> None:
        status, reply = self.get("/api/people")
        self.assertEqual(status, 200, reply)
        self.assertFalse(reply["on"])
        self.assertEqual(reply["waiting"], 0)
        self.assertEqual([row["id"] for row in reply["people"]], [self.anna_faces[0].person_id])
        self.assertEqual(reply["people"][0]["faces"], 3)
        self.assertEqual(reply["others"], 2)

    def test_named_people_are_listed_a_to_z_before_suggestions(self) -> None:
        people.rename(self.store, self.owner.id, self.ben_face.person_id, "Ben")
        people.rename(self.store, self.owner.id, self.cara_face.person_id, "adam")
        status, reply = self.get("/api/people")
        self.assertEqual([row["name"] for row in reply["people"]], ["adam", "Ben", ""])
        self.assertEqual(reply["others"], 0)

    def test_a_hidden_suggestion_counts_as_others(self) -> None:
        people.set_hidden(self.store, self.owner.id, self.anna_faces[0].person_id, True)
        _, reply = self.get("/api/people")
        self.assertEqual(reply["people"], [])
        self.assertEqual(reply["others"], 5)

    def test_get_person_lists_faces_best_first(self) -> None:
        status, reply = self.get(f"/api/people/{self.anna_faces[0].person_id}")
        self.assertEqual(status, 200, reply)
        self.assertEqual(reply["person"]["faces"], 3)
        self.assertEqual(reply["person"]["cover"], reply["faces"][0]["id"])
        self.assertEqual([face["quality"] for face in reply["faces"]], sorted((f.quality for f in self.anna_faces), reverse=True))

    def test_someone_elses_person_is_not_found(self) -> None:
        theirs = self.one(self.anna, user_id=self.user.id)
        self.assertEqual(self.get(f"/api/people/{theirs.person_id}")[0], 404)
        self.assertEqual(self.get("/api/people/nobody")[0], 404)
        self.assertEqual(self.post(f"/api/people/{theirs.person_id}", {"name": "Mine now"})[0], 404)
        self.assertEqual(people.get_person(self.store, theirs.person_id).name, "")

    def test_create_a_named_person(self) -> None:
        status, reply = self.post("/api/people", {"name": "  Dana   Lee "})
        self.assertEqual(status, 201, reply)
        self.assertEqual((reply["person"]["name"], reply["person"]["faces"], reply["faces"]), ("Dana Lee", 0, []))

    def test_create_with_a_face_moves_it(self) -> None:
        status, reply = self.post("/api/people", {"name": "Ben", "face_id": self.ben_face.id})
        self.assertEqual(status, 201, reply)
        self.assertEqual([face["id"] for face in reply["faces"]], [self.ben_face.id])
        self.assertTrue(reply["faces"][0]["pinned"])
        self.assertEqual(people.get_face(self.store, self.ben_face.id).person_id, reply["person"]["id"])

    def test_create_with_someone_elses_face_is_refused(self) -> None:
        theirs = self.one(self.anna, user_id=self.user.id)
        self.assertEqual(self.post("/api/people", {"name": "X", "face_id": theirs.id})[0], 404)

    def test_update_renames_describes_and_sets_refs(self) -> None:
        person_id = self.anna_faces[0].person_id
        pick = self.anna_faces[0].id
        status, reply = self.post(f"/api/people/{person_id}", {"name": "Anna", "description": "red hair", "refs": [pick]})
        self.assertEqual(status, 200, reply)
        self.assertEqual((reply["person"]["name"], reply["person"]["description"]), ("Anna", "red hair"))
        self.assertEqual(reply["person"]["refs"][0], pick)
        self.assertTrue(next(face for face in reply["faces"] if face["id"] == pick)["ref"])

    def test_update_changes_only_the_fields_given(self) -> None:
        person_id = self.anna_faces[0].person_id
        self.post(f"/api/people/{person_id}", {"name": "Anna", "description": "red hair"})
        _, reply = self.post(f"/api/people/{person_id}", {"description": "short hair"})
        self.assertEqual((reply["person"]["name"], reply["person"]["description"]), ("Anna", "short hair"))

    def test_refs_of_another_persons_face_are_refused(self) -> None:
        status, reply = self.post(f"/api/people/{self.anna_faces[0].person_id}", {"refs": [self.ben_face.id]})
        self.assertEqual(status, 400, reply)

    def test_name_too_long_is_refused(self) -> None:
        status, _ = self.post(f"/api/people/{self.anna_faces[0].person_id}", {"name": "x" * (people.NAME_MAX + 1)})
        self.assertEqual(status, 400)

    def test_merge_route(self) -> None:
        keep, other = self.anna_faces[0].person_id, self.ben_face.person_id
        people.rename(self.store, self.owner.id, other, "Ben")
        status, reply = self.post(f"/api/people/{keep}/merge", {"other_id": other})
        self.assertEqual(status, 200, reply)
        self.assertEqual((reply["person"]["id"], reply["person"]["name"], reply["person"]["faces"]), (keep, "Ben", 4))
        self.assertEqual(self.get(f"/api/people/{other}")[0], 404)
        self.assertEqual(self.post(f"/api/people/{keep}/merge", {"other_id": keep})[0], 400)

    def test_move_face_route(self) -> None:
        target = self.anna_faces[0].person_id
        status, reply = self.post(f"/api/faces/{self.ben_face.id}/move", {"person_id": target})
        self.assertEqual(status, 200, reply)
        self.assertEqual(reply["person"]["faces"], 4)
        moved = next(face for face in reply["faces"] if face["id"] == self.ben_face.id)
        self.assertTrue(moved["pinned"])
        self.assertEqual(self.post("/api/faces/nobody/move", {"person_id": target})[0], 404)
        self.assertEqual(self.post(f"/api/faces/{self.cara_face.id}/move", {"person_id": "nobody"})[0], 404)

    def test_split_and_ignore_routes(self) -> None:
        face = self.anna_faces[1]
        status, reply = self.post(f"/api/faces/{face.id}/split")
        self.assertEqual(status, 200, reply)
        self.assertNotEqual(people.get_face(self.store, face.id).person_id, self.anna_faces[0].person_id)
        status, reply = self.post(f"/api/faces/{self.anna_faces[2].id}/ignore")
        self.assertEqual(status, 200, reply)
        self.assertTrue(people.get_face(self.store, self.anna_faces[2].id).ignored)

    def test_regroup_route_is_not_taken_for_a_person_update(self) -> None:
        """POST /api/people/regroup must reach regroup, not update_person
        with person_id "regroup" (which would answer 404)."""
        status, reply = self.post("/api/people/regroup")
        self.assertEqual(status, 200, reply)
        self.assertIn("people", reply)
        self.assertIn("others", reply)
        self.assertEqual(len(reply["people"]), 1)
        self.assertEqual(reply["people"][0]["faces"], 3)

    def test_regroup_route_keeps_a_face_she_moved(self) -> None:
        target = self.ben_face.person_id
        self.post(f"/api/faces/{self.anna_faces[0].id}/move", {"person_id": target})
        self.post("/api/people/regroup")
        self.assertEqual(people.get_face(self.store, self.anna_faces[0].id).person_id, target)

    def test_crop_returns_the_jpeg_bytes(self) -> None:
        response = self.request("GET", f"/api/faces/{self.ben_face.id}/crop", key=self.admin_key)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, b"jpegbytes")
        self.assertTrue(response.headers["content-type"].startswith("image/jpeg"))

    def test_crop_of_someone_elses_face_is_not_found(self) -> None:
        theirs = self.one(self.anna, user_id=self.user.id)
        self.assertEqual(self.request("GET", f"/api/faces/{theirs.id}/crop", key=self.admin_key).status_code, 404)

    def test_photo_faces_lists_faces_with_names(self) -> None:
        photo, (a, b) = self.scan([(self.anna, 0.5), (self.ben, 0.5)])
        people.rename(self.store, self.owner.id, b.person_id, "Ben")
        status, reply = self.get(f"/api/photos/{photo.id}/faces")
        self.assertEqual(status, 200, reply)
        self.assertEqual(reply["version_id"], photo.versions[0].id)
        self.assertEqual({face["id"] for face in reply["faces"]}, {a.id, b.id})
        self.assertEqual(reply["names"][b.person_id], "Ben")
        self.assertEqual(reply["names"][a.person_id], "")

    def test_photo_faces_of_someone_elses_photo_is_not_found(self) -> None:
        photo, _ = self.scan([(self.anna, 0.5)], user_id=self.user.id)
        self.assertEqual(self.get(f"/api/photos/{photo.id}/faces")[0], 404)

    def test_faces_of_a_deleted_photo_are_not_listed(self) -> None:
        photo, (face,) = self.scan([(self.anna, 0.9)])
        self.assertEqual(len(self.get(f"/api/people/{self.anna_faces[0].person_id}")[1]["faces"]), 4)
        photos.delete_photo(self.store, photo.id, self.owner.id)
        self.assertEqual(self.get(f"/api/photos/{photo.id}/faces")[0], 404)
        _, detail = self.get(f"/api/people/{self.anna_faces[0].person_id}")
        self.assertEqual(len(detail["faces"]), 3)
        self.assertNotIn(face.id, [each["id"] for each in detail["faces"]])
        self.assertEqual(self.get("/api/people")[1]["people"][0]["faces"], 3)


if __name__ == "__main__":
    unittest.main()
