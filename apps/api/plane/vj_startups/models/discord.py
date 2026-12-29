# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

from django.conf import settings
from django.db import models
from django.db.models import Q
from django.utils import timezone

from plane.db.models import BaseModel


DISCORD_EVENT_PREFERENCE_FIELD_MAP = {
    "issue_assigned": "notify_issue_assigned",
    "issue_mention": "notify_issue_mention",
    "issue_comment": "notify_issue_comment",
    "issue_state_change": "notify_issue_state_change",
    "issue_completed": "notify_issue_completed",
    "issue_property_change": "notify_issue_property_change",
    "invite": "notify_invites_and_onboarding",
    "onboarding": "notify_invites_and_onboarding",
    "project_add": "notify_invites_and_onboarding",
    "reminder": "notify_reminders",
}


class UserDiscordLink(BaseModel):
    """Stores a Plane user's linked Discord account and notification preferences."""

    class DeliveryMode(models.TextChoices):
        WING_CHANNEL = "wing_channel", "Wing Channel"
        DM = "dm", "Direct Message"
        BOTH = "both", "Wing Channel & DM"

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="discord_link",
    )
    discord_user_id = models.CharField(max_length=64, null=True, blank=True, db_index=True)
    discord_username = models.CharField(max_length=255, blank=True, default="")
    dm_channel_id = models.CharField(max_length=64, blank=True, default="")
    is_enabled = models.BooleanField(default=True)
    delivery_mode = models.CharField(
        max_length=20,
        choices=DeliveryMode.choices,
        default=DeliveryMode.WING_CHANNEL,
    )

    notify_issue_assigned = models.BooleanField(default=True)
    notify_issue_mention = models.BooleanField(default=True)
    notify_issue_comment = models.BooleanField(default=True)
    notify_issue_state_change = models.BooleanField(default=True)
    notify_issue_completed = models.BooleanField(default=True)
    notify_issue_property_change = models.BooleanField(default=False)

    notify_invites_and_onboarding = models.BooleanField(default=True)
    notify_reminders = models.BooleanField(default=True)
    extra_preferences = models.JSONField(default=dict, blank=True)

    linked_at = models.DateTimeField(null=True, blank=True)
    last_notified_at = models.DateTimeField(null=True, blank=True)
    last_error = models.TextField(blank=True, default="")

    class Meta:
        verbose_name = "User Discord Link"
        verbose_name_plural = "User Discord Links"
        db_table = "vj_user_discord_links"
        constraints = [
            models.UniqueConstraint(
                fields=["discord_user_id"],
                condition=Q(discord_user_id__isnull=False, deleted_at__isnull=True),
                name="vj_user_discord_link_uid_uniq",
            ),
        ]

    def __str__(self):
        return f"{self.user.email} -> {self.discord_user_id or 'unlinked'}"

    @property
    def is_linked(self) -> bool:
        return bool(self.discord_user_id)

    def wants_channel_notifications(self) -> bool:
        return self.is_enabled and self.delivery_mode in (
            self.DeliveryMode.WING_CHANNEL,
            self.DeliveryMode.BOTH,
        )

    def wants_dm_notifications(self) -> bool:
        return self.is_linked and self.is_enabled and self.delivery_mode in (
            self.DeliveryMode.DM,
            self.DeliveryMode.BOTH,
        )

    def allows_event(self, event_type: str, *, require_link: bool = True) -> bool:
        """Return True if this user should receive Discord notifications for `event_type`."""
        if not self.is_enabled:
            return False
        if require_link and not self.is_linked:
            return False

        if event_type == "issue_completed":
            return bool(self.notify_issue_completed or self.notify_issue_state_change)

        pref_field = DISCORD_EVENT_PREFERENCE_FIELD_MAP.get(event_type)
        if pref_field:
            return bool(getattr(self, pref_field, False))

        if isinstance(self.extra_preferences, dict):
            return bool(self.extra_preferences.get(event_type, True))
        return True

    def unlink(self) -> None:
        """Clear linked Discord identity while preserving preference settings."""
        self.discord_user_id = None
        self.discord_username = ""
        self.dm_channel_id = ""
        self.linked_at = None
        self.last_error = ""
        self.save(
            update_fields=[
                "discord_user_id",
                "discord_username",
                "dm_channel_id",
                "linked_at",
                "last_error",
                "updated_at",
            ]
        )


class DiscordLinkToken(BaseModel):
    """Short-lived single-use code for self-serve linking via Discord `/link <code>`."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="discord_link_tokens",
    )
    code = models.CharField(max_length=32, unique=True, db_index=True)
    expires_at = models.DateTimeField()
    used_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        verbose_name = "Discord Link Token"
        verbose_name_plural = "Discord Link Tokens"
        db_table = "vj_discord_link_tokens"

    def __str__(self):
        return f"DiscordLinkToken({self.user_id}, expires={self.expires_at})"

    @property
    def is_expired(self) -> bool:
        return timezone.now() >= self.expires_at

    @property
    def is_valid(self) -> bool:
        return self.used_at is None and not self.is_expired
