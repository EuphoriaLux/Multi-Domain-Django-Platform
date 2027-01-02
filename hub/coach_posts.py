"""Posts coaches make themselves: the rules, the AI text and the way out.

Used by the coach page on crush.lu (``crush_lu.views_coach_posts``) and by the
Hub (``hub.views_coach_posts``). Every rule is checked here, on the server, at
the moment something is written or sent; the pages only show the result.

Rules (Tom, January 2027):
- the page and everything behind it is off until ``CoachPostSettings.enabled``;
- each coach is off, needs approval, or publishes directly
  (``CrushCoach.posting_right``);
- a coach gets ``posts_per_week`` posts from Monday to Sunday, Luxembourg time.
  A post counts from its first finished AI text or when it is sent, once,
  whatever happens to it later. Technical errors don't count;
- at most ``posts_per_day`` coach posts go out per day on each network. Later
  ones move to the next free day.

Messages for people are translated with the crush_lu catalogue.
"""

from __future__ import annotations

import json
import logging
import re
from collections import Counter
from datetime import datetime, time, timedelta, timezone as dt_timezone

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.core.files.storage import storages
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from django.utils.translation import gettext as _
from django.utils.translation import override

from crush_lu.models import CrushCoach, MeetupEvent

from . import ai_text, coach_post_image
from .buffer_service import (
    BufferDeliveryUnknown,
    BufferPartialFailure,
    BufferServiceError,
    create_buffer_update,
    delete_buffer_post,
    list_buffer_profiles,
)
from .claude_service import BRAND_VOICE
from .constants import SOCIAL_CONTENT_MAX_LENGTH
from .models import CoachPost, CoachPostSettings, SocialPost
from .social_planning import LUXEMBOURG, PLANNING_HORIZON

logger = logging.getLogger(__name__)

PLATFORMS = ("linkedin", "instagram", "facebook")
PLATFORM_NAMES = {
    "linkedin": "LinkedIn",
    "instagram": "Instagram",
    "facebook": "Facebook",
}
# Instagram's limit, the shortest of the three.
CAPTION_MAX_LENGTH = min(2200, SOCIAL_CONTENT_MAX_LENGTH)
TITLE_MAX_LENGTH = CoachPost._meta.get_field("title").max_length
# Longer than any AI answer may take (gunicorn stops a request after 120 s): a
# text still marked as being written after this was cut off.
AI_TIMEOUT = timedelta(minutes=3)
KEPT_VERSIONS = 20
HUB_URL = "https://hub.crush.lu/marketing/social/"

# "dating" and its equivalents, which Crush.lu does not use about itself.
AVOIDED_WORDS = re.compile(
    r"\b(?:speed[- ]?)?dating\b|\bsites? de rencontres?\b"
    r"|\brencontres? amoureuses?\b|\bpartnersuche\b|\bsinglebörsen?\b",
    re.IGNORECASE,
)


class CoachPostError(Exception):
    """Something the coach or the team can read and act on.

    ``message`` is always written for them, never taken from another error.
    """

    def __init__(self, message):
        super().__init__(message)
        self.message = message


# --------------------------------------------------------------------------- #
# Who may do what
# --------------------------------------------------------------------------- #


def may_create(coach, config=None) -> bool:
    """Whether this coach sees the page at all."""
    config = config or CoachPostSettings.load()
    return bool(
        config.enabled
        and coach.is_active
        and coach.posting_right != CrushCoach.POSTING_OFF
    )


def goes_out_directly(post) -> bool:
    return (
        post.coach.posting_right == CrushCoach.POSTING_DIRECT and not post.needs_review
    )


def team_members():
    """Everyone who can approve: superusers and holders of the permission."""
    permission = Q(
        user_permissions__content_type__app_label="hub",
        user_permissions__codename="manage_socialpost",
    ) | Q(
        groups__permissions__content_type__app_label="hub",
        groups__permissions__codename="manage_socialpost",
    )
    return (
        get_user_model()
        .objects.filter(is_active=True, is_staff=True)
        .filter(Q(is_superuser=True) | permission)
        .distinct()
    )


