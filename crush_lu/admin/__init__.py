"""
Crush.lu Admin Package

This package contains the admin configuration for the Crush.lu Coach Panel,
split into logical modules for better organization and maintainability.

Modules:
- filters.py: Custom admin filters (ReviewTimeFilter, etc.)
- site.py: CrushLuAdminSite custom admin site class
- special.py: SpecialUserExperienceAdmin
- profiles.py: CrushProfile, CrushCoach, ProfileSubmission admins
- events.py: MeetupEvent, EventRegistration, EventInvitation admins
- connections.py: EventConnection, ConnectionMessage admins
- activities.py: Activity voting and presentation admins
- journey.py: Journey system admins
- advent.py: Advent calendar system admins
- notifications.py: Push notification admins
- preferences.py: User activity and email preference admins
- users.py: User admin classes
- referrals.py: Referral code admins
- wallet.py: Wallet pass management (Apple & Google)
- pwa_devices.py: PWA device installation tracking (admin-only)
- oauth.py: OAuth state debugging (for Android PWA issues)
- passkit.py: Apple PassKit device registration tracking
"""

from django.contrib.auth.models import User

# Import the custom admin site
from hub.models import Location, PartnerOffer

from .site import crush_admin_site
from .coaching import CoachingOfferAdmin
from .coach_change import CoachChangeRequestAdmin
from .founders import FounderCampaignAdmin, FounderContributionAdmin

# Import all admin classes for re-export
from .filters import (
    ReviewTimeFilter,
    CoachAssignmentFilter,
    SubmissionWorkflowFilter,
    DaysSinceSignupFilter,
    DaysPendingApprovalFilter,
    ProfileCompletenessFilter,
    EventParticipationFilter,
)

from .special import SpecialUserExperienceAdmin

from .profiles import (
    CrushCoachAdmin,
    ProfileSubmissionProfileInline,
    CrushProfileAdmin,
    ProfileSubmissionAdmin,
    CoachSessionAdmin,
    ScreeningSlotAdmin,
    ApprovedProfile,
    ApprovedProfileAdmin,
    AwaitingReviewProfile,
    AwaitingReviewProfileAdmin,
    IncompleteProfile,
    IncompleteProfileAdmin,
    CompletedSubmission,
    CompletedSubmissionAdmin,
    InProcessSubmission,
    InProcessSubmissionAdmin,
    PendingReviewProfile,
    PendingReviewProfileAdmin,
    RevisionNeededProfile,
    RevisionNeededProfileAdmin,
    RecontactCoachProfile,
    RecontactCoachProfileAdmin,
    RejectedProfile,
    RejectedProfileAdmin,
    PremiumMembershipAdmin,
    CallAttemptAdmin,
)

from .eventbrite import EventbriteListingSyncAdmin
from .events import (
    EventRegistrationInline,
    EventInvitationInline,
    EventVotingSessionInline,
    PresentationQueueInline,
    CuratedEventGroupAdmin,
    MeetupEventAdmin,
    PartnerLookupAdmin,
    PartnerOfferLookupAdmin,
    EventRegistrationAdmin,
    EventInvitationAdmin,
    EventFeedbackAdmin,
)

from .connections import (
    EventConnectionAdmin,
    ConnectionMessageAdmin,
    EventSwipeAdmin,
    PastEventDeckOptOutAdmin,
    SwipeCampaignAdmin,
    SwipeCampaignMessageAdmin,
)

from .activities import (
    EventActivityOptionInline,
    GlobalActivityOptionAdmin,
    EventActivityOptionAdmin,
    EventActivityVoteAdmin,
    EventVotingSessionAdmin,
    PresentationQueueAdmin,
    PresentationRatingAdmin,
)

