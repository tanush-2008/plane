from django.urls import path
from .views import (
    MemberLeaderboardEndpoint,
    StartupLeaderboardEndpoint,
    WingLeaderboardEndpoint,
    PublicMemberProfileEndpoint,
    PublicStartupProfileEndpoint,
    ShowcaseStartupsEndpoint,
    ShowcaseMetricsEndpoint,
    ShowcaseMembersEndpoint
)
from .views.profiles import HandleAvailabilityEndpoint, MyProfileEndpoint, PublicProfileEndpoint
from .views.admin import (
    AdminStartupEndpoint,
    AdminStartupsMetricsEndpoint,
    AdminStartupDetailEndpoint,
    AdminStartupInviteEndpoint,
    AdminWingEndpoint,
    AdminWingDetailEndpoint,
    AdminWingsMetricsEndpoint,
    AdminWingInviteEndpoint,
    AdminWingMembersEndpoint,
    AdminWingRemoveMemberEndpoint,
    AdminEventEndpoint,
    AdminEventDetailEndpoint,
    AdminClubMemberEndpoint,
    AdminClubMemberDetailEndpoint,
    AdminMicroserviceIdeasProxyEndpoint,
    AdminMicroserviceProblemsProxyEndpoint,
    AdminMicroserviceUsersProxyEndpoint,
    AdminMicroserviceUserDetailProxyEndpoint,
    AdminMicroserviceProblemVerifyProxyEndpoint,
    AdminMicroserviceIdeaVerifyProxyEndpoint
)
from .views.public_team import PublicTeamEndpoint
from .views.public_auth import (
    PublicSiteUpsertUserEndpoint,
    InternalProvisionStartupEndpoint,
)
from .views.notifications import (
    PushNotificationConfigEndpoint,
    NotificationDeviceTokenEndpoint,
)
from .views.discord import (
    UserDiscordNotificationEndpoint,
    UserDiscordLinkCodeEndpoint,
    UserDiscordLinkUsernameEndpoint,
    UserDiscordTestNotificationEndpoint,
    InternalDiscordLinkEndpoint,
    InternalDiscordUnlinkEndpoint,
    InternalDiscordPreferencesEndpoint,
    InternalDiscordWingChannelEndpoint,
    InternalDiscordIssueActionEndpoint,
)