def coach_name(coach) -> str:
    user = coach.user
    return user.get_full_name() or user.first_name or user.get_username()


# --------------------------------------------------------------------------- #
# Three posts a week
# --------------------------------------------------------------------------- #


def current_week(now=None):
    """Monday of this week in Luxembourg."""
    today = (now or timezone.now()).astimezone(LUXEMBOURG).date()
    return today - timedelta(days=today.weekday())


def _counted(coach):
    """This week's posts. One whose first AI text was cut off doesn't count."""
    cut_off = Q(versions=[], ai_started_at__lt=timezone.now() - AI_TIMEOUT)
    return CoachPost.objects.filter(
        coach_id=coach.pk, counted_week=current_week()
    ).exclude(cut_off)


def used_this_week(coach) -> int:
    return _counted(coach).count()


def _count_post(post, config) -> bool:
    """Make ``post`` one of this week's posts. The settings row is locked.

    Returns whether it was newly counted, so a failure can take it back.
    """
    if post.ai_started_at and not post.versions:
        # Its only AI text was cut off, so it never counted (see ``_counted``).
        post.counted_week = None
    if post.counted_week:
        return False
    if used_this_week(post.coach) >= config.posts_per_week:
        raise CoachPostError(
            _("You have used your %(count)d posts for this week. Next one: Monday.")
            % {"count": config.posts_per_week}
        )
    post.counted_week = current_week()
    return True


def _locked(post_id):
    """(settings, post), both locked, in the one order everything uses."""
    config = CoachPostSettings.lock()
    post = (
        CoachPost.objects.select_for_update(of=("self",))
        .select_related("coach__user", "event", "social_post")
        .get(pk=post_id)
    )
    return config, post


def _check_open(post, config):
    if not may_create(post.coach, config):
        raise CoachPostError(_("Creating posts is switched off for you right now."))
    if not post.is_editable:
        raise CoachPostError(_("This post has already been sent."))
    if post.ai_started_at and post.ai_started_at > timezone.now() - AI_TIMEOUT:
        raise CoachPostError(_("The AI is still writing. Give it a moment."))


# --------------------------------------------------------------------------- #
# Events
# --------------------------------------------------------------------------- #


def linkable_events():
    """Public events that are still to come."""
    return MeetupEvent.objects.filter(
        is_published=True,
        is_cancelled=False,
        is_private_invitation=False,
        date_time__gt=timezone.now(),
    ).order_by("date_time")


def _event_facts(post) -> dict | None:
    event = post.event
    if not event:
        return None
    with override(post.language):
        return {
            "title": event.title,
            "type": str(event.get_event_type_display()),
            "date": event.date_time.astimezone(LUXEMBOURG).strftime("%A %Y-%m-%d"),
            "time": event.date_time.astimezone(LUXEMBOURG).strftime("%H:%M"),
            "venue": event.location,
            "description": event.description[:1500],
        }


# --------------------------------------------------------------------------- #
# The text
# --------------------------------------------------------------------------- #

LANGUAGE_NAMES = {"fr": "French", "de": "German", "en": "English"}
TEXT_SCHEMA = {
    "type": "object",
    "properties": {"title": {"type": "string"}, "caption": {"type": "string"}},
    "required": ["title", "caption"],
    "additionalProperties": False,
}
COACH_VOICE = BRAND_VOICE + (
    "\nYou write with a Crush Coach, who hosts these evenings. The same text must "
    'work on the coach\'s own account and on the Crush.lu accounts, so say "we" '
    "for the coaches and name nobody, not even the coach.\n"
    "If a photo is attached, use it only for the mood and the setting. Never "
    "describe, name or guess anything about the people in it."
)


