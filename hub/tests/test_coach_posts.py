"""Posts coaches make themselves: who may, how many, and what really goes out."""

import io
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone as dt_timezone
from threading import Barrier
from unittest import skipUnless
from unittest.mock import patch

import pytest
from django.contrib.auth import get_user_model
from django.core import mail
from django.core.cache import cache
from django.core.files.base import ContentFile
from django.core.files.storage import InMemoryStorage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection, connections
from django.test import TestCase, TransactionTestCase, override_settings
from django.utils import timezone
from PIL import Image
from rest_framework.test import APIClient

from crush_lu.models import CrushCoach, MeetupEvent, Notification, UserDataConsent
from hub import ai_text, coach_posts
from hub.buffer_service import (
    BufferDeliveryUnknown,
    BufferPartialFailure,
    BufferServiceError,
)
from hub.models import CoachPost, CoachPostSettings, SocialPost

User = get_user_model()
CHANNELS = [
    {
        "id": f"{service}-1",
        "service": service,
        "is_disconnected": False,
        "is_locked": False,
        "is_queue_paused": False,
    }
    for service in ("linkedin", "instagram", "facebook")
]
ANSWER = {"title": "Venez seuls, repartez à deux tables", "caption": "On vous attend !"}
MONDAY = datetime(2027, 1, 11, 9, 0, tzinfo=dt_timezone.utc)


def photo_bytes(size=(1600, 1200), **save):
    out = io.BytesIO()
    Image.new("RGB", size, (200, 120, 90)).save(out, "JPEG", **save)
    return out.getvalue()


def buffer_result(**kwargs):
    ids = [f"buffer-{channel}" for channel in kwargs["profile_ids"]]
    return {
        "buffer_id": ",".join(ids),
        "created_profile_ids": list(kwargs["profile_ids"]),
    }


class Fixtures:
    def setUp(self):
        super().setUp()
        cache.clear()
        CoachPostSettings.objects.update_or_create(pk=1, defaults={"enabled": True})
        self.coach = self.make_coach("lena")
        self.ai = self.enterContext(
            patch("hub.ai_text.write", return_value=(ANSWER, "anthropic/test"))
        )
        # The public storage: what lands here, anyone can see.
        self.public = InMemoryStorage(base_url="https://cdn.example.com/")
        self.enterContext(
            patch("hub.coach_posts.storages", {"crush_media": self.public})
        )
        self.enterContext(
            patch("hub.coach_posts.list_buffer_profiles", return_value=CHANNELS)
        )
        self.buffer = self.enterContext(
            patch("hub.coach_posts.create_buffer_update", side_effect=buffer_result)
        )
        self.buffer_delete = self.enterContext(
            patch("hub.coach_posts.delete_buffer_post")
        )

    def make_coach(self, name, right=CrushCoach.POSTING_DIRECT):
        user = User.objects.create_user(
            name, f"{name}@example.com", "pw", first_name=name.title()
        )
        UserDataConsent.objects.update_or_create(
            user=user, defaults={"crushlu_consent_given": True}
        )
        return CrushCoach.objects.create(user=user, posting_right=right)

    def make_boss(self):
        return User.objects.create_superuser("boss", "boss@example.com", "pw")

    def make_post(self, coach=None, *, text=True, **fields):
        post = CoachPost(
            coach=coach or self.coach,
            idea="Venir seul est normal",
            consent_at=timezone.now(),
            **fields,
        )
        if text:
            post.title, post.caption = ANSWER["title"], ANSWER["caption"]
        post.photo.save("photo.jpg", ContentFile(photo_bytes()), save=False)
        post.save()
        return post

    def make_event(self, **fields):
        fields.setdefault("date_time", timezone.now() + timedelta(days=10))
        return MeetupEvent.objects.create(
            title=fields.pop("title", "Quiz Night"),
            description="A quiz",
            event_type="quiz_night",
            location="Café Saga",
            address="1 rue du Test",
            registration_deadline=fields["date_time"] - timedelta(days=1),
            is_published=fields.pop("is_published", True),
            **fields,
        )


