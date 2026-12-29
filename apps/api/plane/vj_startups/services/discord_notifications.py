# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

from __future__ import annotations

import hmac
import logging
import os
import re
from typing import Any, Iterable
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup
from django.conf import settings
from django.utils import timezone

from plane.db.models import User
from plane.vj_startups.models.discord import UserDiscordLink
from plane.vj_startups.models.extension import VJProjectExtension
from plane.vj_startups.models.organization import OrganizationMemberProfile, Wing

logger = logging.getLogger("plane.worker")

DISCORD_API_BASE_URL = "https://discord.com/api/v10"
REQUEST_TIMEOUT_SECONDS = 10

EVENT_COLORS = {
    "issue_assigned": 0x5865F2,       # Blurple
    "issue_mention": 0xEB459E,        # Fuchsia
    "issue_comment": 0x3498DB,        # Blue
    "issue_state_change": 0xF1C40F,   # Gold
    "issue_completed": 0x57F287,      # Green
    "issue_property_change": 0x95A5A6,  # Grey
    "invite": 0x9B59B6,               # Purple
    "onboarding": 0x9B59B6,
    "project_add": 0x9B59B6,
    "reminder": 0xE67E22,             # Orange
    "test": 0x57F287,                 # Green
}


class DiscordDeliveryError(Exception):
    """Non-retryable Discord delivery failure (e.g., closed DMs, missing channel, or invalid config)."""


class DiscordRetryableError(Exception):
    """Transient Discord delivery failure that Celery may retry."""


def get_discord_bot_token() -> str:
    return (os.environ.get("DISCORD_BOT_TOKEN") or os.environ.get("DISCORD_TOKEN") or "").strip()


def get_discord_bot_internal_url() -> str:
    return os.environ.get("DISCORD_BOT_INTERNAL_URL", "").strip().rstrip("/")


def get_discord_internal_token() -> str:
    return (
        os.environ.get("DISCORD_INTERNAL_TOKEN")
        or os.environ.get("PUBLIC_SITE_INTERNAL_TOKEN")
        or ""
    ).strip()


def get_default_discord_channel_id() -> str:
    return (
        os.environ.get("DISCORD_DEFAULT_CHANNEL_ID")
        or os.environ.get("REMINDER_CHANNEL_ID")
        or ""
    ).strip()


def verify_internal_token(provided_token: str | None) -> bool:
    expected = get_discord_internal_token()
    if not expected or not provided_token:
        return False
    return hmac.compare_digest(expected, provided_token.strip())


def resolve_app_base_url(origin: str | None = None) -> str:
    """Resolve the user-facing Plane web base URL for notification links."""
    if origin and origin.startswith(("http://", "https://")):
        return origin.rstrip("/")

    app_base_url = getattr(settings, "APP_BASE_URL", None)
    if app_base_url:
        app_base_path = getattr(settings, "APP_BASE_PATH", "/") or "/"
        joined = urljoin(app_base_url.rstrip("/") + "/", app_base_path.lstrip("/"))
        return joined.rstrip("/")

    web_url = getattr(settings, "WEB_URL", None)
    if web_url:
        return web_url.rstrip("/")

    return ""


def build_issue_url(
    workspace_slug: str,
    project_id: str,
    issue_id: str,
    origin: str | None = None,
) -> str:
    base = resolve_app_base_url(origin=origin)
    path = f"/{workspace_slug}/projects/{project_id}/issues/{issue_id}"
    return f"{base}{path}" if base else ""