def _prompt(post, instruction: str) -> str:
    parts = [
        f"Write in {LANGUAGE_NAMES[post.language]}.",
        f"The coach's idea: {json.dumps(post.idea, ensure_ascii=False)}",
    ]
    facts = _event_facts(post)
    if facts:
        parts.append(
            "The post invites people to this event. Its facts are the only ones "
            "you may state, and date and time must be exact: "
            + json.dumps(facts, ensure_ascii=False)
        )
    else:
        parts.append("No event is linked: don't mention a date, place or price.")
    if instruction:
        parts.append(
            "This is the current text:\n"
            + json.dumps(
                {"title": post.title, "caption": post.caption}, ensure_ascii=False
            )
            + "\nChange only what the coach asks for and keep the rest: "
            + json.dumps(instruction, ensure_ascii=False)
        )
    parts.append(
        "title: a short line for the picture, at most 45 characters, no emoji, no "
        "hashtag, no full stop at the end.\n"
        "caption: the text under the picture, 250 to 700 characters, short "
        "paragraphs, at most two emojis, ending with a light question or "
        "invitation and then at most three hashtags."
    )
    return "\n\n".join(parts)


def clean_title(title: str) -> str:
    return " ".join(str(title).split())[:TITLE_MAX_LENGTH].strip()


def avoided_word(post) -> str:
    """The word Crush.lu avoids, if the text has one the event title doesn't."""

    def same(word):
        return word.casefold().replace("-", " ")

    title = post.event.title if post.event else ""
    allowed = {same(word) for word in AVOIDED_WORDS.findall(title)}
    for word in AVOIDED_WORDS.findall(f"{post.title}\n{post.caption}"):
        if same(word) not in allowed:
            return word
    return ""


def _add_version(post, by: str, **extra):
    post.versions = [
        *(post.versions or []),
        {
            "by": by,
            "at": timezone.now().isoformat(),
            "title": post.title,
            "caption": post.caption,
            **extra,
        },
    ][-KEPT_VERSIONS:]


def write_with_ai(post_id, instruction: str = "") -> CoachPost:
    """First proposal, or a change to it when the post already has an AI text."""
    instruction = instruction.strip()[:300]
    with transaction.atomic():
        config, post = _locked(post_id)
        _check_open(post, config)
        is_change = bool(post.ai_model)
        newly_counted = _count_post(post, config)
        if is_change:
            if post.ai_changes >= config.ai_changes_per_post:
                raise CoachPostError(
                    _(
                        "No AI changes left for this post. You can still edit the "
                        "text yourself."
                    )
                )
            post.ai_changes += 1
        post.ai_started_at = timezone.now()
        post.save()

    try:
        photo = None
        if post.photo_for_ai:
            with post.photo.open("rb") as file:
                photo = coach_post_image.small_copy(file)
        answer, model = ai_text.write(
            ai_text.AITextRequest(
                system=COACH_VOICE,
                prompt=_prompt(post, instruction),
                schema=TEXT_SCHEMA,
                image_jpeg=photo,
            )
        )
        title = clean_title(answer["title"])
        caption = str(answer["caption"]).strip()[:CAPTION_MAX_LENGTH]
        if not title or not caption:
            raise ai_text.AITextError("The answer was empty")
    except Exception as exc:
        # Whatever went wrong, the coach pays nothing for it.
        with transaction.atomic():
            _config, post = _locked(post_id)
            post.ai_started_at = None
            if newly_counted:
                post.counted_week = None
            if is_change:
                post.ai_changes -= 1
            post.save()
        logger.exception("No AI text for coach post %s", post_id)
        raise CoachPostError(
            _(
                "The AI can't write right now. It didn't cost you anything: try "
                "again in a few minutes, or write the text yourself."
            )
        ) from exc

    with transaction.atomic():
        _config, post = _locked(post_id)
        post.title, post.caption, post.ai_model = title, caption, model
        post.ai_started_at = None
        _add_version(post, "ai", model=model, instruction=instruction)
        post.save()
    return post


