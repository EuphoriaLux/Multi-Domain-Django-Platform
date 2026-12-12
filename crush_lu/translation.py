"""
django-modeltranslation registration for Crush.lu models.

Registers translatable fields for automatic language switching based on URL prefix.
When a user visits /de/journey/, the German content is automatically returned.
"""

from modeltranslation.translator import translator, TranslationOptions

from .models.campaigns import Campaign
from .models.coaching import CoachingOffer
from .models.founders import FounderCampaign, FounderTier
from .models.newsletter import Newsletter
from .models.profiles import CrushCoach, SpecialUserExperience
from .models.matching import Trait
from .models.site_config import CrushSiteConfig
from .models.events import EventMenuOption, MeetupEvent
from .models.event_polls import EventPoll, EventPollOption
from .models.quiz import QuizRound, QuizQuestion
from .models.crush_cache import CacheHunt, CacheStation, CacheChallenge
from .models.changelog import PatchRelease, PatchNote
from .models.crush_connect import Interest, SparkPrompt
from .models.crush_connect_questions import ConnectQuestion
from .models.journey import (
    JourneyConfiguration,
    JourneyChapter,
    JourneyChallenge,
    JourneyReward,
)


class CrushCoachTranslationOptions(TranslationOptions):
    """Translatable fields for coach profiles (bio and specializations)."""

    fields = ("bio", "specializations")


class SpecialUserExperienceTranslationOptions(TranslationOptions):
    """Translatable fields for special user welcome experience."""

    fields = ("custom_welcome_title", "custom_welcome_message")


class MeetupEventTranslationOptions(TranslationOptions):
    """Translatable fields for meetup events."""

    fields = ("title", "description", "cancellation_reason")


class EventMenuOptionTranslationOptions(TranslationOptions):
    """Translatable fields for event menu/tasting formulas."""

    fields = ("name", "description")


class JourneyConfigurationTranslationOptions(TranslationOptions):
    """Translatable fields for journey configuration."""

    fields = ("journey_name", "final_message")


class JourneyChapterTranslationOptions(TranslationOptions):
    """Translatable fields for journey chapters."""

    fields = ("title", "theme", "story_introduction", "completion_message")


class JourneyChallengeTranslationOptions(TranslationOptions):
    """
    Translatable fields for journey challenges.

    Note: 'correct_answer' and 'alternative_answers' are NOT translated
    because they contain validation logic values.

    The 'options' field IS translated because it contains display text
    for multiple choice answers that users see.
    """

    fields = ("question", "hint_1", "hint_2", "hint_3", "success_message", "options")


class JourneyRewardTranslationOptions(TranslationOptions):
    """Translatable fields for journey rewards (poems, letters, etc.)."""

    fields = ("title", "message")


class CrushSiteConfigTranslationOptions(TranslationOptions):
    """Translatable fields for site config banner."""

    fields = ("banner_message", "banner_link_text", "banner_link_url")


class CoachingOfferTranslationOptions(TranslationOptions):
    """Translatable fields for coaching offers shown on /coaching/."""

    fields = ("title", "description")


class FounderTierTranslationOptions(TranslationOptions):
    """Tier names and perks on the founders' campaign page."""

    fields = ("name", "perks")


class FounderCampaignTranslationOptions(TranslationOptions):
    """Legal lines of the founders' campaign (page and receipt)."""

    fields = ("seller_details", "vat_note")


class EventPollTranslationOptions(TranslationOptions):
    """Translatable fields for event polls."""

    fields = ("title", "description")


class EventPollOptionTranslationOptions(TranslationOptions):
    """Translatable fields for event poll options."""

    fields = ("name", "description")


class TraitTranslationOptions(TranslationOptions):
    """Translatable fields for matching traits (qualities and defects)."""

    fields = ("label",)


class QuizRoundTranslationOptions(TranslationOptions):
    """Translatable fields for quiz rounds."""

    fields = ("title",)


