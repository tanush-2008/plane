# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

from django.conf import settings
from django.db import models

from plane.db.models import BaseModel


class NotificationDeviceToken(BaseModel):
    """Stores a user's browser/device FCM registration token for background push alerts."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="notification_device_tokens",
    )
    token = models.CharField(max_length=512, unique=True)
    device_type = models.CharField(max_length=32, default="web")
    user_agent = models.CharField(max_length=255, blank=True, default="")
    is_active = models.BooleanField(default=True)
    last_seen_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Notification Device Token"
        verbose_name_plural = "Notification Device Tokens"
        db_table = "vj_notification_device_tokens"
        indexes = [
            models.Index(fields=["user", "is_active"], name="vj_notif_token_user_idx"),
        ]

    def __str__(self):
        return f"{self.user_id} ({self.device_type})"