from .journey import (
    JourneyChapterInline,
    JourneyChallengeInline,
    JourneyRewardInline,
    ChapterProgressInline,
    JourneyConfigurationAdmin,
    JourneyChapterAdmin,
    JourneyChallengeAdmin,
    JourneyRewardAdmin,
    JourneyProgressAdmin,
    ChapterProgressAdmin,
    ChallengeAttemptAdmin,
    RewardProgressAdmin,
    JourneyGiftAdmin,
)

from .advent import (
    AdventDoorContentInline,
    AdventDoorInline,
    QRCodeTokenInline,
    AdventCalendarAdmin,
    AdventDoorAdmin,
    AdventDoorContentAdmin,
    AdventProgressAdmin,
    QRCodeTokenAdmin,
)

from .notifications import (
    PushSubscriptionAdmin,
    CoachPushSubscriptionAdmin,
    NotificationAdmin,
)

from .ios_app import (
    IOSAppDeviceAdmin,
    IOSNativeAuthCodeAdmin,
)

from .android_app import (
    AndroidAppDeviceAdmin,
)

from .preferences import (
    UserActivityAdmin,
    EmailPreferenceAdmin,
    ProfileReminderAdmin,
    EmailSuppressionAdmin,
    EmailBounceEventAdmin,
)

from .newsletter import (
    NewsletterAdmin,
    NewsletterRecipientAdmin,
)

from .campaigns import (
    CampaignAdmin,
    CampaignRecipientAdmin,
)

from .users import (
    CrushProfileUserInline,
    CrushCoachUserInline,
    CrushUserAdmin,
    ReturnBlockAdmin,
    UserDataConsentAdmin,
)

from .crush_spark import CrushSparkAdmin

from .referrals import (
    ReferralCodeAdmin,
    ReferralAttributionAdmin,
)

from .wallet import (
    WalletPassFilter,
    WalletPassAdmin,
    WalletPassProxy,
)

from .pwa_devices import PWADeviceInstallationAdmin

from .oauth import OAuthStateAdmin

from .passkit import PasskitDeviceRegistrationAdmin

from .site_config import CrushSiteConfigAdmin

from .event_type_banners import EventTypeBannerAdmin

from .event_polls import (
    EventPollOptionInline,
    EventPollAdmin,
    EventPollVoteAdmin,
    EventPollSuggestionAdmin,
)

from .crush_connect import (
    InterestAdmin,
    ConnectQuestionAdmin,
    ConnectQuestionWeekAdmin,
    CrushConnectMembershipAdmin,
    CrushConnectWaitlistAdmin,
    ConnectCoachPickAdmin,
    SparkPromptAdmin,
    ConnectWeekSessionAdmin,
    ConnectCycleCardAdmin,
    ConnectWeeklyRequestAdmin,
    ConnectTemporaryChatAdmin,
    ConnectChatMessageAdmin,
    ConnectCoffeeDateAdmin,
    ConnectPairExclusionAdmin,
    ConnectReportAdmin,
    ConnectCycleFeedbackAdmin,
)

from .matching import TraitAdmin, MatchScoreAdmin

from .moderation import UserReportAdmin, UserBlockAdmin, ProfilePhotoReviewLogAdmin

from .event_lobby import (
    ConfirmedEncounterAdmin,
    ConfirmedEncounterRemovalRequestAdmin,
    EventLobbyParticipationAdmin,
    EventMeetingConfirmationAdmin,
    EventMeetSignalAdmin,
)

from .real_person_check import (
    ConnectRealPersonBadgeAdmin,
    ConnectRealPersonCheckAdmin,
)

from .metrics import WeeklyMetricsSnapshotAdmin

from .payments import (
    BookingCaseAdmin,
    BookingNoticeAdmin,
    EventCheckoutCreationClaimAdmin,
    PaymentTransactionAdmin,
    PremiumPaymentRecoveryCaseAdmin,
)

from .credits import (
    CashRefundQueueFilter,
    CreditRedemptionAdmin,
    CreditRedemptionInline,
    CrushCreditAdmin,
    issue_goodwill_credit,
)

