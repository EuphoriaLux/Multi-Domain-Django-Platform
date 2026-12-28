"""
Interactive Journey System Views - "The Wonderland of You"

This module handles all views related to the personalized journey experience.
"""

from django.shortcuts import render, redirect, get_object_or_404
from django.contrib import messages
from django.http import HttpResponse
from django.utils import timezone
from django.utils.translation import get_language, gettext as _
from .decorators import crush_login_required
from .models import (
    JourneyConfiguration,
    JourneyChapter,
    JourneyChallenge,
    JourneyReward,
    JourneyProgress,
    ChapterProgress,
    ChallengeAttempt,
)
import logging

logger = logging.getLogger(__name__)


def render_no_journey(request, kind="journey"):
    """Plain-language page for a member without a journey (or calendar).

    One page for every "nothing here for you" case, so it never reveals
    whether a journey exists for someone else with the same name.
    """
    return render(request, "crush_lu/no_journey.html", {"kind": kind})


# The functions named ``..._state`` find out what a page shows. They return its
# context, a response that leads somewhere else, or None when there is nothing
# here for this member. The member app draws its screens from them.


def show_state(request, template, state, kind="journey"):
    if state is None:
        return render_no_journey(request, kind)
    if isinstance(state, HttpResponse):
        return state
    return render(request, template, state)


@crush_login_required
def journey_selector(request):
    """
    Journey selection view - shows all available journeys when user has multiple.
    If user has only one journey, redirects directly to that journey.
    """
    return show_state(
        request, "crush_lu/journey/journey_selector.html", selector_state(request)
    )


def selector_state(request):
    logger.info(f"🎮 journey_selector called for user: {request.user.username}")

    from .models import SpecialUserExperience

    # Only a direct linked_user link grants access (never a name match)
    special_experience = SpecialUserExperience.active_for_user(request.user)

    if not special_experience:
        return None

    # Get all active journeys for this user
    journeys = JourneyConfiguration.objects.filter(
        special_experience=special_experience, is_active=True
    ).order_by("journey_type")

    if not journeys.exists():
        # special_welcome only opens for sessions flagged at login; anyone
        # else would bounce home with "This page is not available."
        if not request.session.get("special_experience_active"):
            return None
        messages.info(request, _("Welcome! Your journey is being prepared."))
        return redirect("crush_lu:special_welcome")

    # Preserve the established shortcuts for the two built-in journeys. Custom
    # journeys need the selector so their own progress row can be selected.
    if journeys.count() == 1:
        journey = journeys.first()
        if journey.journey_type == "wonderland":
            return redirect("crush_lu:journey_map_wonderland")
        elif journey.journey_type == "advent_calendar":
            return redirect("crush_lu:advent_calendar")

    # Multiple journeys - show selection page
    journey_data = []
    for journey in journeys:
        # Get progress if exists
        progress = None
        if journey.journey_type == "custom":
            progress = JourneyProgress.objects.get_or_create(
                user=request.user, journey=journey
            )[0]
        else:
            progress = JourneyProgress.objects.filter(
                user=request.user, journey=journey
            ).first()
        completion_pct = progress.completion_percentage if progress else 0
        is_completed = progress.is_completed if progress else False

        # Determine the URL and icon for each journey type
        if journey.journey_type == "wonderland":
            url = "crush_lu:journey_map_wonderland"
            icon = "🗺️"
            description = _(
                "A magical 6-chapter adventure through the Wonderland of You"
            )
        elif journey.journey_type == "advent_calendar":
            url = "crush_lu:advent_calendar"
            icon = "🎄"
            description = _("24 doors of surprises waiting to be discovered")
        else:
            url = None
            icon = "✨"
            description = journey.journey_name

        journey_data.append(
            {
                "journey": journey,
                "url": url,
                "icon": icon,
                "description": description,
                "completion_percentage": completion_pct,
                "is_completed": is_completed,
                "journey_id": journey.pk if journey.journey_type == "custom" else None,
                "chapter_number": (
                    min(max(progress.current_chapter, 1), journey.total_chapters)
                    if progress and journey.journey_type == "custom"
                    else None
                ),
            }
        )

    return {
        "journeys": journey_data,
        "special_experience": special_experience,
    }