def save_text(post_id, *, title: str, caption: str, crop: str) -> CoachPost:
    """What the coach typed. Free, and as often as they like."""
    with transaction.atomic():
        config, post = _locked(post_id)
        _check_open(post, config)
        # Browsers send line breaks as CR LF, which would read as a change.
        caption = caption.replace("\r\n", "\n").strip()[:CAPTION_MAX_LENGTH]
        title = clean_title(title)
        changed = (title, caption) != (post.title, post.caption)
        post.title, post.caption, post.crop = title, caption, crop
        if changed:
            _add_version(post, "coach")
        post.save()
    return post


def picture(post) -> bytes:
    with post.photo.open("rb") as file:
        return coach_post_image.render(file, post.title, post.crop)


# --------------------------------------------------------------------------- #
# Two coach posts a day on each network
# --------------------------------------------------------------------------- #


def _taken_places(exclude_id=None) -> Counter:
    """(Luxembourg day, network) of every coach post that is or may go out."""
    may_be_out = Q(status=SocialPost.Status.FAILED) & (
        ~Q(buffer_id="") | Q(buffer_delivery_uncertain=True)
    )
    places = Counter()
    rows = (
        SocialPost.objects.filter(
            coach_post__isnull=False,
            scheduled_for__gte=timezone.now() - timedelta(days=1),
        )
        .filter(~Q(status=SocialPost.Status.FAILED) | may_be_out)
        .exclude(pk=exclude_id)
        .values_list("scheduled_for", "platforms")
    )
    for when, platforms in rows:
        day = when.astimezone(LUXEMBOURG).date()
        places.update((day, platform) for platform in platforms)
    return places


def _next_free_time(when, platforms, config, exclude_id=None):
    """``when``, or the same time on the next day all networks have room."""
    taken = _taken_places(exclude_id)
    local = when.astimezone(LUXEMBOURG)
    for offset in range(PLANNING_HORIZON.days + 1):
        day = local.date() + timedelta(days=offset)
        if all(taken[day, platform] < config.posts_per_day for platform in platforms):
            if offset == 0:
                return when
            return datetime.combine(
                day, time(local.hour, local.minute), LUXEMBOURG
            ).astimezone(dt_timezone.utc)
    raise CoachPostError(_("There is no free day for a while. Try again later."))


def _publication_time(post, platforms, wanted_at, config, exclude_id=None):
    """(time, moved): when it goes out. Time None means right now."""
    now = timezone.now()
    asap = wanted_at is None or wanted_at <= now
    if not asap and wanted_at > now + PLANNING_HORIZON:
        raise CoachPostError(_("Choose a day within the next 90 days."))
    start = now if asap else wanted_at
    when = _next_free_time(start, platforms, config, exclude_id)
    moved = when != start
    if post.event_id and when >= post.event.date_time:
        raise CoachPostError(
            _(
                "There is no free place before the event starts. Choose fewer "
                "networks or an earlier day."
            )
            if moved
            else _("Choose a time before the event starts.")
        )
    return (None if asap and not moved else when), moved


# --------------------------------------------------------------------------- #
# On its way to the networks
# --------------------------------------------------------------------------- #


def _channels(platforms) -> dict[str, str]:
    """Buffer channel id -> network, one working account per chosen network."""
    try:
        profiles = list_buffer_profiles()
    except BufferServiceError as exc:
        raise CoachPostError(
            _("The publishing service can't be reached. Try again in a few minutes.")
        ) from exc
    channels = {}
    for platform in platforms:
        usable = [
            profile["id"]
            for profile in profiles
            if profile["service"] == platform
            and not profile["is_disconnected"]
            and not profile["is_locked"]
            and not profile["is_queue_paused"]
        ]
        if len(usable) != 1:
            logger.error("%s usable Buffer channels for %s", len(usable), platform)
            raise CoachPostError(
                _(
                    "The Crush.lu account on %(network)s isn't connected right now. "
                    "Untick it or try again later."
                )
                % {"network": PLATFORM_NAMES[platform]}
            )
        channels[usable[0]] = platform
    return channels