from .changelog import PatchReleaseAdmin, PatchNoteAdmin, PatchNoteInline

from .quiz import (
    QuizRoundInline,
    QuizQuestionInline,
    QuizTableMembershipInline,
    QuizRotationScheduleInline,
    QuizEventAdmin,
    QuizRoundAdmin,
    QuizQuestionAdmin,
    QuizTableAdmin,
    TableRoundScoreAdmin,
    IndividualScoreAdmin,
)

from .crush_cache import (
    CacheStationInline,
    CacheChallengeInline,
    CacheTeamMemberInline,
    CacheHuntAdmin,
    CacheStationAdmin,
    CacheChallengeAdmin,
    CacheTeamAdmin,
    CacheTeamProgressAdmin,
    CacheStationAttemptAdmin,
    CacheChallengeAttemptAdmin,
)

# Import all models for registration
from crush_lu.models import (
    EventSwipe,
    PastEventDeckOptOut,
    SwipeCampaign,
    SwipeCampaignMessage,
    PatchRelease,
    PatchNote,
    SpecialUserExperience,
    CrushCoach,
    CrushProfile,
    CrushSpark,
    ProfileSubmission,
    CoachSession,
    ScreeningSlot,
    CoachingOffer,
    CoachChangeRequest,
    FounderCampaign,
    FounderContribution,
    PremiumMembership,
    MeetupEvent,
    EventbriteListingSync,
    EventTypeBanner,
    CuratedEventGroup,
    EventRegistration,
    EventInvitation,
    EventFeedback,
    CallAttempt,
    ReturnBlock,
    UserDataConsent,
    Notification,
    EventConnection,
    ConnectionMessage,
    GlobalActivityOption,
    EventActivityOption,
    EventActivityVote,
    EventVotingSession,
    PresentationQueue,
    PresentationRating,
    JourneyConfiguration,
    JourneyChapter,
    JourneyChallenge,
    JourneyReward,
    JourneyProgress,
    ChapterProgress,
    ChallengeAttempt,
    RewardProgress,
    JourneyGift,
    AdventCalendar,
    AdventDoor,
    AdventDoorContent,
    AdventProgress,
    QRCodeToken,
    PushSubscription,
    CoachPushSubscription,
    IOSAppDevice,
    IOSNativeAuthCode,
    AndroidAppDevice,
    UserActivity,
    EmailPreference,
    ProfileReminder,
    EmailSuppression,
    EmailBounceEvent,
    ReferralCode,
    ReferralAttribution,
    PWADeviceInstallation,
    OAuthState,
    PasskitDeviceRegistration,
    CrushSiteConfig,
    Newsletter,
    NewsletterRecipient,
    Campaign,
    CampaignRecipient,
    EventPoll,
    EventPollVote,
    EventPollSuggestion,
    ConnectCoachPick,
    Interest,
    ConnectQuestion,
    ConnectQuestionWeek,
    CrushConnectMembership,
    CrushConnectWaitlist,
    SparkPrompt,
    ConnectWeekSession,
    ConnectCycleCard,
    ConnectWeeklyRequest,
    ConnectTemporaryChat,
    ConnectChatMessage,
    ConnectCoffeeDate,
    ConnectPairExclusion,
    ConnectReport,
    ConnectCycleFeedback,
    Trait,
    MatchScore,
    QuizEvent,
    QuizRound,
    QuizQuestion,
    QuizTable,
    TableRoundScore,
    IndividualScore,
    CacheHunt,
    CacheStation,
    CacheChallenge,
    CacheTeam,
    CacheTeamProgress,
    CacheStationAttempt,
    CacheChallengeAttempt,
    WeeklyMetricsSnapshot,
    EventCheckoutCreationClaim,
    PaymentTransaction,
    PremiumPaymentRecoveryCase,
    BookingCase,
    BookingNotice,
    CrushCredit,
    CreditRedemption,
    UserReport,
    UserBlock,
    ProfilePhotoReviewLog,
    EventLobbyParticipation,
    EventMeetSignal,
    EventMeetingConfirmation,
    ConfirmedEncounter,
    ConfirmedEncounterRemovalRequest,
    ConnectRealPersonBadge,
    ConnectRealPersonCheck,
)