@crush_login_required
def journey_map(request):
    """
    Main journey entry point - redirects to journey selector.
    This maintains backwards compatibility with existing links.
    """
    return redirect("crush_lu:journey_selector")


@crush_login_required
def journey_map_wonderland(request):
    """
    Wonderland journey map view - shows visual progress through all chapters.
    """
    return show_state(
        request, "crush_lu/journey/journey_map.html", wonderland_state(request)
    )


def wonderland_state(request):
    logger.info(
        f"🎮 journey_map_wonderland called for user: {request.user.username} (first: '{request.user.first_name}', last: '{request.user.last_name}')"
    )

    # Check if user has an active journey
    try:
        # Get the user's special experience journey
        from .models import SpecialUserExperience

        # Only a direct linked_user link grants access (never a name match)
        special_experience = SpecialUserExperience.active_for_user(request.user)

        logger.info(f"Special experience found: {special_experience is not None}")

        if not special_experience:
            return None

        # Get the Wonderland journey specifically
        try:
            journey = JourneyConfiguration.objects.get(
                special_experience=special_experience,
                journey_type="wonderland",
                is_active=True,
            )
            logger.info(
                f"Wonderland journey found: {journey.journey_name}, active: {journey.is_active}"
            )
        except JourneyConfiguration.DoesNotExist:
            # No Wonderland journey - redirect to selector to show what's available
            logger.info("No Wonderland journey found - redirecting to selector")
            return redirect("crush_lu:journey_selector")

        # Get or create journey progress
        journey_progress, created = JourneyProgress.objects.get_or_create(
            user=request.user, journey=journey
        )

        if created:
            logger.info(
                f"🎮 Started new journey for {request.user.username}: {journey.journey_name}"
            )

        # Get all chapters with completion status
        chapters = journey.chapters.all().order_by("chapter_number")

        # Build chapter data with progress
        chapter_data = []
        for chapter in chapters:
            # Get chapter progress if exists
            try:
                chapter_progress = ChapterProgress.objects.get(
                    journey_progress=journey_progress, chapter=chapter
                )
                is_completed = chapter_progress.is_completed
                points_earned = chapter_progress.points_earned
            except ChapterProgress.DoesNotExist:
                is_completed = False
                points_earned = 0

            # Determine if chapter is unlocked
            if chapter.chapter_number == 1:
                is_unlocked = True
            elif chapter.requires_previous_completion:
                # Check if previous chapter is completed
                try:
                    previous_chapter = chapters.get(
                        chapter_number=chapter.chapter_number - 1
                    )
                    previous_progress = ChapterProgress.objects.get(
                        journey_progress=journey_progress, chapter=previous_chapter
                    )
                    is_unlocked = previous_progress.is_completed
                except (JourneyChapter.DoesNotExist, ChapterProgress.DoesNotExist):
                    is_unlocked = False
            else:
                is_unlocked = True

            chapter_data.append(
                {
                    "chapter": chapter,
                    "is_completed": is_completed,
                    "is_unlocked": is_unlocked,
                    "is_current": chapter.chapter_number
                    == journey_progress.current_chapter,
                    "points_earned": points_earned,
                }
            )

        return {
            "journey": journey,
            "journey_progress": journey_progress,
            "chapters": chapter_data,
            "completion_percentage": journey_progress.completion_percentage,
        }

    except Exception as e:
        logger.error(f"❌ Error loading journey map: {e}", exc_info=True)
        messages.error(
            request,
            _(
                "An error occurred loading your journey. Please contact support if this persists."
            ),
        )
        # For special journey users, redirect to home, not dashboard
        # They may not have a regular Crush profile
        return redirect("crush_lu:home")


@crush_login_required
def chapter_view(request, chapter_number):
    """
    Display a specific chapter with its story and challenges.
    """
    return show_state(
        request,
        "crush_lu/journey/chapter_view.html",
        chapter_state(request, chapter_number),
    )