def _history(social_post, status, actor, note=""):
    entry = {
        "status": status,
        "timestamp": timezone.now().isoformat(),
        "actor": actor.get_username(),
    }
    if note:
        entry["note"] = note
    social_post.status_history = [*(social_post.status_history or []), entry]


def _publish_picture(post) -> str:
    """Copy the finished picture to the public storage; returns its URL."""
    storage = storages["crush_media"]
    path = storage.save(
        f"social/coach_{post.photo.name.rsplit('/', 1)[-1]}", ContentFile(picture(post))
    )
    CoachPost.objects.filter(pk=post.pk).update(public_image=path)
    post.public_image = path
    url = storage.url(path)
    if url.startswith("/"):
        url = f"{settings.BACKEND_BASE_URL.rstrip('/')}{url}"
    return url


def _unpublish_picture(path):
    if path:
        try:
            storages["crush_media"].delete(path)
        except Exception:
            logger.exception("Could not delete the public picture %s", path)


def _take_back(post_id, *, status, newly_counted=False, **fields):
    """Undo a sending of which nothing reached a network."""
    with transaction.atomic():
        _config, post = _locked(post_id)
        social_post, path = post.social_post, post.public_image
        post.social_post, post.public_image = None, ""
        post.status = status
        if newly_counted:
            post.counted_week = None
        for name, value in fields.items():
            setattr(post, name, value)
        post.save()
        if social_post:
            social_post.delete()
        transaction.on_commit(lambda: _unpublish_picture(path))
    return post


def _check_event(post):
    if post.event_id and not linkable_events().filter(pk=post.event_id).exists():
        raise CoachPostError(_("The linked event is over or no longer public."))


def send(post_id, *, platforms, wanted_at=None) -> tuple[CoachPost, bool]:
    """The coach sends the post to the Crush.lu accounts.

    Goes out directly or waits for the team, by the coach's right at this very
    moment. Returns the post and whether its day had to move.
    """
    platforms = [platform for platform in PLATFORMS if platform in set(platforms)]
    if not platforms:
        raise CoachPostError(_("Tick at least one network."))
    # Buffer is asked before the lock is taken, and only when it is needed.
    channels = _channels(platforms) if goes_out_directly(_reload(post_id)) else {}

    with transaction.atomic():
        config, post = _locked(post_id)
        _check_open(post, config)
        if not post.title or not post.caption:
            raise CoachPostError(_("Add a title and a text first."))
        word = avoided_word(post)
        if word:
            raise CoachPostError(
                _("We don't use “%(word)s” on the Crush.lu accounts. Rephrase it.")
                % {"word": word}
            )
        _check_event(post)
        direct = bool(channels) and goes_out_directly(post)
        if direct or wanted_at:
            when, moved = _publication_time(post, platforms, wanted_at, config)
        else:
            # Goes out the moment it is approved; its day is looked for then.
            when, moved = None, False
        newly_counted = _count_post(post, config)
        social_post = SocialPost(
            user=post.coach.user,
            source_event=post.event,
            pillar=(
                SocialPost.Pillar.PROMO
                if post.event_id
                else SocialPost.Pillar.COMMUNITY
            ),
            language=post.language,
            platforms=platforms,
            buffer_profile_ids=list(channels),
            buffer_profile_platforms=channels,
            hook=post.title,
            content=post.caption,
            generation_key=f"coach-post:{post.pk}",
            scheduled_for=when or (timezone.now() if direct else None),
            status=(
                SocialPost.Status.APPROVED
                if direct
                else SocialPost.Status.PENDING_REVIEW
            ),
            # Until Buffer has answered, nobody can know. If this request dies
            # halfway, the post stays marked and is checked instead of resent.
            buffer_delivery_uncertain=direct,
        )
        _history(
            social_post,
            social_post.status,
            post.coach.user,
            (
                "Sent by a coach with direct publication"
                if direct
                else "Sent by a coach for approval"
            ),
        )
        social_post.save()
        post.status = CoachPost.Status.SENT
        post.platforms, post.wanted_at = platforms, wanted_at
        post.social_post, post.review_comment = social_post, ""
        post.save()

    try:
        social_post.media_url = _publish_picture(post)
        SocialPost.objects.filter(pk=social_post.pk).update(
            media_url=social_post.media_url
        )
    except Exception as exc:
        logger.exception("No public picture for coach post %s", post_id)
        _take_back(post_id, status=CoachPost.Status.DRAFT, newly_counted=newly_counted)
        raise CoachPostError(
            _("The picture could not be prepared. Nothing was sent, try again.")
        ) from exc

    if direct:
        try:
            _deliver(post, when, post.coach.user)
        except NothingSent as exc:
            _take_back(
                post_id, status=CoachPost.Status.DRAFT, newly_counted=newly_counted
            )
            raise CoachPostError(exc.message) from exc
    post = _reload(post_id)
    _tell_team(post)
    return post, moved