# ============================================================================
# REGISTER ALL MODELS WITH CUSTOM ADMIN SITE
# ============================================================================

# Special User Experience
crush_admin_site.register(SpecialUserExperience, SpecialUserExperienceAdmin)

# Profile System
crush_admin_site.register(CrushCoach, CrushCoachAdmin)
crush_admin_site.register(CrushProfile, CrushProfileAdmin)
crush_admin_site.register(ApprovedProfile, ApprovedProfileAdmin)
crush_admin_site.register(AwaitingReviewProfile, AwaitingReviewProfileAdmin)
crush_admin_site.register(IncompleteProfile, IncompleteProfileAdmin)
crush_admin_site.register(PendingReviewProfile, PendingReviewProfileAdmin)
crush_admin_site.register(RevisionNeededProfile, RevisionNeededProfileAdmin)
crush_admin_site.register(RecontactCoachProfile, RecontactCoachProfileAdmin)
crush_admin_site.register(RejectedProfile, RejectedProfileAdmin)
crush_admin_site.register(ProfileSubmission, ProfileSubmissionAdmin)
crush_admin_site.register(CompletedSubmission, CompletedSubmissionAdmin)
crush_admin_site.register(InProcessSubmission, InProcessSubmissionAdmin)
crush_admin_site.register(CoachSession, CoachSessionAdmin)
crush_admin_site.register(ScreeningSlot, ScreeningSlotAdmin)
crush_admin_site.register(CoachingOffer, CoachingOfferAdmin)
crush_admin_site.register(CoachChangeRequest, CoachChangeRequestAdmin)
crush_admin_site.register(FounderCampaign, FounderCampaignAdmin)
crush_admin_site.register(FounderContribution, FounderContributionAdmin)
crush_admin_site.register(PremiumMembership, PremiumMembershipAdmin)

# Event System
crush_admin_site.register(MeetupEvent, MeetupEventAdmin)
crush_admin_site.register(EventbriteListingSync, EventbriteListingSyncAdmin)
crush_admin_site.register(EventTypeBanner, EventTypeBannerAdmin)
# Hidden, search-only: backs MeetupEventAdmin's partner/offer autocomplete.
crush_admin_site.register(Location, PartnerLookupAdmin)
crush_admin_site.register(PartnerOffer, PartnerOfferLookupAdmin)
crush_admin_site.register(CuratedEventGroup, CuratedEventGroupAdmin)
crush_admin_site.register(EventRegistration, EventRegistrationAdmin)
crush_admin_site.register(EventInvitation, EventInvitationAdmin)
crush_admin_site.register(EventFeedback, EventFeedbackAdmin)

# Payments (SumUp) — event fees and Connect Premium in one place
crush_admin_site.register(PaymentTransaction, PaymentTransactionAdmin)
crush_admin_site.register(EventCheckoutCreationClaim, EventCheckoutCreationClaimAdmin)
crush_admin_site.register(PremiumPaymentRecoveryCase, PremiumPaymentRecoveryCaseAdmin)
crush_admin_site.register(BookingCase, BookingCaseAdmin)
crush_admin_site.register(BookingNotice, BookingNoticeAdmin)

# Crush Credit — the store-credit ledger that replaced cash refunds
crush_admin_site.register(CrushCredit, CrushCreditAdmin)
crush_admin_site.register(CreditRedemption, CreditRedemptionAdmin)

# Phone Verification Call Log
crush_admin_site.register(CallAttempt, CallAttemptAdmin)