class WeeklyLimitTests(Fixtures, TestCase):
    def test_fourth_post_of_the_week_is_refused(self):
        for _ in range(3):
            coach_posts.write_with_ai(self.make_post(text=False).pk)
        fourth = self.make_post(text=False)
        with self.assertRaises(coach_posts.CoachPostError):
            coach_posts.write_with_ai(fourth.pk)
        # Writing it by hand instead is no way around the limit.
        coach_posts.save_text(fourth.pk, title="A", caption="B", crop="center")
        with self.assertRaises(coach_posts.CoachPostError):
            coach_posts.send(fourth.pk, platforms=["linkedin"])
        with self.assertRaises(coach_posts.CoachPostError):
            coach_posts.mark_used(fourth.pk)
        self.assertEqual(self.ai.call_count, 3)
        self.buffer.assert_not_called()

    def test_ai_failure_costs_nothing(self):
        self.ai.side_effect = ai_text.AITextError("down")
        post = self.make_post(text=False)
        with self.assertRaises(coach_posts.CoachPostError):
            coach_posts.write_with_ai(post.pk)
        post.refresh_from_db()
        self.assertIsNone(post.counted_week)
        self.assertIsNone(post.ai_started_at)
        self.assertEqual(coach_posts.used_this_week(self.coach), 0)

    def test_failed_change_keeps_the_three_changes(self):
        post = self.make_post(text=False)
        coach_posts.write_with_ai(post.pk)
        self.ai.side_effect = ai_text.AITextError("down")
        with self.assertRaises(coach_posts.CoachPostError):
            coach_posts.write_with_ai(post.pk, "shorter")
        post.refresh_from_db()
        self.assertEqual(post.ai_changes, 0)
        self.assertEqual(coach_posts.used_this_week(self.coach), 1)

        self.ai.side_effect = None
        for _ in range(3):
            coach_posts.write_with_ai(post.pk, "shorter")
        with self.assertRaises(coach_posts.CoachPostError):
            coach_posts.write_with_ai(post.pk, "shorter")
        self.assertEqual(coach_posts.used_this_week(self.coach), 1)

    def test_cut_off_first_text_frees_its_place(self):
        """A worker that dies while the AI writes must not cost a post."""
        posts = [self.make_post(text=False) for _ in range(4)]
        CoachPost.objects.filter(pk=posts[0].pk).update(
            counted_week=coach_posts.current_week(),
            ai_started_at=timezone.now() - timedelta(minutes=10),
        )
        for post in posts[1:]:
            coach_posts.write_with_ai(post.pk)
        # And trying the cut-off one again is not a fourth post.
        with self.assertRaises(coach_posts.CoachPostError):
            coach_posts.write_with_ai(posts[0].pk)

    def test_second_click_while_the_ai_writes_is_refused(self):
        post = self.make_post(text=False)
        CoachPost.objects.filter(pk=post.pk).update(ai_started_at=timezone.now())
        with self.assertRaises(coach_posts.CoachPostError):
            coach_posts.write_with_ai(post.pk)
        self.ai.assert_not_called()

    def test_deleting_does_not_give_the_post_back(self):
        post = self.make_post(text=False)
        coach_posts.write_with_ai(post.pk)
        name = CoachPost.objects.get(pk=post.pk).photo.name
        coach_posts.delete(post.pk)
        self.assertEqual(coach_posts.used_this_week(self.coach), 1)
        self.assertFalse(post.photo.storage.exists(name))

    def test_week_starts_on_monday_in_luxembourg(self):
        # 23:30 UTC on Sunday is already Monday in Luxembourg.
        late_sunday = datetime(2027, 1, 10, 23, 30, tzinfo=dt_timezone.utc)
        self.assertEqual(str(coach_posts.current_week(late_sunday)), "2027-01-11")
        self.assertEqual(
            str(coach_posts.current_week(late_sunday - timedelta(hours=1))),
            "2027-01-04",
        )

    def test_everything_that_counts_locks_the_settings_row_first(self):
        """SQLite ignores the lock, so look at what PostgreSQL would be asked."""
        post = self.make_post(text=False)
        with patch.object(
            CoachPostSettings, "lock", side_effect=CoachPostSettings.load
        ) as lock:
            coach_posts.write_with_ai(post.pk)
            coach_posts.send(post.pk, platforms=["linkedin"])
        # Reserve and store for the text, then once for sending.
        self.assertEqual(lock.call_count, 3)