urlpatterns = [
    # Admin
    path("admin/startups/", AdminStartupEndpoint.as_view(), name="admin-startups"),
    path("admin/startups/<str:slug>/", AdminStartupDetailEndpoint.as_view(), name="admin-startup-detail"),
    path("admin/startups/<str:slug>/invite/", AdminStartupInviteEndpoint.as_view(), name="admin-startup-invite"),
    path("admin/wings/", AdminWingEndpoint.as_view(), name="admin-wings"),
    path("admin/wings/metrics/", AdminWingsMetricsEndpoint.as_view(), name="admin-wings-metrics"),
    path("admin/wings/<str:slug>/", AdminWingDetailEndpoint.as_view(), name="admin-wing-detail"),
    path("admin/wings/<str:slug>/members/", AdminWingMembersEndpoint.as_view(), name="admin-wing-members"),
    path(
        "admin/wings/<str:slug>/members/<uuid:user_id>/",
        AdminWingRemoveMemberEndpoint.as_view(),
        name="admin-wing-remove-member",
    ),
    path("admin/wings/<str:slug>/invite/", AdminWingInviteEndpoint.as_view(), name="admin-wing-invite"),
    path("admin/metrics/", AdminStartupsMetricsEndpoint.as_view(), name="admin-metrics"),
    path("admin/events/", AdminEventEndpoint.as_view(), name="admin-events"),
    path("admin/events/<uuid:pk>/", AdminEventDetailEndpoint.as_view(), name="admin-event-detail"),
    path("admin/members/", AdminClubMemberEndpoint.as_view(), name="admin-club-members"),
    path("admin/members/<uuid:pk>/", AdminClubMemberDetailEndpoint.as_view(), name="admin-club-member-detail"),

    # Microservice proxy routes
    path(
        "admin/microservice/ideas/", AdminMicroserviceIdeasProxyEndpoint.as_view(), name="admin-microservice-ideas"
    ),
    path(
        "admin/microservice/problems/",
        AdminMicroserviceProblemsProxyEndpoint.as_view(),
        name="admin-microservice-problems",
    ),
    path(
        "admin/microservice/users/", AdminMicroserviceUsersProxyEndpoint.as_view(), name="admin-microservice-users"
    ),
    path(
        "admin/microservice/users/<str:pk>/",
        AdminMicroserviceUserDetailProxyEndpoint.as_view(),
        name="admin-microservice-user-detail",
    ),
    path(
        "admin/microservice/problems/<str:pk>/verify/",
        AdminMicroserviceProblemVerifyProxyEndpoint.as_view(),
        name="admin-microservice-problem-verify",
    ),
    path(
        "admin/microservice/ideas/<str:pk>/verify/",
        AdminMicroserviceIdeaVerifyProxyEndpoint.as_view(),
        name="admin-microservice-idea-verify",
    ),

    # Public site (vjstartups-main-website) internal auth bridge
    path("public-auth/upsert-user/", PublicSiteUpsertUserEndpoint.as_view(), name="public-auth-upsert-user"),
    path("internal/provision-startup/", InternalProvisionStartupEndpoint.as_view(), name="internal-provision-startup"),

    # Leaderboards
    path("leaderboards/members/", MemberLeaderboardEndpoint.as_view(), name="leaderboard-members"),
    path("leaderboards/startups/", StartupLeaderboardEndpoint.as_view(), name="leaderboard-startups"),
    path("leaderboards/wings/", WingLeaderboardEndpoint.as_view(), name="leaderboard-wings"),

    # Public team directory (for the public site's team page)
    path("public/team/", PublicTeamEndpoint.as_view(), name="public-team"),

    # Public Profiles
    path("public/profiles/<str:handle>/", PublicProfileEndpoint.as_view(), name="public-profile"),
    path("public/members/<str:slug>/", PublicMemberProfileEndpoint.as_view(), name="public-member-profile"),
    path("public/startups/<str:slug>/", PublicStartupProfileEndpoint.as_view(), name="public-startup-profile"),

    # A signed-in member's own public-profile settings
    path("profile/me/", MyProfileEndpoint.as_view(), name="my-profile"),
    path("profile/handle-available/", HandleAvailabilityEndpoint.as_view(), name="profile-handle-available"),

    # Showcase
    path("showcase/startups/", ShowcaseStartupsEndpoint.as_view(), name="showcase-startups"),
    path("showcase/metrics/", ShowcaseMetricsEndpoint.as_view(), name="showcase-metrics"),
    path("showcase/members/", ShowcaseMembersEndpoint.as_view(), name="showcase-members"),

    # Live WebSocket & FCM Push Notifications
    path("notifications/push-config/", PushNotificationConfigEndpoint.as_view(), name="notifications-push-config"),
    path("notifications/push-tokens/", NotificationDeviceTokenEndpoint.as_view(), name="notifications-push-tokens"),

    # Discord Notifications & Bot Bridge
    path("users/me/discord/", UserDiscordNotificationEndpoint.as_view(), name="user-discord-settings"),
    path("users/me/discord/link-code/", UserDiscordLinkCodeEndpoint.as_view(), name="user-discord-link-code"),
    path(
        "users/me/discord/link-username/",
        UserDiscordLinkUsernameEndpoint.as_view(),
        name="user-discord-link-username",
    ),
    path("users/me/discord/test/", UserDiscordTestNotificationEndpoint.as_view(), name="user-discord-test"),
    path("internal/discord/link/", InternalDiscordLinkEndpoint.as_view(), name="internal-discord-link"),
    path("internal/discord/unlink/", InternalDiscordUnlinkEndpoint.as_view(), name="internal-discord-unlink"),
    path(
        "internal/discord/preferences/",
        InternalDiscordPreferencesEndpoint.as_view(),
        name="internal-discord-preferences",
    ),
    path(
        "internal/discord/wing-channel/",
        InternalDiscordWingChannelEndpoint.as_view(),
        name="internal-discord-wing-channel",
    ),
    path(
        "internal/discord/issue-action/",
        InternalDiscordIssueActionEndpoint.as_view(),
        name="internal-discord-issue-action",
    ),
]