# GDPR Consent Audit
crush_admin_site.register(UserDataConsent, UserDataConsentAdmin)

# Bans and rejections kept after a member deletes (fingerprints only)
crush_admin_site.register(ReturnBlock, ReturnBlockAdmin)

# In-App Notifications (bell)
crush_admin_site.register(Notification, NotificationAdmin)

# Crush Spark System
crush_admin_site.register(CrushSpark, CrushSparkAdmin)

# Connection System
crush_admin_site.register(EventConnection, EventConnectionAdmin)
crush_admin_site.register(EventSwipe, EventSwipeAdmin)
crush_admin_site.register(SwipeCampaign, SwipeCampaignAdmin)
crush_admin_site.register(SwipeCampaignMessage, SwipeCampaignMessageAdmin)
crush_admin_site.register(PastEventDeckOptOut, PastEventDeckOptOutAdmin)
crush_admin_site.register(ConnectionMessage, ConnectionMessageAdmin)

# Activity Voting System
crush_admin_site.register(GlobalActivityOption, GlobalActivityOptionAdmin)
crush_admin_site.register(EventActivityOption, EventActivityOptionAdmin)
crush_admin_site.register(EventActivityVote, EventActivityVoteAdmin)
crush_admin_site.register(EventVotingSession, EventVotingSessionAdmin)
crush_admin_site.register(PresentationQueue, PresentationQueueAdmin)
crush_admin_site.register(PresentationRating, PresentationRatingAdmin)

# Journey System
crush_admin_site.register(JourneyConfiguration, JourneyConfigurationAdmin)
crush_admin_site.register(JourneyChapter, JourneyChapterAdmin)
crush_admin_site.register(JourneyChallenge, JourneyChallengeAdmin)
crush_admin_site.register(JourneyReward, JourneyRewardAdmin)
crush_admin_site.register(JourneyProgress, JourneyProgressAdmin)
crush_admin_site.register(ChapterProgress, ChapterProgressAdmin)
crush_admin_site.register(ChallengeAttempt, ChallengeAttemptAdmin)
crush_admin_site.register(RewardProgress, RewardProgressAdmin)
crush_admin_site.register(JourneyGift, JourneyGiftAdmin)

# Advent Calendar System
crush_admin_site.register(AdventCalendar, AdventCalendarAdmin)
crush_admin_site.register(AdventDoor, AdventDoorAdmin)
crush_admin_site.register(AdventDoorContent, AdventDoorContentAdmin)
crush_admin_site.register(AdventProgress, AdventProgressAdmin)
crush_admin_site.register(QRCodeToken, QRCodeTokenAdmin)

# Push Notifications (registered with @admin.register decorator in notifications.py,
# but we need to register them here since we're not using the decorator pattern)
crush_admin_site.register(PushSubscription, PushSubscriptionAdmin)
crush_admin_site.register(CoachPushSubscription, CoachPushSubscriptionAdmin)
crush_admin_site.register(IOSAppDevice, IOSAppDeviceAdmin)
crush_admin_site.register(IOSNativeAuthCode, IOSNativeAuthCodeAdmin)
crush_admin_site.register(AndroidAppDevice, AndroidAppDeviceAdmin)

# User Activity and Preferences
crush_admin_site.register(UserActivity, UserActivityAdmin)
crush_admin_site.register(EmailPreference, EmailPreferenceAdmin)
crush_admin_site.register(ProfileReminder, ProfileReminderAdmin)
crush_admin_site.register(EmailSuppression, EmailSuppressionAdmin)
crush_admin_site.register(EmailBounceEvent, EmailBounceEventAdmin)

# Referral System
crush_admin_site.register(ReferralCode, ReferralCodeAdmin)
crush_admin_site.register(ReferralAttribution, ReferralAttributionAdmin)

# Wallet Pass Management
crush_admin_site.register(WalletPassProxy, WalletPassAdmin)

