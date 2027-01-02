"""The Hub's side of the coaches' posts: who may post, and what goes out.

The Hub is in French, so the messages of ``hub.coach_posts`` are too.
"""

from django.http import Http404
from django.utils.translation import override
from rest_framework import serializers, status
from rest_framework.response import Response
from rest_framework.views import APIView

from crush_lu.models import CrushCoach

from . import coach_posts
from .models import CoachPost, CoachPostSettings
from .permissions import CanManageSocial
from .serializers import SocialPostSerializer


class CoachPostSettingsSerializer(serializers.ModelSerializer):
    posts_per_week = serializers.IntegerField(min_value=1, max_value=21, required=False)
    ai_changes_per_post = serializers.IntegerField(
        min_value=0, max_value=20, required=False
    )
    posts_per_day = serializers.IntegerField(min_value=1, max_value=10, required=False)

    class Meta:
        model = CoachPostSettings
        fields = ["enabled", "posts_per_week", "ai_changes_per_post", "posts_per_day"]


def _coach_payload(coach):
    return {
        "id": str(coach.pk),
        "name": coach_posts.coach_name(coach),
        "posting_right": coach.posting_right,
        "posts_this_week": coach_posts.used_this_week(coach),
    }


class CoachPostSettingsView(APIView):
    """The switch, the limits and every active coach with their right."""

    permission_classes = [CanManageSocial]

    def _payload(self):
        coaches = CrushCoach.objects.filter(is_active=True).select_related("user")
        return {
            "settings": CoachPostSettingsSerializer(CoachPostSettings.load()).data,
            "coaches": sorted(
                map(_coach_payload, coaches), key=lambda coach: coach["name"].casefold()
            ),
        }

    def get(self, request):
        return Response(self._payload())

    def patch(self, request):
        serializer = CoachPostSettingsSerializer(
            CoachPostSettings.load(), data=request.data, partial=True
        )
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(self._payload())


class CoachPostRightView(APIView):
    permission_classes = [CanManageSocial]

    def patch(self, request, coach_id):
        coach = (
            CrushCoach.objects.filter(pk=coach_id, is_active=True)
            .select_related("user")
            .first()
        )
        if coach is None:
            raise Http404
        right = request.data.get("posting_right")
        if right not in dict(CrushCoach.POSTING_CHOICES):
            return Response(
                {"posting_right": "Choose off, review or direct."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        coach.posting_right = right
        # Only this column: a save of the whole row could undo a change made at
        # the same time, and nothing that listens to coach saves needs it.
        CrushCoach.objects.filter(pk=coach.pk).update(posting_right=right)
        return Response({"coach": _coach_payload(coach)})


class _CoachPostActionView(APIView):
    """One decision about one post. 409 explains why it isn't possible."""

    permission_classes = [CanManageSocial]

    def act(self, request, post_id):
        raise NotImplementedError

    def post(self, request, post_id):
        if not CoachPost.objects.filter(pk=post_id).exists():
            raise Http404
        with override("fr"):
            try:
                post, moved = self.act(request, post_id)
            except coach_posts.CoachPostError as exc:
                return Response({"error": exc.message}, status=status.HTTP_409_CONFLICT)
        return Response(
            {
                "state": coach_posts.state(post),
                "moved": moved,
                "post": (
                    SocialPostSerializer(post.social_post).data
                    if post.social_post
                    else None
                ),
            }
        )


class CoachPostApproveView(_CoachPostActionView):
    def act(self, request, post_id):
        return coach_posts.approve(post_id, request.user)


class CoachPostRefuseView(_CoachPostActionView):
    def act(self, request, post_id):
        return coach_posts.refuse(post_id, str(request.data.get("comment", ""))), False


class CoachPostCancelView(_CoachPostActionView):
    def act(self, request, post_id):
        comment = str(request.data.get("comment", ""))
        return coach_posts.cancel(post_id, by_team=True, comment=comment), False