class TextTests(Fixtures, TestCase):
    def test_event_facts_come_from_the_site_and_photo_only_with_consent(self):
        event = self.make_event(title="Quiz Night au Café Saga")
        coach_posts.write_with_ai(self.make_post(text=False, event=event).pk)
        request = self.ai.call_args.args[0]
        self.assertIn("Quiz Night au Café Saga", request.prompt)
        self.assertIn("Café Saga", request.prompt)
        self.assertIsNone(request.image_jpeg)

        coach_posts.write_with_ai(self.make_post(text=False, photo_for_ai=True).pk)
        sent = self.ai.call_args.args[0].image_jpeg
        self.assertLessEqual(max(Image.open(io.BytesIO(sent)).size), 1024)

    def test_dating_is_refused_unless_the_event_is_called_that(self):
        post = self.make_post()
        CoachPost.objects.filter(pk=post.pk).update(caption="Soirée speed-dating !")
        with self.assertRaisesMessage(coach_posts.CoachPostError, "speed-dating"):
            coach_posts.send(post.pk, platforms=["linkedin"])
        event = self.make_event(title="Speed Dating au Six Seven")
        CoachPost.objects.filter(pk=post.pk).update(event=event)
        coach_posts.send(post.pk, platforms=["linkedin"])
        self.buffer.assert_called_once()