# PWA Device Installation Tracking (Admin-only analytics)
crush_admin_site.register(PWADeviceInstallation, PWADeviceInstallationAdmin)

# OAuth State (Debugging cross-browser auth issues)
crush_admin_site.register(OAuthState, OAuthStateAdmin)

# PassKit Device Registration (Apple Wallet device tracking)
crush_admin_site.register(PasskitDeviceRegistration, PasskitDeviceRegistrationAdmin)

# Newsletter System
crush_admin_site.register(Newsletter, NewsletterAdmin)
crush_admin_site.register(NewsletterRecipient, NewsletterRecipientAdmin)

# Multi-channel Campaigns
crush_admin_site.register(Campaign, CampaignAdmin)
crush_admin_site.register(CampaignRecipient, CampaignRecipientAdmin)

# Event Polls
crush_admin_site.register(EventPoll, EventPollAdmin)
crush_admin_site.register(EventPollVote, EventPollVoteAdmin)
crush_admin_site.register(EventPollSuggestion, EventPollSuggestionAdmin)

# Site Configuration (singleton)
crush_admin_site.register(CrushSiteConfig, CrushSiteConfigAdmin)

# Crush Connect (Waitlist, catalogue, coach picks, and Connect Week)
crush_admin_site.register(CrushConnectWaitlist, CrushConnectWaitlistAdmin)
crush_admin_site.register(CrushConnectMembership, CrushConnectMembershipAdmin)
crush_admin_site.register(SparkPrompt, SparkPromptAdmin)
crush_admin_site.register(Interest, InterestAdmin)
crush_admin_site.register(ConnectCoachPick, ConnectCoachPickAdmin)
crush_admin_site.register(ConnectQuestion, ConnectQuestionAdmin)
crush_admin_site.register(ConnectQuestionWeek, ConnectQuestionWeekAdmin)
crush_admin_site.register(ConnectWeekSession, ConnectWeekSessionAdmin)
crush_admin_site.register(ConnectCycleCard, ConnectCycleCardAdmin)
crush_admin_site.register(ConnectWeeklyRequest, ConnectWeeklyRequestAdmin)
crush_admin_site.register(ConnectTemporaryChat, ConnectTemporaryChatAdmin)
crush_admin_site.register(ConnectChatMessage, ConnectChatMessageAdmin)
crush_admin_site.register(ConnectCoffeeDate, ConnectCoffeeDateAdmin)
crush_admin_site.register(ConnectPairExclusion, ConnectPairExclusionAdmin)
crush_admin_site.register(ConnectReport, ConnectReportAdmin)
crush_admin_site.register(ConnectCycleFeedback, ConnectCycleFeedbackAdmin)

# Trust & Safety (peer reporting + blocking + photo review)
crush_admin_site.register(UserReport, UserReportAdmin)
crush_admin_site.register(UserBlock, UserBlockAdmin)
crush_admin_site.register(ProfilePhotoReviewLog, ProfilePhotoReviewLogAdmin)

# Connect real-person check (superuser-only oversight + revoke)
crush_admin_site.register(ConnectRealPersonCheck, ConnectRealPersonCheckAdmin)
crush_admin_site.register(ConnectRealPersonBadge, ConnectRealPersonBadgeAdmin)

# Event Lobby (read-only oversight)
crush_admin_site.register(EventLobbyParticipation, EventLobbyParticipationAdmin)
crush_admin_site.register(EventMeetSignal, EventMeetSignalAdmin)
crush_admin_site.register(EventMeetingConfirmation, EventMeetingConfirmationAdmin)
crush_admin_site.register(ConfirmedEncounter, ConfirmedEncounterAdmin)
crush_admin_site.register(
    ConfirmedEncounterRemovalRequest,
    ConfirmedEncounterRemovalRequestAdmin,
)

# Matching System
crush_admin_site.register(Trait, TraitAdmin)
crush_admin_site.register(MatchScore, MatchScoreAdmin)

