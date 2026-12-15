"""Staff and Crush Coaches are tagged traffic_type=internal for GA4's data filter."""

from django.contrib.auth.models import AnonymousUser, User
from django.template import Context, Template
from django.test import RequestFactory, TestCase

from crush_lu.models import CrushCoach


def _head(user):
    request = RequestFactory().get("/")
    request.user = user
    return Template("{% load analytics %}{% analytics_head %}").render(
        Context({"request": request, "GOOGLE_ANALYTICS_GTAG_PROPERTY_ID": "G-TEST"})
    )


class Ga4InternalTrafficTests(TestCase):
    def test_anonymous_visitor_is_not_internal(self):
        self.assertNotIn("traffic_type", _head(AnonymousUser()))

    def test_member_is_not_internal(self):
        user = User.objects.create_user("member", password="x")
        self.assertNotIn("traffic_type", _head(user))

    def test_staff_is_internal(self):
        user = User.objects.create_user("staff", password="x", is_staff=True)
        self.assertIn("'traffic_type': 'internal'", _head(user))

    def test_coach_is_internal(self):
        user = User.objects.create_user("coach", password="x")
        CrushCoach.objects.create(user=user, is_active=True)
        self.assertIn("'traffic_type': 'internal'", _head(user))