class QuizQuestionTranslationOptions(TranslationOptions):
    """Translatable fields for quiz questions.

    The 'choices' JSONField is translated because it contains display text
    (answer options) that participants see. Same pattern as JourneyChallenge.options.
    The 'correct_answer' is translated for open-ended reference answers.
    """

    fields = ("text", "choices", "correct_answer")


class CacheHuntTranslationOptions(TranslationOptions):
    """Translatable fields for Crush Cache hunts."""

    fields = ("title", "description")


class CacheStationTranslationOptions(TranslationOptions):
    """Translatable fields for Crush Cache stations."""

    fields = ("name", "intro_text", "completion_message")


class CacheChallengeTranslationOptions(TranslationOptions):
    """Translatable fields for Crush Cache challenges.

    Note: 'correct_answer' and 'alternative_answers' are NOT translated
    because they contain validation logic values. The 'options' field IS
    translated because it contains display text participants see. Same
    pattern as JourneyChallenge.
    """

    fields = ("question", "hint_1", "hint_2", "hint_3", "success_message", "options")


class NewsletterTranslationOptions(TranslationOptions):
    """Translatable fields for newsletters (subject, body content)."""

    fields = ("subject", "body_html", "body_text")


class CampaignTranslationOptions(TranslationOptions):
    """Translatable push-notification content for multi-channel campaigns.

    Email content is translated on the campaign's linked Newsletter; WhatsApp
    localization happens Meta-side (one template name, per-language variants).
    """

    fields = ("push_title", "push_body")


class PatchReleaseTranslationOptions(TranslationOptions):
    """Translatable fields for changelog releases."""

    fields = ("title", "hero_summary")


class PatchNoteTranslationOptions(TranslationOptions):
    """Translatable fields for individual changelog notes."""

    fields = ("title", "body")


class SparkPromptTranslationOptions(TranslationOptions):
    """Translatable fields for Crush Connect spark prompts."""

    fields = ("text",)


class InterestTranslationOptions(TranslationOptions):
    """Translatable label for Crush Connect curated interests."""

    fields = ("label",)


class ConnectQuestionTranslationOptions(TranslationOptions):
    """Translatable text for Crush Connect gate questions."""

    fields = ("text",)


# Register models with translation options
translator.register(Newsletter, NewsletterTranslationOptions)
translator.register(Campaign, CampaignTranslationOptions)
translator.register(Trait, TraitTranslationOptions)
translator.register(CrushSiteConfig, CrushSiteConfigTranslationOptions)
translator.register(CrushCoach, CrushCoachTranslationOptions)
translator.register(SpecialUserExperience, SpecialUserExperienceTranslationOptions)
translator.register(MeetupEvent, MeetupEventTranslationOptions)
translator.register(JourneyConfiguration, JourneyConfigurationTranslationOptions)
translator.register(JourneyChapter, JourneyChapterTranslationOptions)
translator.register(JourneyChallenge, JourneyChallengeTranslationOptions)
translator.register(JourneyReward, JourneyRewardTranslationOptions)
translator.register(EventPoll, EventPollTranslationOptions)
translator.register(EventPollOption, EventPollOptionTranslationOptions)
translator.register(EventMenuOption, EventMenuOptionTranslationOptions)
translator.register(QuizRound, QuizRoundTranslationOptions)
translator.register(QuizQuestion, QuizQuestionTranslationOptions)
translator.register(CacheHunt, CacheHuntTranslationOptions)
translator.register(CacheStation, CacheStationTranslationOptions)
translator.register(CacheChallenge, CacheChallengeTranslationOptions)
translator.register(PatchRelease, PatchReleaseTranslationOptions)
translator.register(PatchNote, PatchNoteTranslationOptions)
translator.register(SparkPrompt, SparkPromptTranslationOptions)
translator.register(Interest, InterestTranslationOptions)
translator.register(ConnectQuestion, ConnectQuestionTranslationOptions)
translator.register(CoachingOffer, CoachingOfferTranslationOptions)
translator.register(FounderTier, FounderTierTranslationOptions)
translator.register(FounderCampaign, FounderCampaignTranslationOptions)