class SendingTests(Fixtures, TestCase):
    def test_direct_post_goes_out_now_on_the_ticked_networks_only(self):
        boss = self.make_boss()
        post = self.make_post()
        with self.captureOnCommitCallbacks(execute=True):
            post, moved = coach_posts.send(post.pk, platforms=["facebook", "linkedin"])
        self.assertFalse(moved)
        call = self.buffer.call_args.kwargs
        self.assertEqual(call["profile_ids"], ["linkedin-1", "facebook-1"])
        self.assertTrue(call["share_now"])
        self.assertEqual(coach_posts.state(post), "published")
        social_post = post.social_post
        self.assertEqual(social_post.dispatched_platforms, ["linkedin", "facebook"])
        self.assertFalse(social_post.buffer_delivery_uncertain)
        self.assertEqual(social_post.status_history[-1]["actor"], "lena")
        # Tom hears about it, with the coach's name and the text.
        self.assertIn("Lena", Notification.objects.get(user=boss).title)
        self.assertIn(ANSWER["caption"], mail.outbox[0].body)

        # A second click, or a second tab, sends nothing more.
        with self.assertRaises(coach_posts.CoachPostError):
            coach_posts.send(post.pk, platforms=["facebook", "linkedin"])
        self.buffer.assert_called_once()

    def test_scheduled_time_reaches_buffer(self):
        when = timezone.now() + timedelta(days=2)
        post, _ = coach_posts.send(
            self.make_post().pk, platforms=["instagram"], wanted_at=when
        )
        call = self.buffer.call_args.kwargs
        self.assertFalse(call["share_now"])
        self.assertEqual(datetime.fromisoformat(call["scheduled_at"]), when)
        self.assertEqual(coach_posts.state(post), "scheduled")

    def test_coach_without_direct_right_waits_for_approval(self):
        coach = self.make_coach("marc", CrushCoach.POSTING_REVIEW)
        post, _ = coach_posts.send(self.make_post(coach).pk, platforms=["linkedin"])
        self.buffer.assert_not_called()
        self.assertEqual(coach_posts.state(post), "waiting")
        self.assertEqual(post.social_post.status, SocialPost.Status.PENDING_REVIEW)

        boss = self.make_boss()
        post, _ = coach_posts.approve(post.pk, boss)
        self.assertEqual(coach_posts.state(post), "published")
        with self.assertRaises(coach_posts.CoachPostError):
            coach_posts.approve(post.pk, boss)
        self.buffer.assert_called_once()

    def test_right_is_read_at_the_moment_of_sending(self):
        post = self.make_post()
        CrushCoach.objects.filter(pk=self.coach.pk).update(
            posting_right=CrushCoach.POSTING_OFF
        )
        with self.assertRaises(coach_posts.CoachPostError):
            coach_posts.send(post.pk, platforms=["linkedin"])
        CrushCoach.objects.filter(pk=self.coach.pk).update(
            posting_right=CrushCoach.POSTING_DIRECT
        )
        CoachPostSettings.objects.update(enabled=False)
        with self.assertRaises(coach_posts.CoachPostError):
            coach_posts.send(post.pk, platforms=["linkedin"])
        self.buffer.assert_not_called()

    def test_third_post_of_a_day_moves_to_the_next_free_day(self):
        when = MONDAY + timedelta(hours=8)
        with patch("django.utils.timezone.now", return_value=MONDAY):
            for name in ("one", "two"):
                coach_posts.send(
                    self.make_post(self.make_coach(name)).pk,
                    platforms=["linkedin", "instagram"],
                    wanted_at=when,
                )
            # Facebook still has room that day, LinkedIn doesn't.
            _, moved = coach_posts.send(
                self.make_post(self.make_coach("three")).pk,
                platforms=["facebook"],
                wanted_at=when,
            )
            self.assertFalse(moved)
            post, moved = coach_posts.send(
                self.make_post(self.make_coach("four")).pk,
                platforms=["facebook", "linkedin"],
                wanted_at=when,
            )
            self.assertTrue(moved)
            self.assertEqual(post.social_post.scheduled_for, when + timedelta(days=1))
            # "Now" on a full day is not now either.
            post, moved = coach_posts.send(
                self.make_post(self.make_coach("five")).pk, platforms=["instagram"]
            )
            self.assertTrue(moved)
            self.assertFalse(self.buffer.call_args.kwargs["share_now"])
            self.assertEqual(post.social_post.scheduled_for, MONDAY + timedelta(days=1))

    def test_moved_post_must_still_precede_its_event(self):
        event = self.make_event(date_time=timezone.now() + timedelta(hours=5))
        CoachPostSettings.objects.update(posts_per_day=1)
        coach_posts.send(
            self.make_post(self.make_coach("one")).pk, platforms=["linkedin"]
        )
        with self.assertRaises(coach_posts.CoachPostError):
            coach_posts.send(self.make_post(event=event).pk, platforms=["linkedin"])

    def test_event_must_still_be_public(self):
        event = self.make_event()
        post = self.make_post(event=event)
        MeetupEvent.objects.filter(pk=event.pk).update(is_cancelled=True)
        with self.assertRaises(coach_posts.CoachPostError):
            coach_posts.send(post.pk, platforms=["linkedin"])
        self.buffer.assert_not_called()

    def test_refusal_by_buffer_sends_nothing_and_costs_nothing(self):
        self.buffer.side_effect = BufferServiceError("plan is full")
        post = self.make_post()
        with self.captureOnCommitCallbacks(execute=True):
            with self.assertRaises(coach_posts.CoachPostError):
                coach_posts.send(post.pk, platforms=["linkedin"])
        post.refresh_from_db()
        self.assertEqual(post.status, CoachPost.Status.DRAFT)
        self.assertIsNone(post.counted_week)
        self.assertEqual(post.public_image, "")
        self.assertFalse(SocialPost.objects.exists())
        # So the same post can be sent again.
        self.buffer.side_effect = buffer_result
        coach_posts.send(post.pk, platforms=["linkedin"])

    def test_unclear_answers_are_never_sent_twice(self):
        for error, platforms in (
            (BufferDeliveryUnknown("timeout"), []),
            (
                BufferPartialFailure(["b1"], ["linkedin-1"], uncertain=True),
                ["linkedin"],
            ),
        ):
            with self.subTest(error=type(error).__name__):
                self.buffer.side_effect = error
                post, _ = coach_posts.send(
                    self.make_post().pk, platforms=["linkedin", "facebook"]
                )
                self.assertEqual(coach_posts.state(post), "problem")
                self.assertTrue(post.social_post.buffer_delivery_uncertain)
                self.assertEqual(post.social_post.dispatched_platforms, platforms)
                with self.assertRaises(coach_posts.CoachPostError):
                    coach_posts.send(post.pk, platforms=["linkedin"])
                with self.assertRaises(coach_posts.CoachPostError):
                    coach_posts.cancel(post.pk, by_team=False)

    def test_missing_account_is_named_before_anything_happens(self):
        with patch("hub.coach_posts.list_buffer_profiles", return_value=CHANNELS[:1]):
            with self.assertRaisesMessage(coach_posts.CoachPostError, "Instagram"):
                coach_posts.send(
                    self.make_post().pk, platforms=["linkedin", "instagram"]
                )
        self.assertFalse(SocialPost.objects.exists())


