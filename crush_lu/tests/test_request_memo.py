"""One page asks the database each question about a member once.

``crush_lu.request_memo`` keeps an answer for the rest of one GET request.
What matters is when it must NOT answer: outside a page view, after a write,
and inside a transaction that may still be rolled back.
"""

from collections import Counter
from unittest import mock

import pytest
from django.contrib.auth.models import Group, User
from django.core.cache import cache
from django.db import connection, transaction
from django.http import HttpResponse
from django.test import RequestFactory, TestCase, override_settings
from django.test.utils import CaptureQueriesContext

from crush_lu.models import CrushCoach, CrushProfile, EventRegistration, UserBlock
from crush_lu.request_memo import RequestMemoMiddleware, remember
from crush_lu.services.blocking import blocked_user_ids
from crush_lu.tests.test_crush_connect import _login_eligible, _make_user
from crush_lu.tests.test_profile_edit_connect_card import _make_member


def _in_page(view, method="get"):
    """Run ``view()`` the way a page view runs, and return what it returned."""
    results = []

    def get_response(request):
        results.append(view())
        return HttpResponse()

    request = getattr(RequestFactory(), method)("/en/dashboard/")
    RequestMemoMiddleware(get_response)(request)
    return results[0]


class RememberTests(TestCase):
    def setUp(self):
        cache.clear()
        self.reads = 0

    def _read(self):
        self.reads += 1
        return self.reads

    def _twice(self):
        return remember("key", self._read), remember("key", self._read)

    def test_a_page_reads_once(self):
        self.assertEqual(_in_page(self._twice), (1, 1))

    def test_the_next_page_reads_again(self):
        _in_page(self._twice)
        self.assertEqual(_in_page(self._twice), (2, 2))

    def test_outside_a_page_nothing_is_kept(self):
        self.assertEqual(self._twice(), (1, 2))

    def test_a_post_keeps_nothing(self):
        self.assertEqual(_in_page(self._twice, method="post"), (1, 2))

    def test_a_failed_read_is_not_kept(self):
        def view():
            with self.assertRaises(ValueError):
                remember("key", mock.Mock(side_effect=ValueError))
            return remember("key", self._read)

        self.assertEqual(_in_page(view), 1)

    def test_an_empty_answer_is_kept_too(self):
        read = mock.Mock(return_value=None)

        def view():
            return remember("key", read), remember("key", read)

        self.assertEqual(_in_page(view), (None, None))
        self.assertEqual(read.call_count, 1)

    def test_an_error_in_the_view_leaves_no_answers_behind(self):
        def view():
            remember("key", self._read)
            raise RuntimeError

        with self.assertRaises(RuntimeError):
            _in_page(view)
        self.assertEqual(remember("key", self._read), 2)


# Real transactions below: TestCase would keep every write in an open one. As
# pytest functions, not TransactionTestCase, so conftest.py puts the seeded
# catalogues back after the flush.


@pytest.fixture
def group(transactional_db):
    cache.clear()
    return Group.objects.create(name="before")


def _name(group):
    return remember("name", lambda: Group.objects.get(pk=group.pk).name)


def _rename(group, name):
    Group.objects.filter(pk=group.pk).update(name=name)


@pytest.mark.django_db(transaction=True)
def test_every_kind_of_write_is_seen(group):
    def count():
        return remember("count", Group.objects.count)

    def view():
        seen = [_name(group)]
        _rename(group, "updated")
        seen.append(_name(group))
        group.name = "saved"
        group.save()
        seen += [_name(group), count()]
        extra = Group.objects.create(name="extra")
        seen.append(count())
        extra.delete()
        seen.append(count())
        Group.objects.bulk_create([Group(name="a"), Group(name="b")])
        seen.append(count())
        return seen

    first = Group.objects.count()
    assert _in_page(view) == [
        "before",
        "updated",
        "saved",
        first,
        first + 1,
        first,
        first + 2,
    ]


@pytest.mark.django_db(transaction=True)
def test_an_update_that_matches_nothing_keeps_the_answers(
    group, django_assert_num_queries
):
    def view():
        _name(group)
        Group.objects.filter(name="nobody").update(name="somebody")
        with django_assert_num_queries(0):
            return _name(group)

    assert _in_page(view) == "before"