# Live Quiz System
crush_admin_site.register(QuizEvent, QuizEventAdmin)
crush_admin_site.register(QuizRound, QuizRoundAdmin)
crush_admin_site.register(QuizQuestion, QuizQuestionAdmin)
crush_admin_site.register(QuizTable, QuizTableAdmin)
crush_admin_site.register(IndividualScore, IndividualScoreAdmin)
crush_admin_site.register(TableRoundScore, TableRoundScoreAdmin)

# Crush Cache Scavenger Hunt System
crush_admin_site.register(CacheHunt, CacheHuntAdmin)
crush_admin_site.register(CacheStation, CacheStationAdmin)
crush_admin_site.register(CacheChallenge, CacheChallengeAdmin)
crush_admin_site.register(CacheTeam, CacheTeamAdmin)
crush_admin_site.register(CacheTeamProgress, CacheTeamProgressAdmin)
crush_admin_site.register(CacheStationAttempt, CacheStationAttemptAdmin)
crush_admin_site.register(CacheChallengeAttempt, CacheChallengeAttemptAdmin)

# Weekly KPI Snapshots (generated by the send_weekly_kpis command)
crush_admin_site.register(WeeklyMetricsSnapshot, WeeklyMetricsSnapshotAdmin)

# Changelog / Patch Notes
crush_admin_site.register(PatchRelease, PatchReleaseAdmin)
crush_admin_site.register(PatchNote, PatchNoteAdmin)

# Register User model with crush_admin_site for proper navigation
# This allows coaches to navigate to User records while staying within /crush-admin/
crush_admin_site.register(User, CrushUserAdmin)


# ============================================================================
# EXPORTS
# ============================================================================