class StoppingTests(Fixtures, TestCase):
    def scheduled(self):
        return coach_posts.send(
            self.make_post().pk,
            platforms=["linkedin", "facebook"],
            wanted_at=timezone.now() + timedelta(days=2),
        )[0]

    def test_team_cancels_a_scheduled_post(self):
        post = self.scheduled()
        self.assertEqual(len(self.public.listdir("social")[1]), 1)
        with self.captureOnCommitCallbacks(execute=True):
            post = coach_posts.cancel(post.pk, by_team=True, comment="Photo floue")
        self.assertEqual(
            [call.args[0] for call in self.buffer_delete.call_args_list],
            ["buffer-linkedin-1", "buffer-facebook-1"],
        )
        self.assertEqual(post.status, CoachPost.Status.RETURNED)
        self.assertFalse(SocialPost.objects.exists())
        self.assertEqual(self.public.listdir("social")[1], [])
        self.assertIn("Photo floue", mail.outbox[-1].body)
        # Sent again, it waits for approval although the coach posts directly.
        self.buffer.reset_mock()
        post, _ = coach_posts.send(post.pk, platforms=["linkedin"])
        self.assertEqual(coach_posts.state(post), "waiting")
        self.buffer.assert_not_called()

    def test_coach_stops_their_own_post(self):
        post = coach_posts.cancel(self.scheduled().pk, by_team=False)
        self.assertEqual(post.status, CoachPost.Status.DRAFT)
        self.assertFalse(post.needs_review)

    def test_what_buffer_keeps_stays_scheduled(self):
        post = self.scheduled()
        self.buffer_delete.side_effect = [None, BufferServiceError("no")]
        with self.assertRaises(coach_posts.CoachPostError):
            coach_posts.cancel(post.pk, by_team=True)
        post = CoachPost.objects.get(pk=post.pk)
        self.assertEqual(post.social_post.buffer_id, "buffer-facebook-1")
        self.assertEqual(coach_posts.state(post), "scheduled")

    def test_published_post_cannot_be_stopped(self):
        post, _ = coach_posts.send(self.make_post().pk, platforms=["linkedin"])
        with self.assertRaises(coach_posts.CoachPostError):
            coach_posts.cancel(post.pk, by_team=True)
        self.buffer_delete.assert_not_called()

    def test_refusal_needs_a_comment_and_reaches_the_coach(self):
        CrushCoach.objects.update(posting_right=CrushCoach.POSTING_REVIEW)
        post, _ = coach_posts.send(self.make_post().pk, platforms=["linkedin"])
        with self.assertRaises(coach_posts.CoachPostError):
            coach_posts.refuse(post.pk, "  ")
        post = coach_posts.refuse(post.pk, "Autre photo, svp")
        self.assertEqual(post.status, CoachPost.Status.RETURNED)
        self.assertEqual(post.review_comment, "Autre photo, svp")
        self.assertTrue(
            Notification.objects.filter(user=self.coach.user, body__contains="svp")
        )