@pytest.mark.django_db(transaction=True)
def test_a_rolled_back_write_leaves_nothing_behind(group):
    def view():
        seen = []
        try:
            with transaction.atomic():
                _rename(group, "undone")
                seen.append(_name(group))
                raise ValueError
        except ValueError:
            seen.append(_name(group))
        return seen

    assert _in_page(view) == ["undone", "before"]


@pytest.mark.django_db(transaction=True)
def test_a_rolled_back_savepoint_leaves_nothing_behind(group):
    def view():
        seen = []
        with transaction.atomic():
            try:
                with transaction.atomic():
                    _rename(group, "undone")
                    seen.append(_name(group))
                    raise ValueError
            except ValueError:
                seen.append(_name(group))
        return seen

    assert _in_page(view) == ["undone", "before"]


@pytest.mark.django_db(transaction=True)
def test_answers_are_kept_again_once_the_transaction_is_over(
    group, django_assert_num_queries
):
    def view():
        with transaction.atomic():
            _rename(group, "after")
        _name(group)
        with django_assert_num_queries(0):
            return _name(group)

    assert _in_page(view) == "after"


class MemberRuleTests(TestCase):
    """The rules that use it still see what they depend on."""

    def setUp(self):
        cache.clear()
        self.user = _make_member("memo@example.com")
        self.profile = self.user.crushprofile

    def test_a_block_is_seen_and_the_set_is_the_callers_own(self):
        other = User.objects.create_user("other@example.com")

        def view():
            blocked_user_ids(self.user).add(-1)
            before = blocked_user_ids(self.user)
            UserBlock.objects.create(blocker=other, blocked=self.user)
            return before, blocked_user_ids(self.user)

        self.assertEqual(_in_page(view), (set(), {other.pk}))

    def test_attendance_follows_the_coach_the_profile_has_now(self):
        """The assigned coach decides which attended events count."""
        from crush_lu.tests.test_dashboard_event_status import _make_event

        coach = CrushCoach.objects.create(
            user=User.objects.create_user("coach@example.com"), is_active=True
        )
        event = _make_event("Quiz", days_from_now=-3)
        event.coaches.add(coach)
        # bulk_create: no signal, so nothing else vouches for the attendance.
        EventRegistration.objects.bulk_create(
            [EventRegistration(event=event, user=self.user, status="attended")]
        )
        CrushProfile.objects.filter(pk=self.profile.pk).update(
            verification_status="verified", verification_method="luxid"
        )
        self.profile.refresh_from_db()

        def view():
            before = self.profile.has_attended_event
            self.profile.assigned_coach = coach
            return before, self.profile.has_attended_event

        self.assertEqual(_in_page(view), (False, True))


class PagesAskOnceTests(TestCase):
    """Home and Connect are the pages behind the iPhone menu."""

    def setUp(self):
        cache.clear()

    def _repeated(self, path):
        self.client.get(path)  # first visit: creates rows, fills caches
        with CaptureQueriesContext(connection) as queries:
            response = self.client.get(path)
        self.assertEqual(response.status_code, 200)
        asked = Counter(query["sql"] for query in queries)
        return {sql for sql, times in asked.items() if times > 1}

    def test_home_repeats_no_question(self):
        self.client.force_login(
            _make_member("pages@example.com"),
            backend="django.contrib.auth.backends.ModelBackend",
        )
        self.assertEqual(self._repeated("/en/dashboard/"), set())

    @override_settings(CRUSH_CONNECT_LAUNCHED=True)
    def test_connect_hub_repeats_no_member_check(self):
        _login_eligible(self.client, _make_user(username="hub"))
        repeated = self._repeated("/en/crush-connect/home/")
        for table in (
            "socialaccount_socialaccount",
            "socialaccount_socialtoken",
            "auth_group",
            "crush_lu_eventregistration",
            "crush_lu_userblock",
            "crush_lu_confirmedencounter",
            "crush_lu_profilephotoreviewstate",
            "crush_lu_premiummembership",
        ):
            with self.subTest(table=table):
                self.assertEqual(
                    [sql for sql in repeated if f' FROM "{table}" ' in sql], []
                )