class NothingSent(CoachPostError):
    """Buffer refused the whole post, so it can safely be tried again."""


def _deliver(post, when, actor):
    """Hand the post to Buffer: at ``when``, or right now if that is None."""
    social_post = post.social_post
    try:
        result = create_buffer_update(
            text=social_post.content,
            profile_ids=social_post.buffer_profile_ids,
            profile_platforms=social_post.buffer_profile_platforms,
            scheduled_at=when.isoformat() if when else None,
            media_url=social_post.media_url,
            media_urls=social_post.media_urls or None,
            require_resolved_platforms=True,
            share_now=when is None,
        )
        created, uncertain = result["created_profile_ids"], False
        social_post.buffer_id = result["buffer_id"]
        social_post.status = (
            SocialPost.Status.SCHEDULED if when else SocialPost.Status.PUBLISHED
        )
        note = ""
    except BufferPartialFailure as exc:
        logger.exception("Buffer took only part of coach post %s", post.pk)
        created, uncertain = exc.created_profile_ids, exc.uncertain
        social_post.buffer_id = ",".join(exc.created_post_ids)
        social_post.status = SocialPost.Status.FAILED
        note = "Buffer took only some of the networks."
    except BufferDeliveryUnknown:
        logger.exception("Unknown Buffer delivery of coach post %s", post.pk)
        created, uncertain = [], True
        social_post.status = SocialPost.Status.FAILED
        note = "Buffer did not confirm. Check there before sending it again."
    except BufferServiceError as exc:
        logger.exception("Buffer refused coach post %s", post.pk)
        raise NothingSent(
            _(
                "The publishing service refused the post, for example because its "
                "plan is full. Nothing was sent. Try again later."
            )
        ) from exc
    social_post.buffer_delivery_uncertain = uncertain
    social_post.scheduled_for = when or timezone.now()
    social_post.dispatched_platforms = [
        social_post.buffer_profile_platforms[channel] for channel in created
    ]
    _history(social_post, social_post.status, actor, note)
    social_post.save()


def _reload(post_id):
    return CoachPost.objects.select_related("coach__user", "event", "social_post").get(
        pk=post_id
    )


# --------------------------------------------------------------------------- #
# The team's side, in the Hub
# --------------------------------------------------------------------------- #