def chapter_state(request, chapter_number):
    journey_id = request.GET.get("journey_id")
    try:
        if journey_id:
            # Scope explicit custom-journey links to a progress row the current
            # user can access. Never trust a raw journey ID as authorization.
            try:
                journey_id = int(journey_id)
            except (TypeError, ValueError):
                journey_id = None
            journey_progress = (
                JourneyProgress.accessible_to(request.user)
                .filter(
                    journey_id=journey_id,
                    journey__journey_type="custom",
                )
                .first()
                if journey_id is not None
                else None
            )
            if journey_progress is None:
                return None
        else:
            journey_progress = JourneyProgress.wonderland_for(request.user)

        if not journey_progress:
            return None

        # Get the chapter
        chapter = get_object_or_404(
            JourneyChapter,
            journey=journey_progress.journey,
            chapter_number=chapter_number,
        )

        # Check if chapter is unlocked
        if chapter.requires_previous_completion and chapter.chapter_number > 1:
            previous_chapter = JourneyChapter.objects.get(
                journey=journey_progress.journey, chapter_number=chapter_number - 1
            )
            try:
                previous_progress = ChapterProgress.objects.get(
                    journey_progress=journey_progress, chapter=previous_chapter
                )
                if not previous_progress.is_completed:
                    messages.warning(
                        request,
                        _("Please complete Chapter %(chapter)s first.")
                        % {"chapter": chapter_number - 1},
                    )
                    return redirect(
                        "crush_lu:journey_selector"
                        if journey_id
                        else "crush_lu:journey_map"
                    )
            except ChapterProgress.DoesNotExist:
                messages.warning(
                    request,
                    _("Please complete Chapter %(chapter)s first.")
                    % {"chapter": chapter_number - 1},
                )
                return redirect(
                    "crush_lu:journey_selector"
                    if journey_id
                    else "crush_lu:journey_map"
                )

        # Get or create chapter progress
        chapter_progress, created = ChapterProgress.objects.get_or_create(
            journey_progress=journey_progress, chapter=chapter
        )

        # Get all challenges for this chapter
        challenges = chapter.challenges.all().order_by("challenge_order")

        # Get challenge attempts
        challenge_attempts = {}
        for attempt in chapter_progress.attempts.filter(is_correct=True):
            challenge_attempts[attempt.challenge_id] = attempt

        # Get rewards
        rewards = chapter.rewards.all()

        # Check if chapter is completed
        all_challenges_correct = all(
            challenge.id in challenge_attempts for challenge in challenges
        )

        if (
            all_challenges_correct
            and challenges.exists()
            and not chapter_progress.is_completed
        ):
            # Mark chapter as completed
            chapter_progress.is_completed = True
            chapter_progress.completed_at = timezone.now()
            chapter_progress.save()

            # Update journey progress
            journey_progress.current_chapter = max(
                journey_progress.current_chapter, chapter_number + 1
            )
            journey_progress.save()

            logger.info(
                f"✅ {request.user.username} completed Chapter {chapter_number}"
            )

        return {
            "chapter": chapter,
            "chapter_progress": chapter_progress,
            "journey_progress": journey_progress,
            "challenges": challenges,
            "challenge_attempts": challenge_attempts,
            "rewards": rewards,
            "is_completed": chapter_progress.is_completed,
            "journey_query": (
                f"?journey_id={journey_progress.journey_id}"
                if journey_progress.journey.journey_type == "custom"
                else ""
            ),
        }

    except Exception as e:
        logger.error(f"❌ Error loading chapter {chapter_number}: {e}", exc_info=True)
        messages.error(
            request,
            _(
                "An error occurred loading Chapter %(chapter)s. Please try again or contact support."
            )
            % {"chapter": chapter_number},
        )
        return redirect(
            "crush_lu:journey_selector" if journey_id else "crush_lu:journey_map"
        )