class HubApiTests(Fixtures, TestCase):
    def client_for(self, user):
        client = APIClient()
        client.force_authenticate(user)
        return client

    def test_coach_cannot_approve_or_change_rights(self):
        """Every active coach is staff; that alone must open nothing here."""
        coach = self.make_coach("marc", CrushCoach.POSTING_REVIEW)
        post, _ = coach_posts.send(self.make_post(coach).pk, platforms=["linkedin"])
        coach.user.refresh_from_db()
        self.assertTrue(coach.user.is_staff)
        client = self.client_for(coach.user)
        for method, path in (
            ("get", "/hub/social/coaches"),
            ("patch", "/hub/social/coaches"),
            ("patch", f"/hub/social/coaches/{coach.pk}"),
            ("post", f"/hub/social/coach-posts/{post.pk}/approve"),
            ("post", f"/hub/social/coach-posts/{post.pk}/refuse"),
            ("post", f"/hub/social/coach-posts/{post.pk}/cancel"),
            ("patch", f"/hub/social/posts/{post.social_post_id}"),
        ):
            with self.subTest(path=path, method=method):
                response = getattr(client, method)(
                    path,
                    {"posting_right": "direct", "status": "scheduled"},
                    format="json",
                    HTTP_HOST="crush.lu",
                )
                self.assertEqual(response.status_code, 403)
        self.buffer.assert_not_called()

    def test_boss_sets_rights_switch_and_decides(self):
        client = self.client_for(self.make_boss())
        host = {"HTTP_HOST": "crush.lu", "format": "json"}
        response = client.patch(
            f"/hub/social/coaches/{self.coach.pk}", {"posting_right": "review"}, **host
        )
        self.assertEqual(response.json()["coach"]["posting_right"], "review")
        self.assertEqual(
            client.patch(
                f"/hub/social/coaches/{self.coach.pk}", {"posting_right": "x"}, **host
            ).status_code,
            400,
        )
        post, _ = coach_posts.send(self.make_post().pk, platforms=["linkedin"])

        listed = client.get("/hub/social/posts", HTTP_HOST="crush.lu").json()["items"]
        self.assertEqual(listed[0]["coach_post"]["coach_name"], "Lena")
        self.assertEqual(listed[0]["coach_post"]["state"], "waiting")

        response = client.post(
            f"/hub/social/coach-posts/{post.pk}/refuse", {"comment": ""}, **host
        )
        self.assertEqual(response.status_code, 409)
        response = client.post(f"/hub/social/coach-posts/{post.pk}/approve", **host)
        self.assertEqual(response.json()["state"], "published")

        payload = client.patch(
            "/hub/social/coaches", {"enabled": False, "posts_per_day": 1}, **host
        ).json()
        self.assertEqual(payload["settings"]["enabled"], False)
        self.assertEqual(payload["settings"]["posts_per_day"], 1)
        self.assertEqual(payload["coaches"][0]["posts_this_week"], 1)

    def test_post_about_an_event_is_not_the_event_s_own_announcement(self):
        event = self.make_event(title_fr="Quiz", description_fr="Un quiz")
        waiting = self.make_coach("marc", CrushCoach.POSTING_REVIEW)
        for coach in (self.coach, waiting):
            coach_posts.send(
                self.make_post(coach, event=event, language="fr").pk,
                platforms=["facebook"],
            )
        client = self.client_for(self.make_boss())
        item = client.get("/hub/social/upcoming-events").data["items"][0]
        self.assertEqual(item["promotion_status"], "not_started")
        self.assertFalse(item["is_promoted"])

        response = client.post(
            f"/hub/social/upcoming-events/{event.pk}/drafts",
            {"languages": ["fr"]},
            format="json",
        )
        self.assertEqual(response.data["created_count"], 1)
        for post in CoachPost.objects.all():
            self.assertEqual(post.social_post.content, ANSWER["caption"])


