# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

from __future__ import annotations

import logging
from typing import Any, Iterable

from celery import shared_task
from django.core.cache import cache

from plane.utils.exception_logger import log_exception
from plane.vj_startups.services.discord_notifications import (
    DiscordNotificationService,
    DiscordRetryableError,
)

logger = logging.getLogger("plane.worker")


@shared_task(bind=True, max_retries=3, default_retry_delay=30)
def send_discord_dm_notification(
    self,
    user_id: str,
    event_type: str,
    payload_data: dict[str, Any],
    bypass_preferences: bool = False,
    dedupe_key: str | None = None,
) -> bool:
    """Deliver a single Discord DM notification asynchronously via Celery."""
    if dedupe_key:
        cache_key = f"vj_discord_notif:{dedupe_key}"
        if not cache.add(cache_key, "1", timeout=120):
            return False

    try:
        return DiscordNotificationService.send_to_user(
            user_id=str(user_id),
            event_type=event_type,
            payload_data=payload_data,
            bypass_preferences=bypass_preferences,
        )
    except DiscordRetryableError as exc:
        logger.warning("Retryable Discord DM error for user %s: %s", user_id, exc)
        if self.request.retries < self.max_retries:
            countdown = 30 * (2**self.request.retries)
            raise self.retry(exc=exc, countdown=countdown)
        log_exception(exc, warning=True)
        return False
    except Exception as exc:
        log_exception(exc)
        return False


@shared_task(bind=True, max_retries=3, default_retry_delay=30)
def send_discord_channel_notification(
    self,
    channel_id: str,
    event_type: str,
    payload_data: dict[str, Any],
    dedupe_key: str | None = None,
) -> bool:
    """Deliver a notification embed (and optional @user pings) to a wing Discord channel."""
    if dedupe_key:
        cache_key = f"vj_discord_channel_notif:{dedupe_key}"
        if not cache.add(cache_key, "1", timeout=120):
            return False

    try:
        return DiscordNotificationService.send_to_channel(
            channel_id=str(channel_id),
            event_type=event_type,
            payload_data=payload_data,
        )
    except DiscordRetryableError as exc:
        logger.warning("Retryable Discord channel error for channel %s: %s", channel_id, exc)
        if self.request.retries < self.max_retries:
            countdown = 30 * (2**self.request.retries)
            raise self.retry(exc=exc, countdown=countdown)
        log_exception(exc, warning=True)
        return False
    except Exception as exc:
        log_exception(exc)
        return False


def enqueue_discord_notifications(
    *,
    user_ids: Iterable[str],
    event_type: str,
    payload_data: dict[str, Any],
    channel_id: str | None = None,
    dedupe_prefix: str | None = None,
) -> int:
    """
    Queue Discord DM and/or wing channel notifications for `user_ids`.
    Returns the number of Celery tasks queued.
    """
    from plane.vj_startups.services.discord_notifications import filter_discord_eligible_user_ids

    queued = 0
    if channel_id:
        channel_dedupe = f"{dedupe_prefix}:ch:{channel_id}:{event_type}" if dedupe_prefix else None
        send_discord_channel_notification.delay(
            channel_id=str(channel_id),
            event_type=event_type,
            payload_data=payload_data,
            dedupe_key=channel_dedupe,
        )
        queued += 1

    eligible_ids = filter_discord_eligible_user_ids(user_ids, event_type)
    for uid in eligible_ids:
        dedupe_key = f"{dedupe_prefix}:{uid}:{event_type}" if dedupe_prefix else None
        send_discord_dm_notification.delay(
            user_id=uid,
            event_type=event_type,
            payload_data=payload_data,
            dedupe_key=dedupe_key,
        )
        queued += 1
    return queued