def approve(post_id, actor) -> tuple[CoachPost, bool]:
    """Publish a waiting post at the coach's time, or now if that has passed."""
    channels = _channels(_waiting(_reload(post_id)).platforms)
    with transaction.atomic():
        config, post = _locked(post_id)
        social_post = _waiting(post)
        _check_event(post)
        if set(social_post.platforms) != set(channels.values()):
            raise CoachPostError(_("This post has just changed. Reload the page."))
        when, moved = _publication_time(
            post,
            social_post.platforms,
            social_post.scheduled_for,
            config,
            exclude_id=social_post.pk,
        )
        social_post.status = SocialPost.Status.APPROVED
        social_post.scheduled_for = when or timezone.now()
        social_post.buffer_profile_ids = list(channels)
        social_post.buffer_profile_platforms = channels
        social_post.buffer_delivery_uncertain = True
        _history(social_post, social_post.status, actor)
        social_post.save()
    try:
        _deliver(post, when, actor)
    except NothingSent:
        SocialPost.objects.filter(pk=social_post.pk).update(
            status=SocialPost.Status.PENDING_REVIEW,
            scheduled_for=when,
            buffer_delivery_uncertain=False,
        )
        raise
    return _reload(post_id), moved


def _waiting(post):
    social_post = post.social_post
    if (
        post.status != CoachPost.Status.SENT
        or not social_post
        or social_post.status != SocialPost.Status.PENDING_REVIEW
    ):
        raise CoachPostError(_("This post is no longer waiting for approval."))
    return social_post


def refuse(post_id, comment: str) -> CoachPost:
    """Give a waiting post back to the coach with a word of explanation."""
    comment = comment.strip()
    if not comment:
        raise CoachPostError(_("Write a short comment for the coach."))
    with transaction.atomic():
        _config, post = _locked(post_id)
        _waiting(post)
        post = _take_back(
            post_id,
            status=CoachPost.Status.RETURNED,
            review_comment=comment,
            needs_review=True,
        )
    _tell_coach(post)
    return post


def _check_stoppable(post):
    social_post = post.social_post
    if post.status != CoachPost.Status.SENT or not social_post:
        raise CoachPostError(_("This post can no longer be stopped."))
    if social_post.status == SocialPost.Status.SCHEDULED:
        # A minute's margin: Buffer may already be sending it.
        if social_post.scheduled_for <= timezone.now() + timedelta(minutes=1):
            raise CoachPostError(_("Too late: this post is already out."))
    elif social_post.status != SocialPost.Status.PENDING_REVIEW:
        raise CoachPostError(_("This post can no longer be stopped."))
    return social_post


def cancel(post_id, *, by_team: bool, comment: str = "") -> CoachPost:
    """Stop a post that waits or is scheduled. What is out stays out."""
    social_post = _check_stoppable(_reload(post_id))
    # Buffer first and without a lock: deleting twice does no harm there.
    left = []
    for buffer_id in filter(None, social_post.buffer_id.split(",")):
        try:
            delete_buffer_post(buffer_id)
        except BufferServiceError:
            logger.exception("Buffer kept post %s", buffer_id)
            left.append(buffer_id)
    if left:
        SocialPost.objects.filter(pk=social_post.pk).update(buffer_id=",".join(left))
        raise CoachPostError(
            _(
                "The post could not be stopped on every network. Try again, or "
                "remove it in Buffer."
            )
        )
    with transaction.atomic():
        _config, post = _locked(post_id)
        if _check_stoppable(post).pk != social_post.pk:
            raise CoachPostError(_("This post has just changed. Reload the page."))
        if by_team:
            post = _take_back(
                post_id,
                status=CoachPost.Status.RETURNED,
                review_comment=comment.strip(),
                needs_review=True,
            )
        else:
            post = _take_back(post_id, status=CoachPost.Status.DRAFT)
    if by_team:
        _tell_coach(post)
    return post


# --------------------------------------------------------------------------- #
# What the coach sees
# --------------------------------------------------------------------------- #


def state(post) -> str:
    """One word for where the post is; the page and the Hub translate it."""
    if post.status != CoachPost.Status.SENT:
        return post.status
    social_post = post.social_post
    if social_post is None:
        # Deleted on the planning page, or together with its event.
        return "cancelled"
    if social_post.status == SocialPost.Status.SCHEDULED:
        return (
            "published" if social_post.scheduled_for <= timezone.now() else "scheduled"
        )
    if social_post.status == SocialPost.Status.PUBLISHED:
        return "published"
    if (
        social_post.status == SocialPost.Status.FAILED
        or social_post.buffer_delivery_uncertain
    ):
        return "problem"
    return "waiting"