class CoachPageTests(Fixtures, TestCase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.coach.user)

    def get(self, path, **kwargs):
        return self.client.get(
            f"/en/coach/posts/{path}", HTTP_HOST="crush.lu", **kwargs
        )

    def post(self, path, data):
        return self.client.post(f"/en/coach/posts/{path}", data, HTTP_HOST="crush.lu")

    def upload(self, content=None, **data):
        return self.post(
            "new/",
            {
                "photo": SimpleUploadedFile(
                    "IMG_1.jpg", content or photo_bytes(), "image/jpeg"
                ),
                "idea": "Venir seul est normal",
                "language": "fr",
                "consent": "on",
                **data,
            },
        )

    def test_from_photo_to_published(self):
        response = self.upload()
        post = CoachPost.objects.get()
        self.assertRedirects(
            response, f"/en/coach/posts/{post.pk}/", fetch_redirect_response=False
        )
        page = self.get(f"{post.pk}/")
        self.assertContains(page, ANSWER["title"])
        self.assertContains(self.get(""), "1 of 3 posts this week")

        picture = self.get(f"{post.pk}/picture/?download")
        self.assertIn("attachment", picture["Content-Disposition"])
        self.assertEqual(Image.open(io.BytesIO(picture.content)).size, (1080, 1350))

        form = {"title": "Mon titre", "caption": "Un\r\nDeux", "crop": "end"}
        self.post(
            f"{post.pk}/",
            {**form, "action": "send", "platforms": ["instagram"], "when": "now"},
        )
        self.assertEqual(self.buffer.call_args.kwargs["text"], "Un\nDeux")
        self.assertContains(self.get(f"{post.pk}/"), "Published")

    def test_chosen_time_is_luxembourg_time(self):
        post = self.make_post()
        day = (timezone.now() + timedelta(days=3)).date()
        self.post(
            f"{post.pk}/",
            {
                "title": "T",
                "caption": "C",
                "crop": "center",
                "action": "send",
                "platforms": ["linkedin"],
                "when": "later",
                "wanted_at": f"{day}T18:30",
            },
        )
        post = CoachPost.objects.get(pk=post.pk)
        local = post.social_post.scheduled_for.astimezone(coach_posts.LUXEMBOURG)
        self.assertEqual(local.strftime("%Y-%m-%d %H:%M"), f"{day} 18:30")

    def test_own_account_stays_off_the_hub(self):
        post = self.make_post()
        self.post(
            f"{post.pk}/",
            {"title": "T", "caption": "C", "crop": "center", "action": "own"},
        )
        self.assertFalse(self.public.exists("social"))
        self.assertContains(self.get(f"{post.pk}/"), "Copy the text")
        self.assertFalse(SocialPost.objects.exists())
        self.assertEqual(coach_posts.used_this_week(self.coach), 1)

    def test_location_and_comments_are_removed_from_the_photo(self):
        exif = Image.Exif()
        exif.get_ifd(0x8825).update({1: "N", 2: (49.0, 36.0, 1.0)})
        content = photo_bytes(
            exif=exif, xmp=b"<x>GPSLatitude=49,36</x>", comment=b"GPS 49,36"
        )
        self.assertIn(b"GPS", content)
        self.upload(content)
        post = CoachPost.objects.get()
        with post.photo.open("rb") as file:
            stored = file.read()
        for data in (stored, self.get(f"{post.pk}/picture/").content):
            self.assertNotIn(b"GPS", data)
            self.assertFalse(dict(Image.open(io.BytesIO(data)).getexif()))

    def test_consent_is_required(self):
        self.assertEqual(self.upload(consent="").status_code, 200)
        self.assertFalse(CoachPost.objects.exists())

    def test_ai_outage_keeps_photo_and_idea(self):
        self.ai.side_effect = ai_text.AITextError("down")
        self.upload()
        post = CoachPost.objects.get()
        page = self.get(f"{post.pk}/")
        self.assertContains(page, "cost you anything")
        self.assertContains(page, "No AI text yet")
        self.assertEqual(coach_posts.used_this_week(self.coach), 0)

    def test_nobody_sees_another_coachs_post(self):
        post = self.make_post(self.make_coach("marc"))
        for path in ("", "picture/"):
            self.assertEqual(self.get(f"{post.pk}/{path}").status_code, 404)
        for path in ("", "cancel/", "delete/"):
            self.assertEqual(self.post(f"{post.pk}/{path}", {}).status_code, 404)
        self.assertNotContains(self.get(""), ANSWER["title"])

    def test_page_is_hidden_when_switched_off(self):
        dashboard = "/en/coach/dashboard/"
        self.assertContains(
            self.client.get(dashboard, HTTP_HOST="crush.lu"), "/coach/posts/"
        )
        CrushCoach.objects.update(posting_right=CrushCoach.POSTING_OFF)
        self.assertEqual(self.get("").status_code, 302)
        self.assertNotContains(
            self.client.get(dashboard, HTTP_HOST="crush.lu"), "/coach/posts/"
        )
        CrushCoach.objects.update(posting_right=CrushCoach.POSTING_DIRECT)
        CoachPostSettings.objects.update(enabled=False)
        self.assertEqual(self.upload().status_code, 302)
        self.assertFalse(CoachPost.objects.exists())

    def test_account_deletion_removes_posts_and_photos(self):
        from crush_lu.views_account import _anonymize_coach_record

        post = self.make_post()
        storage, name = post.photo.storage, post.photo.name
        self.assertTrue(storage.exists(name))
        _anonymize_coach_record(self.coach.user)
        self.assertFalse(CoachPost.objects.exists())
        self.assertFalse(storage.exists(name))
        self.coach.refresh_from_db()
        self.assertEqual(self.coach.posting_right, CrushCoach.POSTING_OFF)