def _validate_timeline_structure(challenge, options, lang):
    """
    Validate timeline event structure and detect issues.

    Args:
        challenge: JourneyChallenge instance
        options: options dictionary to validate
        lang: Language code being checked

    Returns:
        dict with keys: is_valid, structure_type, warnings
    """
    result = {"is_valid": False, "structure_type": None, "warnings": []}

    if not options or not isinstance(options, dict):
        result["warnings"].append(f"No valid options dict for {lang}")
        return result

    # Check for clean structure
    if "events" in options:
        if isinstance(options["events"], list):
            result["is_valid"] = True
            result["structure_type"] = "clean"

            # Validate event objects
            for idx, event in enumerate(options["events"]):
                if not isinstance(event, dict):
                    result["warnings"].append(
                        f"Event {idx} in {lang} is not a dict: {type(event)}"
                    )
                elif not all(
                    k.startswith("title_") or k.startswith("description_")
                    for k in event.keys()
                ):
                    # Check for missing required fields
                    has_title = any(k.startswith("title_") for k in event.keys())
                    if not has_title:
                        result["warnings"].append(
                            f"Event {idx} in {lang} missing title fields"
                        )
        else:
            result["warnings"].append(
                f"'events' key in {lang} is not a list: {type(options['events'])}"
            )

    # Check for legacy nested structure
    nested_keys = [k for k in options.keys() if k.startswith("events_")]
    if nested_keys:
        result["structure_type"] = "legacy_nested"
        result["warnings"].append(
            f"LEGACY FORMAT DETECTED in {lang}: Found nested keys {nested_keys}. "
            "Consider migrating to clean structure with {'events': [...]}"
        )

        # Validate nested events
        for key in nested_keys:
            if not isinstance(options[key], list):
                result["warnings"].append(
                    f"Nested key '{key}' in {lang} is not a list: {type(options[key])}"
                )

    # Mixed structure warning
    if "events" in options and nested_keys:
        result["warnings"].append(
            f"MIXED STRUCTURE in {lang}: Both 'events' and nested 'events_*' keys found. "
            "This may cause unpredictable fallback behavior."
        )

    return result


def _get_timeline_events_with_fallback(challenge, requested_lang="en"):
    """
    Extract timeline events with multi-language fallback.

    Handles:
    1. Clean structure: {'events': [...]} in options_{lang}
    2. Legacy nested: {'events_de': [...], 'events_en': [...]} inside single options
    3. Empty options: fallback to other languages

    Args:
        challenge: JourneyChallenge instance
        requested_lang: Language code ('en', 'de', 'fr')

    Returns:
        List of event dictionaries for timeline display
    """
    from .utils.i18n import get_supported_language_codes

    supported_languages = get_supported_language_codes()
    fallback_order = [requested_lang] + [
        lang for lang in supported_languages if lang != requested_lang
    ]

    # Track validation warnings
    all_warnings = []

    for lang in fallback_order:
        # Access language-specific field directly (bypass modeltranslation)
        options = getattr(challenge, f"options_{lang}", None)

        if not options or not isinstance(options, dict):
            continue

        # Validate structure
        validation = _validate_timeline_structure(challenge, options, lang)
        all_warnings.extend(validation["warnings"])

        # Clean structure: {'events': [...]}
        if "events" in options and options["events"]:
            if validation["structure_type"] == "legacy_nested":
                logger.warning(
                    f"Timeline challenge {challenge.id}: Using 'events' from legacy structure in {lang}. "
                    f"Warnings: {validation['warnings']}"
                )
            if lang != requested_lang:
                logger.debug(
                    f"Timeline challenge {challenge.id}: using {lang} fallback "
                    f"(requested: {requested_lang})"
                )
            return options["events"]

        # Legacy nested structure: try requested lang key first
        events_key = f"events_{requested_lang}"
        if events_key in options and options[events_key]:
            logger.warning(
                f"Timeline challenge {challenge.id}: Using LEGACY nested structure '{events_key}'. "
                "Consider migrating to clean {'events': [...]} format."
            )
            return options[events_key]

        # Try any available nested key
        for fb_lang in fallback_order:
            nested_key = f"events_{fb_lang}"
            if nested_key in options and options[nested_key]:
                logger.warning(
                    f"Timeline challenge {challenge.id}: Using LEGACY nested structure '{nested_key}' as fallback. "
                    "Consider migrating to clean {'events': [...]} format."
                )
                return options[nested_key]

    # Log all accumulated warnings
    if all_warnings:
        logger.error(
            f"Timeline challenge {challenge.id}: Structure validation warnings:\n"
            + "\n".join(f"  - {w}" for w in all_warnings)
        )

    logger.error(
        f"Timeline challenge {challenge.id}: No valid events found in any language. "
        f"Checked languages: {fallback_order}"
    )
    return []