def format_html_for_discord(html_value: str | None, max_length: int = 350) -> str:
    """Convert Plane HTML/mention markup into clean plain text for Discord embeds."""
    if not html_value:
        return ""

    try:
        soup = BeautifulSoup(str(html_value), "html.parser")
        for mention in soup.find_all("mention-component"):
            user_id = mention.get("entity_identifier")
            label = mention.get("label") or ""
            if not label and user_id:
                user = User.objects.filter(pk=user_id).only("display_name", "first_name").first()
                if user:
                    label = user.display_name or user.first_name or "user"
            mention.replace_with(f"@{label or 'user'}")
        text = soup.get_text(separator=" ", strip=True)
    except Exception:
        text = str(html_value)

    text = re.sub(r"\s+", " ", text).strip()
    if len(text) > max_length:
        return text[: max_length - 3].rstrip() + "..."
    return text


def truncate_text(value: str | None, max_length: int) -> str:
    if not value:
        return ""
    text = str(value).strip()
    if len(text) <= max_length:
        return text
    return text[: max_length - 3].rstrip() + "..."


def resolve_wing_channel_for_issue(
    project_id: str,
    candidate_user_ids: Iterable[str] | None = None,
) -> tuple[str, Wing | None]:
    """
    Resolve the target Discord channel ID for an issue/project:
    1. Project's linked Wing (`VJProjectExtension.wing`) if configured and enabled.
    2. First candidate recipient's `OrganizationMemberProfile.wing` if configured and enabled.
    3. Default fallback `DISCORD_DEFAULT_CHANNEL_ID` / `REMINDER_CHANNEL_ID` env var.
    """
    ext = VJProjectExtension.objects.filter(project_id=project_id).select_related("wing").first()
    if ext and ext.wing:
        if not ext.wing.discord_notifications_enabled:
            return "", ext.wing
        if ext.wing.discord_channel_id:
            return ext.wing.discord_channel_id.strip(), ext.wing

    normalized_ids = [str(uid) for uid in (candidate_user_ids or []) if uid]
    if normalized_ids:
        profiles = (
            OrganizationMemberProfile.objects.filter(
                user_id__in=normalized_ids,
                wing__isnull=False,
            )
            .select_related("wing")
        )
        for profile in profiles:
            wing = profile.wing
            if wing and wing.discord_notifications_enabled and wing.discord_channel_id:
                return wing.discord_channel_id.strip(), wing

    return get_default_discord_channel_id(), (ext.wing if ext else None)


def build_notification_payload(
    *,
    event_type: str,
    title: str,
    discord_user_id: str | None = None,
    channel_id: str | None = None,
    content: str = "",
    mention_user_ids: list[str] | None = None,
    description: str = "",
    url: str = "",
    fields: list[dict[str, Any]] | None = None,
    footer: str = "Plane Notifications",
    dm_channel_id: str = "",
    issue: dict[str, Any] | None = None,
    timestamp: str | None = None,
) -> dict[str, Any]:
    return {
        "discord_user_id": str(discord_user_id) if discord_user_id else None,
        "channel_id": str(channel_id) if channel_id else None,
        "dm_channel_id": dm_channel_id or None,
        "content": truncate_text(content, 2000),
        "mention_user_ids": [str(uid) for uid in (mention_user_ids or []) if str(uid).isdigit()],
        "event_type": event_type,
        "title": truncate_text(title, 256),
        "description": truncate_text(description, 2000),
        "url": url or "",
        "color": EVENT_COLORS.get(event_type, 0x5865F2),
        "fields": [
            {
                "name": truncate_text(f.get("name", ""), 256),
                "value": truncate_text(f.get("value", "-"), 1024) or "-",
                "inline": bool(f.get("inline", True)),
            }
            for f in (fields or [])[:25]
            if f.get("name")
        ],
        "footer": truncate_text(footer, 2048),
        "timestamp": timestamp or timezone.now().isoformat(),
        "issue": issue,
    }


