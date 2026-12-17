import json
from io import BytesIO

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from PIL import Image

from crush_lu.models import Keepsake
from crush_lu.tests.test_journey_api_scoping import _make_player

BASE = "/en/journey/keepsake/"


def story():
    return {
        "title": ["Letters"] * 4,
        "chapters": [
            dict(
                title=[f"Page {i}"] * 4,
                letter=[f"Secret {i}"] * 4,
                question=["Question"] * 4,
                badge=["Key"] * 4,
                games=[
                    dict(
                        prompt=["Choose"] * 4,
                        kind="pick",
                        items="A B",
                        answer="A",
                        hint=["First"] * 4,
                    )
                ],
            )
            for i in range(13)
        ],
    }


@override_settings(DJANGO_ENV="production")
class KeepsakeTests(TestCase):
    def setUp(self):
        self.client.defaults["HTTP_HOST"] = "crush.lu"
        self.owner = _make_player("Writer", "Private", 0).user
        self.owner.is_superuser = True
        self.owner.is_staff = True
        self.owner.save()
        self.player = _make_player("Reader", "Original", 15)
        self.other = _make_player("Visitor", "Other", 0).user
        self.client.force_login(self.owner)
        self.studio = BASE + "studio/"
        self.play = BASE + "play/"
        self.preview = BASE + "preview/"
        self.activation = dict(
            action="activate",
            configuration=self.player.journey.pk,
            confirm=self.player.user.pk,
        )
        response = self.client.post(
            self.studio,
            dict(
                action="import",
                story=SimpleUploadedFile("book.json", json.dumps(story()).encode()),
            ),
        )
        self.assertEqual(response.status_code, 302)

    def test_mementos_are_scoped_to_the_reader(self):
        book = Keepsake.objects.get()
        book.story["chapters"][0]["games"] = [
            {"kind": "scene", "items": "piano"},
            {"kind": "scene", "items": "pizza"},
            {"kind": "postcard"},
        ]
        book.save()
        self.client.post(self.studio, self.activation)
        self.client.force_login(self.player.user)

        def solve(step, text):
            return self.client.post(
                self.play + "save/",
                dict(action="solve", index=0, step=step, text=text),
            )

        self.assertEqual(solve(0, "0" * 17).status_code, 400)
        self.assertEqual(solve(0, "pin").status_code, 400)
        self.assertEqual(solve(0, "0240").status_code, 200)
        self.assertEqual(solve(1, "12").status_code, 200)
        self.assertEqual(solve(2, "pin").status_code, 200)
        state = self.client.get(self.play).context["payload"]["state"]
        self.assertEqual(state["favorite"], [0, 2])
        self.assertEqual(state["tune"], "0240")
        self.assertEqual(state["toppings"], "12")
        book.refresh_from_db()
        self.assertEqual(book.preview, {})
        self.assertEqual(book.replies, {})

    def test_isolation(self):
        self.assertContains(self.client.get(self.studio), "Preview chapters")
        self.assertContains(self.client.get(self.preview), "Secret 12")
        self.client.post(self.preview + "save/", dict(index=0, action="solve", step=0))
        self.client.post(self.studio, dict(action="reset"))
        self.assertEqual(Keepsake.objects.get().preview, {})
        self.client.force_login(self.player.user)
        self.assertEqual(self.client.get(self.play).status_code, 404)
        self.client.force_login(self.owner)
        self.client.post(self.studio, {**self.activation, "confirm": self.other.pk})
        self.assertFalse(Keepsake.objects.get().active)
        with override_settings(DJANGO_ENV="staging"):
            self.client.post(self.studio, self.activation)
            self.assertFalse(Keepsake.objects.get().active)
        self.client.post(self.studio, self.activation)
        self.client.force_login(self.other)
        for url in (self.play, self.studio, self.preview):
            self.assertEqual(self.client.get(url).status_code, 404)
        self.client.force_login(self.player.user)
        response = self.client.get(self.play)
        self.assertContains(response, "Secret 0")
        self.assertNotContains(response, "Secret 1")
        self.assertIn("no-store", response["Cache-Control"])
        save = self.play + "save/"
        self.assertEqual(
            self.client.post(save, dict(index=1, action="finish")).status_code, 400
        )
        for i in range(13):
            for action in ("solve", "finish"):
                self.assertEqual(
                    self.client.post(
                        save, dict(index=i, action=action, step=0)
                    ).status_code,
                    200,
                )
        self.client.post(save, dict(index=12, action="reply", text="Private reply"))
        self.assertEqual(Keepsake.objects.get().progress["chapter"], 13)
        self.client.force_login(self.owner)
        self.assertContains(self.client.get(self.studio), "Private reply")
        self.client.post(self.studio, dict(action="reset"))
        self.assertEqual(Keepsake.objects.get().progress["chapter"], 13)
        self.player.progress.refresh_from_db()
        self.assertEqual(self.player.progress.total_points, 15)

    def test_media_rechecked_on_every_request(self):
        stream = BytesIO()
        Image.new("RGB", (8, 8)).save(stream, "PNG")
        self.client.post(
            self.studio,
            dict(
                action="upload",
                chapter=0,
                slot=0,
                asset=SimpleUploadedFile("test.png", stream.getvalue()),
            ),
        )
        path = "media/0/0/"
        self.assertEqual(
            self.client.get(self.preview + path)["Content-Type"], "image/jpeg"
        )
        self.client.post(self.studio, self.activation)
        self.client.force_login(self.player.user)
        self.assertEqual(self.client.get(self.play + path).status_code, 200)
        self.client.force_login(self.owner)
        self.client.post(self.studio, dict(action="pause"))
        self.client.force_login(self.player.user)
        self.assertEqual(self.client.get(self.play + path).status_code, 404)


def test_scene_import_requires_translated_control_labels():
    from crush_lu.views_keepsake import _valid

    content = story()
    game = content["chapters"][0]["games"][0]
    game.update(kind="scene", items="chat", lines=[["Hello"] * 4] * 3)
    assert not _valid(content)
    game["labels"] = [["Yes"] * 4, ["Maybe"] * 4]
    assert _valid(content)
    game["labels"][1] = ["Maybe"]
    assert not _valid(content)
    game.update(items="unknown", labels=[])
    assert not _valid(content)