__all__ = [
    # Admin site
    "crush_admin_site",
    # Filters
    "ReviewTimeFilter",
    "CoachAssignmentFilter",
    "SubmissionWorkflowFilter",
    "DaysSinceSignupFilter",
    "DaysPendingApprovalFilter",
    "ProfileCompletenessFilter",
    "EventParticipationFilter",
    # Special
    "SpecialUserExperienceAdmin",
    # Profiles
    "CrushCoachAdmin",
    "ProfileSubmissionProfileInline",
    "CrushProfileAdmin",
    "ProfileSubmissionAdmin",
    "CoachSessionAdmin",
    "ScreeningSlotAdmin",
    "CoachingOfferAdmin",
    "FounderCampaignAdmin",
    "FounderContributionAdmin",
    "ApprovedProfile",
    "ApprovedProfileAdmin",
    "AwaitingReviewProfile",
    "AwaitingReviewProfileAdmin",
    "IncompleteProfile",
    "IncompleteProfileAdmin",
    "CompletedSubmission",
    "CompletedSubmissionAdmin",
    "InProcessSubmission",
    "InProcessSubmissionAdmin",
    "PendingReviewProfile",
    "PendingReviewProfileAdmin",
    "RevisionNeededProfile",
    "RevisionNeededProfileAdmin",
    "RecontactCoachProfile",
    "RecontactCoachProfileAdmin",
    "RejectedProfile",
    "RejectedProfileAdmin",
    # Events
    "EventRegistrationInline",
    "EventInvitationInline",
    "EventVotingSessionInline",
    "PresentationQueueInline",
    "MeetupEventAdmin",
    "EventRegistrationAdmin",
    "EventInvitationAdmin",
    "EventFeedbackAdmin",
    "CallAttemptAdmin",
    # Crush Spark
    "CrushSparkAdmin",
    # Connections
    "EventConnectionAdmin",
    "ConnectionMessageAdmin",
    # Activities
    "EventActivityOptionInline",
    "GlobalActivityOptionAdmin",
    "EventActivityOptionAdmin",
    "EventActivityVoteAdmin",
    "EventVotingSessionAdmin",
    "PresentationQueueAdmin",
    "PresentationRatingAdmin",
    # Journey
    "JourneyChapterInline",
    "JourneyChallengeInline",
    "JourneyRewardInline",
    "ChapterProgressInline",
    "JourneyConfigurationAdmin",
    "JourneyChapterAdmin",
    "JourneyChallengeAdmin",
    "JourneyRewardAdmin",
    "JourneyProgressAdmin",
    "ChapterProgressAdmin",
    "ChallengeAttemptAdmin",
    "RewardProgressAdmin",
    "JourneyGiftAdmin",
    # Advent
    "AdventDoorContentInline",
    "AdventDoorInline",
    "QRCodeTokenInline",
    "AdventCalendarAdmin",
    "AdventDoorAdmin",
    "AdventDoorContentAdmin",
    "AdventProgressAdmin",
    "QRCodeTokenAdmin",
    # Notifications
    "PushSubscriptionAdmin",
    "CoachPushSubscriptionAdmin",
    "NotificationAdmin",
    # Preferences
    "UserActivityAdmin",
    "EmailPreferenceAdmin",
    "ProfileReminderAdmin",
    "EmailSuppressionAdmin",
    "EmailBounceEventAdmin",
    # Referrals
    "ReferralCodeAdmin",
    "ReferralAttributionAdmin",
    # Users
    "CrushProfileUserInline",
    "CrushCoachUserInline",
    "CrushUserAdmin",
    "ReturnBlockAdmin",
    "UserDataConsentAdmin",
    # Wallet
    "WalletPassFilter",
    "WalletPassAdmin",
    "WalletPassProxy",
    # PWA Devices
    "PWADeviceInstallationAdmin",
    # OAuth State (debugging)
    "OAuthStateAdmin",
    # PassKit Device Registration
    "PasskitDeviceRegistrationAdmin",
    # Newsletter
    "NewsletterAdmin",
    "NewsletterRecipientAdmin",
    # Multi-channel Campaigns
    "CampaignAdmin",
    "CampaignRecipientAdmin",
    # Site Configuration
    "CrushSiteConfigAdmin",
    "EventTypeBannerAdmin",
    # Event Polls
    "EventPollOptionInline",
    "EventPollAdmin",
    "EventPollVoteAdmin",
    "EventPollSuggestionAdmin",
    # Crush Connect
    "CrushConnectWaitlistAdmin",
    "CrushConnectMembershipAdmin",
    "InterestAdmin",
    "SparkPromptAdmin",
    "ConnectCoachPickAdmin",
    "ConnectCycleFeedbackAdmin",
    # Matching
    "TraitAdmin",
    "MatchScoreAdmin",
    # Weekly KPI Snapshots
    "WeeklyMetricsSnapshotAdmin",
    # Crush Credit
    "CrushCreditAdmin",
    "CreditRedemptionAdmin",
    "CreditRedemptionInline",
    "CashRefundQueueFilter",
    "issue_goodwill_credit",
    # Changelog / Patch Notes
    "PatchReleaseAdmin",
    "PatchNoteAdmin",
    "PatchNoteInline",
    # Live Quiz
    "QuizRoundInline",
    "QuizQuestionInline",
    "QuizTableMembershipInline",
    "QuizEventAdmin",
    "QuizRoundAdmin",
    "QuizQuestionAdmin",
    "QuizTableAdmin",
    "QuizRotationScheduleInline",
    "TableRoundScoreAdmin",
    "IndividualScoreAdmin",
    # Crush Cache
    "CacheStationInline",
    "CacheChallengeInline",
    "CacheTeamMemberInline",
    "CacheHuntAdmin",
    "CacheStationAdmin",
    "CacheChallengeAdmin",
    "CacheTeamAdmin",
    "CacheTeamProgressAdmin",
    "CacheStationAttemptAdmin",
    "CacheChallengeAttemptAdmin",
]