class OutsideCallTests(TestCase):
    """What exactly goes to the two services, with only the network replaced."""

    @override_settings(
        COACH_POST_AI_MODEL="anthropic/model-of-the-day", ANTHROPIC_API_KEY="k"
    )
    def test_model_comes_from_the_settings_and_the_photo_goes_along(self):
        request = ai_text.AITextRequest(
            system="s", prompt="p", schema={"type": "object"}, image_jpeg=b"jpeg"
        )
        with patch("hub.claude_service.requests.post") as call:
            call.return_value.json.return_value = {
                "stop_reason": "end_turn",
                "content": [{"type": "text", "text": json.dumps(ANSWER)}],
            }
            self.assertEqual(
                ai_text.write(request), (ANSWER, "anthropic/model-of-the-day")
            )
        sent = call.call_args.kwargs["json"]
        self.assertEqual(sent["model"], "model-of-the-day")
        image, text = sent["messages"][0]["content"]
        self.assertEqual(image["source"]["media_type"], "image/jpeg")
        self.assertEqual(text, {"type": "text", "text": "p"})

    @override_settings(COACH_POST_AI_MODEL="unknown/model")
    def test_unknown_provider_is_an_error_not_a_crash(self):
        with self.assertRaises(ai_text.AITextError):
            ai_text.write(ai_text.AITextRequest(system="s", prompt="p", schema={}))

    @override_settings(BUFFER_API_KEY="k")
    def test_share_now_and_delete_requests(self):
        from hub.buffer_service import create_buffer_update, delete_buffer_post

        success = {
            "createPost": {"__typename": "PostActionSuccess", "post": {"id": "1"}}
        }
        with patch("hub.buffer_service._graphql", return_value=success) as call:
            create_buffer_update(
                text="t",
                profile_ids=["c"],
                profile_platforms={"c": "linkedin"},
                media_url="https://cdn.example.com/a.jpg",
                share_now=True,
            )
        sent = call.call_args.args[1]["input"]
        self.assertEqual(sent["mode"], "shareNow")
        self.assertNotIn("dueAt", json.dumps(sent))

        gone = {"deletePost": {"__typename": "NotFoundError", "message": "gone"}}
        with patch("hub.buffer_service._graphql", return_value=gone):
            delete_buffer_post("1")
        kept = {"deletePost": {"__typename": "UnexpectedError", "message": "no"}}
        with patch("hub.buffer_service._graphql", return_value=kept):
            with self.assertRaises(BufferServiceError):
                delete_buffer_post("1")


@pytest.mark.postgres
@skipUnless(connection.vendor == "postgresql", "needs real row locks")
class SimultaneousClicksTests(Fixtures, TransactionTestCase):
    """Two requests that both pass the page's own check at the same moment."""

    def race(self, *jobs):
        barrier = Barrier(len(jobs))

        def run(job):
            try:
                barrier.wait(timeout=10)
                job()
                return "ok"
            except coach_posts.CoachPostError:
                return "refused"
            finally:
                connections.close_all()

        with ThreadPoolExecutor(len(jobs)) as pool:
            return sorted(pool.map(run, jobs))

    def test_third_and_fourth_post_at_once(self):
        for _ in range(2):
            coach_posts.write_with_ai(self.make_post(text=False).pk)
        posts = [self.make_post(text=False) for _ in range(2)]
        result = self.race(
            *(lambda pk=post.pk: coach_posts.write_with_ai(pk) for post in posts)
        )
        self.assertEqual(result, ["ok", "refused"])
        self.assertEqual(coach_posts.used_this_week(self.coach), 3)

    def test_same_post_sent_twice_at_once(self):
        post = self.make_post()
        send = lambda: coach_posts.send(post.pk, platforms=["linkedin"])  # noqa: E731
        self.assertEqual(self.race(send, send), ["ok", "refused"])
        self.buffer.assert_called_once()

    def test_last_place_of_a_day(self):
        CoachPostSettings.objects.update(posts_per_day=1)
        when = timezone.now() + timedelta(days=2)
        posts = [self.make_post(self.make_coach(name)) for name in ("a", "b")]
        self.race(
            *(
                lambda pk=post.pk: coach_posts.send(
                    pk, platforms=["linkedin"], wanted_at=when
                )
                for post in posts
            )
        )
        days = {
            post.scheduled_for.astimezone(coach_posts.LUXEMBOURG).date()
            for post in SocialPost.objects.all()
        }
        self.assertEqual(len(days), 2)