# The kinds of challenges and rewards that can be shown.
CHALLENGE_PAGES = {
    "multiple_choice",
    "open_text",
    "riddle",
    "timeline_sort",
    "word_scramble",
    "would_you_rather",
}
REWARD_PAGES = {
    "certificate",
    "future_letter",
    "photo_reveal",
    "photo_slideshow",
    "poem",
    "video_message",
    "voice_message",
}


@crush_login_required
def challenge_view(request, chapter_number, challenge_id):
    """
    Display and handle a specific challenge.
    """
    state = challenge_state(request, chapter_number, challenge_id)
    kind = state["challenge"].challenge_type if isinstance(state, dict) else None
    return show_state(request, f"crush_lu/journey/challenges/{kind}.html", state)


def challenge_state(request, chapter_number, challenge_id):
    journey_query = ""
    try:
        accessible = JourneyProgress.accessible_to(request.user)
        if not accessible.exists():
            return None

        # The challenge must sit in this chapter of one of the user's journeys
        challenge = get_object_or_404(
            JourneyChallenge.objects.select_related("chapter__journey"),
            id=challenge_id,
            chapter__chapter_number=chapter_number,
            chapter__journey__in=accessible.values("journey"),  # SECURITY
        )
        chapter = challenge.chapter
        if challenge.challenge_type not in CHALLENGE_PAGES:
            raise LookupError(f"No page for a {challenge.challenge_type}")

        # The progress row of the challenge's own journey, not the oldest row
        journey_progress = accessible.get(journey=chapter.journey)
        journey_query = (
            f"?journey_id={journey_progress.journey_id}"
            if journey_progress.journey.journey_type == "custom"
            else ""
        )

        # Get chapter progress
        chapter_progress = get_object_or_404(
            ChapterProgress, journey_progress=journey_progress, chapter=chapter
        )

        # Check if already completed
        existing_attempt = ChallengeAttempt.objects.filter(
            chapter_progress=chapter_progress, challenge=challenge, is_correct=True
        ).first()

        context = {
            "chapter": chapter,
            "chapter_progress": chapter_progress,
            "challenge": challenge,
            "existing_attempt": existing_attempt,
            "journey_progress": journey_progress,
            "journey_query": journey_query,
        }

        # Get current language for localized content
        current_lang = get_language() or "en"
        lang_code = current_lang[:2] if "-" in current_lang else current_lang

        # For timeline_sort challenges, get language-specific events with fallback
        if challenge.challenge_type == "timeline_sort":
            context["localized_events"] = _get_timeline_events_with_fallback(
                challenge, lang_code
            )

        # For multiple_choice challenges, use django-modeltranslation
        # challenge.options automatically returns the translated version (options_de, options_fr)
        # based on the current language activation
        if challenge.challenge_type == "multiple_choice" and challenge.options:
            context["localized_options"] = challenge.options

        return context

    except Exception as e:
        logger.error(
            f"❌ Error loading challenge {challenge_id} in chapter {chapter_number}: {e}",
            exc_info=True,
        )
        messages.error(
            request, _("An error occurred loading this challenge. Please try again.")
        )
        # Redirect back to chapter view so user can try another challenge
        return redirect(
            f"{redirect('crush_lu:chapter_view', chapter_number=chapter_number).url}{journey_query}"
        )


@crush_login_required
def reward_view(request, reward_id):
    """
    Display a reward after completing challenges.

    Security: Verifies the reward belongs to a journey the user has access to
    before displaying any content (prevents IDOR attacks).
    """
    state = reward_state(request, reward_id)
    kind = state["reward"].reward_type if isinstance(state, dict) else None
    return show_state(request, f"crush_lu/journey/rewards/{kind}.html", state)