def delete(post_id) -> None:
    """Forget the photo and the texts. The week's count stays as it is."""
    with transaction.atomic():
        _config, post = _locked(post_id)
        if not post.is_editable:
            raise CoachPostError(_("This post has already been sent."))
        photo, post.photo = post.photo.name, ""
        post.idea = post.title = post.caption = ""
        post.versions = [{"by": "deleted"}] if post.counted_week else []
        post.ai_started_at = None
        post.status = CoachPost.Status.DELETED
        storage = CoachPost._meta.get_field("photo").storage
        post.save()
    storage.delete(photo)


def mark_used(post_id) -> CoachPost:
    """The coach takes the post for their own account."""
    with transaction.atomic():
        config, post = _locked(post_id)
        _check_open(post, config)
        if not post.title or not post.caption:
            raise CoachPostError(_("Add a title and a text first."))
        _count_post(post, config)
        post.status = CoachPost.Status.OWN
        post.save()
    return post


# --------------------------------------------------------------------------- #
# Telling people
# --------------------------------------------------------------------------- #


def _tell(user, *, kind, subject, lines, link, button, email=True):
    """Bell and email. A failure must not undo what has just been sent."""
    from crush_lu.email_helpers import send_simple_notice
    from crush_lu.models import Notification

    try:
        Notification.objects.create(
            user=user,
            notification_type=kind,
            title=subject[:200],
            body="\n".join(lines),
            link_url=link,
        )
        if email and user.email:
            send_simple_notice(
                user, subject=subject, lines=lines, link=link, button=button
            )
    except Exception:
        logger.exception("Could not tell user %s about a coach post", user.pk)


def local_time(when) -> str:
    return when.astimezone(LUXEMBOURG).strftime("%d.%m.%Y, %H:%M")


def _tell_team(post):
    from crush_lu.utils.i18n import get_user_preferred_language

    now = state(post)
    networks = ", ".join(PLATFORM_NAMES[name] for name in post.platforms)
    for user in team_members().exclude(pk=post.coach.user_id):
        with override(get_user_preferred_language(user=user, default="en")):
            names = {"name": coach_name(post.coach)}
            when = local_time(post.social_post.scheduled_for or timezone.now())
            if now == "waiting":
                subject = _("%(name)s's post is waiting for your approval") % names
                first = _("Networks: %(networks)s") % {"networks": networks}
            elif now == "scheduled":
                subject = _("%(name)s has scheduled a post") % names
                first = _(
                    "Goes out on %(when)s on %(networks)s. You can stop it until then."
                ) % {"when": when, "networks": networks}
            elif now == "published":
                subject = _("%(name)s has published a post") % names
                first = _("Networks: %(networks)s") % {"networks": networks}
            else:
                subject = _("%(name)s's post did not go out completely") % names
                first = _("Check in Buffer what is there before you send it again.")
            _tell(
                user,
                kind="coach_post_team",
                subject=subject,
                lines=[first, post.title, post.caption],
                link=f"{HUB_URL}?post={post.social_post_id}",
                button=_("Open in the Hub"),
            )


def _tell_coach(post):
    from crush_lu.email_helpers import get_user_language_url
    from crush_lu.utils.i18n import get_user_preferred_language

    user = post.coach.user
    with override(get_user_preferred_language(user=user, default="en")):
        lines = [post.title]
        if post.review_comment:
            lines.append(
                _("Comment from the team: %(comment)s")
                % {"comment": post.review_comment}
            )
        lines.append(_("You can change it and send it again."))
        _tell(
            user,
            kind="coach_post_returned",
            subject=_("Your post was not published"),
            lines=lines,
            link=get_user_language_url(
                user, "crush_lu:coach_post_edit", None, kwargs={"post_id": post.pk}
            ),
            button=_("Open the post"),
        )