def _build_discord_rest_message(payload: dict[str, Any]) -> dict[str, Any]:
    embed: dict[str, Any] = {
        "title": payload.get("title") or "Plane Notification",
        "color": payload.get("color", 0x5865F2),
    }
    if payload.get("description"):
        embed["description"] = payload["description"]
    if payload.get("url"):
        embed["url"] = payload["url"]
    if payload.get("fields"):
        embed["fields"] = payload["fields"]
    if payload.get("footer"):
        embed["footer"] = {"text": payload["footer"]}
    if payload.get("timestamp"):
        embed["timestamp"] = payload["timestamp"]

    body: dict[str, Any] = {"embeds": [embed]}
    if payload.get("content"):
        body["content"] = payload["content"]
    mention_ids = payload.get("mention_user_ids") or []
    if payload.get("content") or mention_ids:
        body["allowed_mentions"] = {"parse": [], "users": mention_ids}
    if payload.get("url"):
        body["components"] = [
            {
                "type": 1,
                "components": [
                    {
                        "type": 2,
                        "style": 5,
                        "label": "Open in Plane",
                        "url": payload["url"],
                    }
                ],
            }
        ]
    return body


class DiscordNotificationService:
    """Delivers Discord channel/DM notifications via apps/discord-bot HTTP API with REST v10 fallback."""

    @classmethod
    def is_configured(cls) -> bool:
        return bool(get_discord_bot_internal_url() or get_discord_bot_token())

    @classmethod
    def send_to_channel(
        cls,
        *,
        channel_id: str,
        event_type: str,
        payload_data: dict[str, Any],
    ) -> bool:
        """
        Deliver a notification embed (and optional @user pings) to a Discord server channel.
        Returns True if delivered, False if skipped or non-retryably blocked.
        Raises DiscordRetryableError for transient network / 429 / 5xx failures.
        """
        clean_channel_id = str(channel_id or "").strip()
        if not clean_channel_id or not clean_channel_id.isdigit():
            return False

        payload = build_notification_payload(
            channel_id=clean_channel_id,
            content=payload_data.get("content", ""),
            mention_user_ids=payload_data.get("mention_user_ids"),
            event_type=event_type,
            title=payload_data.get("title") or "Plane Notification",
            description=payload_data.get("description", ""),
            url=payload_data.get("url", ""),
            fields=payload_data.get("fields"),
            footer=payload_data.get("footer") or "Plane Notifications",
            issue=payload_data.get("issue"),
            timestamp=payload_data.get("timestamp"),
        )

        bot_url = get_discord_bot_internal_url()
        bot_token = get_discord_bot_token()

        if not bot_url and not bot_token:
            logger.debug(
                "Discord channel notification skipped: neither DISCORD_BOT_INTERNAL_URL nor DISCORD_BOT_TOKEN is set."
            )
            return False

        bot_error: Exception | None = None
        if bot_url:
            try:
                cls._send_via_bot_api(bot_url, payload)
                return True
            except DiscordDeliveryError as exc:
                logger.warning("Discord channel delivery rejected (%s): %s", clean_channel_id, exc)
                return False
            except Exception as exc:
                bot_error = exc
                logger.warning("Discord bot internal API failed (%s); checking REST fallback.", exc)

        if bot_token:
            headers = {
                "Authorization": f"Bot {bot_token}",
                "Content-Type": "application/json",
            }
            message_body = _build_discord_rest_message(payload)
            try:
                cls._post_rest_message(
                    clean_channel_id,
                    message_body,
                    headers,
                    allow_missing_channel=False,
                )
                return True
            except DiscordDeliveryError as exc:
                logger.warning("Discord REST channel delivery rejected (%s): %s", clean_channel_id, exc)
                return False
            except DiscordRetryableError:
                raise
            except Exception as exc:
                raise DiscordRetryableError(str(exc)) from exc

        if bot_error is not None:
            raise DiscordRetryableError(str(bot_error)) from bot_error
        return False

    @classmethod
    def send_to_user(
        cls,
        *,
        user_id: str,
        event_type: str,
        payload_data: dict[str, Any],
        bypass_preferences: bool = False,
    ) -> bool:
        """
        Validate the user's Discord link and preferences, then deliver the notification DM.
        Returns True if delivered, False if skipped or non-retryably blocked.
        Raises DiscordRetryableError for transient network / 429 / 5xx failures.
        """
        link = UserDiscordLink.objects.filter(user_id=user_id).select_related("user").first()
        if not link or not link.is_linked:
            return False

        if not bypass_preferences:
            if not link.wants_dm_notifications() or not link.allows_event(event_type):
                return False

        payload = build_notification_payload(
            discord_user_id=link.discord_user_id,
            dm_channel_id=link.dm_channel_id,
            event_type=event_type,
            title=payload_data.get("title") or "Plane Notification",
            description=payload_data.get("description", ""),
            url=payload_data.get("url", ""),
            fields=payload_data.get("fields"),
            footer=payload_data.get("footer") or "Plane Notifications",
            issue=payload_data.get("issue"),
            timestamp=payload_data.get("timestamp"),
        )

        bot_url = get_discord_bot_internal_url()
        bot_token = get_discord_bot_token()

        if not bot_url and not bot_token:
            logger.debug("Discord notification skipped: neither DISCORD_BOT_INTERNAL_URL nor DISCORD_BOT_TOKEN is set.")
            return False

        bot_error: Exception | None = None
        if bot_url:
            try:
                dm_channel_id = cls._send_via_bot_api(bot_url, payload)
                cls._record_success(link, dm_channel_id=dm_channel_id)
                return True
            except DiscordDeliveryError as exc:
                cls._record_failure(link, str(exc))
                return False
            except Exception as exc:
                bot_error = exc
                logger.warning("Discord bot internal API failed (%s); checking REST fallback.", exc)

        if bot_token:
            try:
                dm_channel_id = cls._send_via_discord_rest(link, bot_token, payload)
                cls._record_success(link, dm_channel_id=dm_channel_id)
                return True
            except DiscordDeliveryError as exc:
                cls._record_failure(link, str(exc))
                return False
            except DiscordRetryableError:
                raise
            except Exception as exc:
                raise DiscordRetryableError(str(exc)) from exc

        if bot_error is not None:
            raise DiscordRetryableError(str(bot_error)) from bot_error
        return False

    @classmethod
    def _send_via_bot_api(cls, bot_url: str, payload: dict[str, Any]) -> str:
        headers = {"Content-Type": "application/json"}
        internal_token = get_discord_internal_token()
        if internal_token:
            headers["X-Internal-Token"] = internal_token

        try:
            resp = requests.post(
                f"{bot_url}/internal/notify",
                json=payload,
                headers=headers,
                timeout=REQUEST_TIMEOUT_SECONDS,
            )
        except requests.RequestException as exc:
            raise DiscordRetryableError(f"Bot internal HTTP error: {exc}") from exc

        if resp.status_code == 200:
            data = resp.json() if resp.content else {}
            return str(data.get("dm_channel_id") or data.get("channel_id") or "")

        if resp.status_code in (400, 403, 404, 422):
            detail = cls._extract_error_detail(resp)
            raise DiscordDeliveryError(detail)

        if resp.status_code == 429 or resp.status_code >= 500:
            raise DiscordRetryableError(f"Bot API returned HTTP {resp.status_code}: {resp.text[:200]}")

        raise DiscordDeliveryError(f"Bot API returned HTTP {resp.status_code}: {resp.text[:200]}")

    @classmethod
    def _send_via_discord_rest(cls, link: UserDiscordLink, bot_token: str, payload: dict[str, Any]) -> str:
        headers = {
            "Authorization": f"Bot {bot_token}",
            "Content-Type": "application/json",
        }
        message_body = _build_discord_rest_message(payload)

        dm_channel_id = link.dm_channel_id or ""
        if dm_channel_id:
            resp = cls._post_rest_message(dm_channel_id, message_body, headers)
            if resp is not None:
                return dm_channel_id

        dm_channel_id = cls._create_dm_channel(link.discord_user_id, headers)
        cls._post_rest_message(dm_channel_id, message_body, headers, allow_missing_channel=False)
        return dm_channel_id

    @classmethod
    def _create_dm_channel(cls, discord_user_id: str, headers: dict[str, str]) -> str:
        try:
            resp = requests.post(
                f"{DISCORD_API_BASE_URL}/users/@me/channels",
                json={"recipient_id": str(discord_user_id)},
                headers=headers,
                timeout=REQUEST_TIMEOUT_SECONDS,
            )
        except requests.RequestException as exc:
            raise DiscordRetryableError(f"Discord create-DM request failed: {exc}") from exc

        if resp.status_code in (200, 201):
            channel_id = (resp.json() or {}).get("id")
            if not channel_id:
                raise DiscordDeliveryError("Discord did not return a DM channel ID.")
            return str(channel_id)

        cls._raise_for_discord_response(resp)
        raise DiscordDeliveryError("Unexpected Discord create-DM response.")

    @classmethod
    def _post_rest_message(
        cls,
        channel_id: str,
        message_body: dict[str, Any],
        headers: dict[str, str],
        allow_missing_channel: bool = True,
    ) -> requests.Response | None:
        try:
            resp = requests.post(
                f"{DISCORD_API_BASE_URL}/channels/{channel_id}/messages",
                json=message_body,
                headers=headers,
                timeout=REQUEST_TIMEOUT_SECONDS,
            )
        except requests.RequestException as exc:
            raise DiscordRetryableError(f"Discord send-DM request failed: {exc}") from exc

        if resp.status_code in (200, 201):
            return resp

        if allow_missing_channel and resp.status_code == 404:
            return None

        cls._raise_for_discord_response(resp)
        return None

    @classmethod
    def _raise_for_discord_response(cls, resp: requests.Response) -> None:
        if resp.status_code == 429 or resp.status_code >= 500:
            raise DiscordRetryableError(f"Discord HTTP {resp.status_code}: {resp.text[:200]}")

        detail = cls._extract_error_detail(resp)
        code = None
        try:
            code = (resp.json() or {}).get("code")
        except Exception:
            code = None

        if code == 50007 or resp.status_code == 403:
            raise DiscordDeliveryError(
                "Discord DMs or channel permissions are blocked (code 50007 / 403). "
                "Verify bot channel permissions or user DM privacy settings."
            )
        raise DiscordDeliveryError(detail)

    @staticmethod
    def _extract_error_detail(resp: requests.Response) -> str:
        try:
            data = resp.json()
            if isinstance(data, dict):
                return str(data.get("detail") or data.get("message") or data.get("error") or resp.text[:200])
        except Exception:
            pass
        return f"Discord returned HTTP {resp.status_code}: {resp.text[:200]}"

    @staticmethod
    def _record_success(link: UserDiscordLink, dm_channel_id: str = "") -> None:
        update_fields = ["last_notified_at", "last_error", "updated_at"]
        link.last_notified_at = timezone.now()
        link.last_error = ""
        if dm_channel_id and link.dm_channel_id != dm_channel_id:
            link.dm_channel_id = dm_channel_id
            update_fields.append("dm_channel_id")
        link.save(update_fields=update_fields)

    @staticmethod
    def _record_failure(link: UserDiscordLink, error_message: str) -> None:
        link.last_error = truncate_text(error_message, 500)
        link.save(update_fields=["last_error", "updated_at"])


def filter_discord_eligible_user_ids(user_ids: Iterable[str], event_type: str) -> list[str]:
    """Return user IDs (as strings) that have an active, enabled Discord DM link for `event_type`."""
    normalized = [str(uid) for uid in user_ids if uid]
    if not normalized:
        return []
    links = UserDiscordLink.objects.filter(
        user_id__in=normalized,
        discord_user_id__isnull=False,
        is_enabled=True,
    )
    return [
        str(link.user_id)
        for link in links
        if link.wants_dm_notifications() and link.allows_event(event_type)
    ]