def reward_state(request, reward_id):
    try:
        accessible = JourneyProgress.accessible_to(request.user)
        if not accessible.exists():
            return None

        # SECURITY: Fetch reward AND verify it belongs to one of the user's
        # journeys in ONE query. This prevents IDOR attacks where users guess
        # reward IDs from other journeys
        reward = get_object_or_404(
            JourneyReward.objects.select_related("chapter__journey"),
            id=reward_id,
            chapter__journey__in=accessible.values("journey"),
        )
        if reward.reward_type not in REWARD_PAGES:
            raise LookupError(f"No page for a {reward.reward_type}")

        # The progress row of the reward's own journey, not the oldest row
        journey_progress = accessible.get(journey=reward.chapter.journey)
        journey_query = (
            f"?journey_id={journey_progress.journey_id}"
            if journey_progress.journey.journey_type == "custom"
            else ""
        )

        # Check if chapter is completed
        try:
            chapter_progress = ChapterProgress.objects.get(
                journey_progress=journey_progress, chapter=reward.chapter
            )

            if not chapter_progress.is_completed:
                messages.warning(
                    request, _("Complete all challenges to unlock this reward.")
                )
                return redirect(
                    f"{redirect('crush_lu:chapter_view', chapter_number=reward.chapter.chapter_number).url}{journey_query}"
                )
        except ChapterProgress.DoesNotExist:
            messages.warning(request, _("You must complete the chapter first."))
            return redirect(
                f"{redirect('crush_lu:chapter_view', chapter_number=reward.chapter.chapter_number).url}{journey_query}"
            )

        context = {
            "reward": reward,
            "chapter": reward.chapter,
            "journey_progress": journey_progress,
            "journey_query": journey_query,
        }

        # For photo slideshows, add the list of all images as JSON for Alpine.js
        if reward.reward_type == "photo_slideshow":
            import json

            slideshow_images = reward.all_slideshow_images
            if slideshow_images:
                context["slideshow_images"] = slideshow_images
                # Escape for safe embedding in <script> tags (prevent XSS via </script>)
                json_str = json.dumps(slideshow_images)
                # Replace sequences that could break out of script tag
                json_str = json_str.replace("</", "<\\/")
                context["slideshow_images_json"] = json_str

        return context

    except Exception as e:
        logger.error(f"❌ Error loading reward {reward_id}: {e}", exc_info=True)
        messages.error(
            request, _("An error occurred loading this reward. Please try again.")
        )
        # Redirect to journey map so user can see all available rewards
        return redirect("crush_lu:journey_map")


@crush_login_required
def certificate_view(request):
    """
    Generate and display completion certificate.
    """
    return show_state(
        request, "crush_lu/journey/certificate.html", certificate_state(request)
    )


def certificate_state(request):
    try:
        # The certificate of the journey the map shows (its only link)
        journey_progress = JourneyProgress.wonderland_for(request.user)

        if not journey_progress or not journey_progress.is_completed:
            messages.warning(
                request, _("Complete the journey to unlock your certificate.")
            )
            return redirect("crush_lu:journey_map")

        # Calculate statistics
        total_chapters = journey_progress.journey.total_chapters
        total_points = journey_progress.total_points

        # Calculate time spent in human-readable format
        total_seconds = journey_progress.total_time_seconds
        hours = total_seconds // 3600
        minutes = (total_seconds % 3600) // 60

        return {
            "journey_progress": journey_progress,
            "journey": journey_progress.journey,
            "total_chapters": total_chapters,
            "total_points": total_points,
            "hours_spent": hours,
            "minutes_spent": minutes,
            "completion_date": journey_progress.completed_at,
        }

    except Exception as e:
        logger.error(
            f"❌ Error generating certificate for {request.user.username}: {e}",
            exc_info=True,
        )
        messages.error(
            request,
            _("An error occurred generating your certificate. Please contact support."),
        )
        # Redirect to journey map so user can still access the journey
        return redirect("crush_lu:journey_map")
