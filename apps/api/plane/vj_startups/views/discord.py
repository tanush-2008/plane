# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

from __future__ import annotations

import json
import os
import re
import secrets
from datetime import timedelta

import requests
from django.core.serializers.json import DjangoJSONEncoder
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from rest_framework import status
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from plane.app.serializers.issue import IssueDetailSerializer
from plane.authentication.session import BaseSessionAuthentication
from plane.bgtasks.issue_activities_task import issue_activity
from plane.db.models import Issue, ProjectMember, State
from plane.utils.uuid import is_valid_uuid
from plane.vj_startups.models.discord import DiscordLinkToken, UserDiscordLink
from plane.vj_startups.models.organization import OrganizationMemberProfile, Wing
from plane.vj_startups.services.discord_notifications import (
    DiscordNotificationService,
    DiscordRetryableError,
    build_issue_url,
    get_default_discord_channel_id,
    get_discord_bot_internal_url,
    get_discord_internal_token,
    resolve_app_base_url,
    verify_internal_token,
)

LINK_CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
LINK_CODE_TTL_MINUTES = 10

BOOLEAN_PREFERENCE_FIELDS = (
    "is_enabled",
    "notify_issue_assigned",
    "notify_issue_mention",
    "notify_issue_comment",
    "notify_issue_state_change",
    "notify_issue_completed",
    "notify_issue_property_change",
    "notify_invites_and_onboarding",
    "notify_reminders",
)

VALID_DELIVERY_MODES = {choice[0] for choice in UserDiscordLink.DeliveryMode.choices}


def _normalize_code(raw_code: str | None) -> str:
    if not raw_code:
        return ""
    return re.sub(r"[^A-Z0-9]", "", str(raw_code).strip().upper())


def _format_display_code(raw_code: str) -> str:
    if len(raw_code) == 8:
        return f"{raw_code[:4]}-{raw_code[4:]}"
    return raw_code


def _generate_unique_code() -> str:
    for _ in range(10):
        candidate = "".join(secrets.choice(LINK_CODE_ALPHABET) for _ in range(8))
        if not DiscordLinkToken.objects.filter(code=candidate).exists():
            return candidate
    raise RuntimeError("Unable to generate unique Discord link code")


def _get_user_wing_info(user) -> tuple[str, str, bool]:
    profile = (
        OrganizationMemberProfile.objects.filter(user=user, wing__isnull=False)
        .select_related("wing")
        .first()
    )
    if profile and profile.wing:
        wing = profile.wing
        channel_id = (wing.discord_channel_id or "").strip() if wing.discord_notifications_enabled else ""
        return wing.name, channel_id, bool(channel_id)
    fallback_channel = get_default_discord_channel_id()
    return "", fallback_channel, bool(fallback_channel)


def _serialize_discord_link(link: UserDiscordLink | None, user=None) -> dict:
    target_user = user or (link.user if link else None)
    wing_name, wing_channel_id, wing_channel_configured = (
        _get_user_wing_info(target_user) if target_user else ("", "", False)
    )
    return {
        "is_linked": bool(link and link.is_linked),
        "discord_user_id": link.discord_user_id if link else None,
        "discord_username": link.discord_username if link else "",
        "is_enabled": link.is_enabled if link else True,
        "delivery_mode": link.delivery_mode if link else UserDiscordLink.DeliveryMode.WING_CHANNEL,
        "notify_issue_assigned": link.notify_issue_assigned if link else True,
        "notify_issue_mention": link.notify_issue_mention if link else True,
        "notify_issue_comment": link.notify_issue_comment if link else True,
        "notify_issue_state_change": link.notify_issue_state_change if link else True,
        "notify_issue_completed": link.notify_issue_completed if link else True,
        "notify_issue_property_change": link.notify_issue_property_change if link else False,
        "notify_invites_and_onboarding": link.notify_invites_and_onboarding if link else True,
        "notify_reminders": link.notify_reminders if link else True,
        "extra_preferences": (link.extra_preferences if link and isinstance(link.extra_preferences, dict) else {}),
        "linked_at": link.linked_at.isoformat() if link and link.linked_at else None,
        "last_notified_at": link.last_notified_at.isoformat() if link and link.last_notified_at else None,
        "last_error": link.last_error if link else "",
        "bot_configured": DiscordNotificationService.is_configured(),
        "bot_name": os.environ.get("DISCORD_BOT_NAME", "").strip(),
        "wing_name": wing_name,
        "wing_channel_id": wing_channel_id,
        "wing_channel_configured": wing_channel_configured,
    }


def _apply_preference_updates(link: UserDiscordLink, data: dict) -> tuple[bool, Response | None]:
    updated_fields: list[str] = []

    if "delivery_mode" in data:
        mode = str(data["delivery_mode"] or "").strip()
        if mode not in VALID_DELIVERY_MODES:
            return False, Response(
                {"error": "Field 'delivery_mode' must be one of: wing_channel, dm, both."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        link.delivery_mode = mode
        updated_fields.append("delivery_mode")

    for field_name in BOOLEAN_PREFERENCE_FIELDS:
        if field_name in data:
            val = data[field_name]
            if not isinstance(val, bool):
                return False, Response(
                    {"error": f"Field '{field_name}' must be a boolean."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            setattr(link, field_name, val)
            updated_fields.append(field_name)

    if "extra_preferences" in data:
        extra = data["extra_preferences"]
        if not isinstance(extra, dict) or any(not isinstance(v, bool) for v in extra.values()):
            return False, Response(
                {"error": "Field 'extra_preferences' must be an object mapping strings to booleans."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        merged = dict(link.extra_preferences or {})
        merged.update({str(k): v for k, v in extra.items()})
        link.extra_preferences = merged
        updated_fields.append("extra_preferences")

    if updated_fields:
        updated_fields.append("updated_at")
        link.save(update_fields=updated_fields)

    return True, None


def _require_internal_token(request) -> Response | None:
    provided = request.headers.get("X-Internal-Token")
    if not verify_internal_token(provided):
        return Response({"error": "Unauthorized"}, status=status.HTTP_401_UNAUTHORIZED)
    return None


class UserDiscordNotificationEndpoint(APIView):
    """Retrieve, update preferences for, or unlink the current user's Discord account."""

    authentication_classes = [BaseSessionAuthentication]
    permission_classes = [IsAuthenticated]

    def get(self, request):
        link = UserDiscordLink.objects.filter(user=request.user).first()
        return Response(_serialize_discord_link(link, request.user), status=status.HTTP_200_OK)

    def patch(self, request):
        if not isinstance(request.data, dict):
            return Response({"error": "Invalid payload."}, status=status.HTTP_400_BAD_REQUEST)
        link, _ = UserDiscordLink.objects.get_or_create(user=request.user)
        _, error_response = _apply_preference_updates(link, request.data)
        if error_response is not None:
            return error_response
        return Response(_serialize_discord_link(link, request.user), status=status.HTTP_200_OK)

    def delete(self, request):
        link = UserDiscordLink.objects.filter(user=request.user).first()
        if link:
            link.unlink()
        DiscordLinkToken.objects.filter(user=request.user, used_at__isnull=True).update(used_at=timezone.now())
        return Response(_serialize_discord_link(link, request.user), status=status.HTTP_200_OK)


class UserDiscordLinkCodeEndpoint(APIView):
    """Generate a short-lived one-time code for `/link <code>` in Discord."""

    authentication_classes = [BaseSessionAuthentication]
    permission_classes = [IsAuthenticated]

    def post(self, request):
        now = timezone.now()
        DiscordLinkToken.objects.filter(user=request.user, used_at__isnull=True).update(used_at=now)
        raw_code = _generate_unique_code()
        expires_at = now + timedelta(minutes=LINK_CODE_TTL_MINUTES)
        DiscordLinkToken.objects.create(
            user=request.user,
            code=raw_code,
            expires_at=expires_at,
        )
        display_code = _format_display_code(raw_code)
        return Response(
            {
                "code": display_code,
                "command": f"/link {display_code}",
                "expires_at": expires_at.isoformat(),
                "ttl_minutes": LINK_CODE_TTL_MINUTES,
            },
            status=status.HTTP_201_CREATED,
        )


class UserDiscordLinkUsernameEndpoint(APIView):
    """Resolve a Discord username via `apps/discord-bot` and link the user's account."""

    authentication_classes = [BaseSessionAuthentication]
    permission_classes = [IsAuthenticated]

    def post(self, request):
        username = str(request.data.get("discord_username") or "").strip().lstrip("@")
        if not username:
            return Response({"error": "Discord username is required."}, status=status.HTTP_400_BAD_REQUEST)

        bot_url = get_discord_bot_internal_url()
        if not bot_url:
            return Response(
                {"error": "Discord bot lookup is not configured; use the /link code flow in Discord."},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )

        headers = {}
        internal_token = get_discord_internal_token()
        if internal_token:
            headers["X-Internal-Token"] = internal_token

        try:
            resp = requests.get(
                f"{bot_url}/internal/resolve-member",
                params={"username": username},
                headers=headers,
                timeout=10,
            )
        except requests.RequestException as exc:
            return Response(
                {"error": f"Unable to reach Discord bot: {exc}"},
                status=status.HTTP_502_BAD_GATEWAY,
            )

        if resp.status_code != 200:
            try:
                detail = resp.json().get("detail") or resp.json().get("error")
            except Exception:
                detail = None
            return Response(
                {"error": detail or "Could not find that username in the Discord server. Try /link <code> in Discord."},
                status=resp.status_code if resp.status_code in (400, 404, 409) else status.HTTP_502_BAD_GATEWAY,
            )

        data = resp.json() or {}
        discord_user_id = str(data.get("discord_user_id") or "").strip()
        resolved_username = str(data.get("discord_username") or username).strip()[:255]
        if not discord_user_id or not discord_user_id.isdigit():
            return Response(
                {"error": "Discord bot did not return a valid Discord user ID."},
                status=status.HTTP_502_BAD_GATEWAY,
            )

        existing_other = (
            UserDiscordLink.objects.filter(discord_user_id=discord_user_id)
            .exclude(user_id=request.user.id)
            .first()
        )
        if existing_other:
            return Response(
                {"error": "This Discord account is already linked to another Plane user."},
                status=status.HTTP_409_CONFLICT,
            )

        link, _ = UserDiscordLink.objects.get_or_create(user=request.user)
        link.discord_user_id = discord_user_id
        link.discord_username = resolved_username
        link.dm_channel_id = ""
        link.linked_at = timezone.now()
        link.last_error = ""
        link.save(
            update_fields=[
                "discord_user_id",
                "discord_username",
                "dm_channel_id",
                "linked_at",
                "last_error",
                "updated_at",
            ]
        )
        return Response(_serialize_discord_link(link, request.user), status=status.HTTP_200_OK)


class UserDiscordTestNotificationEndpoint(APIView):
    """Send a test notification to the user's Wing channel or DM to verify reachability."""

    authentication_classes = [BaseSessionAuthentication]
    permission_classes = [IsAuthenticated]

    def post(self, request):
        link = UserDiscordLink.objects.filter(user=request.user).first()
        if not link or not link.is_linked:
            return Response(
                {"error": "Link your Discord account before sending a test notification."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if not DiscordNotificationService.is_configured():
            return Response(
                {"error": "Discord bot delivery is not configured on this server."},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )

        app_url = resolve_app_base_url()
        settings_url = f"{app_url}/settings/profile/notifications" if app_url else ""
        wing_name, wing_channel_id, wing_channel_configured = _get_user_wing_info(request.user)
        requested_target = str(request.data.get("target") or "").strip().lower()
        if requested_target not in ("dm", "wing_channel"):
            requested_target = (
                "wing_channel"
                if link.delivery_mode == UserDiscordLink.DeliveryMode.WING_CHANNEL and wing_channel_configured
                else "dm"
            )

        try:
            if requested_target == "wing_channel":
                if not wing_channel_configured:
                    return Response(
                        {"error": "No Discord channel is configured for your wing yet."},
                        status=status.HTTP_400_BAD_REQUEST,
                    )
                delivered = DiscordNotificationService.send_to_channel(
                    channel_id=wing_channel_id,
                    event_type="test",
                    payload_data={
                        "content": f"<@{link.discord_user_id}>",
                        "mention_user_ids": [link.discord_user_id],
                        "title": "Plane Wing Channel Notifications Connected",
                        "description": (
                            f"Test ping for **{request.user.display_name or request.user.email}** "
                            f"(<@{link.discord_user_id}>)."
                        ),
                        "url": settings_url,
                        "fields": [
                            {"name": "Wing", "value": wing_name or "Default", "inline": True},
                            {
                                "name": "Plane Account",
                                "value": request.user.email or str(request.user.id),
                                "inline": True,
                            },
                        ],
                        "footer": "Plane Notifications • Test Message",
                    },
                )
                if not delivered:
                    return Response(
                        {"error": "Could not post to the configured wing Discord channel."},
                        status=status.HTTP_400_BAD_REQUEST,
                    )
                return Response(
                    {
                        "message": f"Test notification sent to {wing_name or 'default'} wing channel.",
                        "discord": _serialize_discord_link(link, request.user),
                    },
                    status=status.HTTP_200_OK,
                )

            delivered = DiscordNotificationService.send_to_user(
                user_id=str(request.user.id),
                event_type="test",
                payload_data={
                    "title": "Plane Discord Notifications Connected",
                    "description": (
                        f"Hi **{request.user.display_name or request.user.email}**! "
                        "Your Discord DMs are working and ready to receive Plane notifications."
                    ),
                    "url": settings_url,
                    "fields": [
                        {"name": "Plane Account", "value": request.user.email or str(request.user.id), "inline": True},
                        {"name": "Status", "value": "Active" if link.is_enabled else "Paused", "inline": True},
                    ],
                    "footer": "Plane Notifications • Test Message",
                },
                bypass_preferences=True,
            )
        except DiscordRetryableError as exc:
            return Response(
                {"error": f"Temporary error contacting Discord: {exc}"},
                status=status.HTTP_502_BAD_GATEWAY,
            )

        link.refresh_from_db()
        if not delivered:
            return Response(
                {
                    "error": link.last_error or "Could not deliver Discord DM.",
                    "discord": _serialize_discord_link(link, request.user),
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        return Response(
            {
                "message": "Test notification sent to your Discord DM.",
                "discord": _serialize_discord_link(link, request.user),
            },
            status=status.HTTP_200_OK,
        )


class InternalDiscordLinkEndpoint(APIView):
    """Server-to-server endpoint used by `apps/discord-bot` `/link <code>`."""

    permission_classes = [AllowAny]

    def post(self, request):
        auth_error = _require_internal_token(request)
        if auth_error is not None:
            return auth_error

        code = _normalize_code(request.data.get("code"))
        discord_user_id = str(request.data.get("discord_user_id") or "").strip()
        discord_username = str(request.data.get("discord_username") or "").strip()[:255]

        if not code:
            return Response({"error": "Link code is required."}, status=status.HTTP_400_BAD_REQUEST)
        if not discord_user_id or not discord_user_id.isdigit():
            return Response({"error": "Valid numeric discord_user_id is required."}, status=status.HTTP_400_BAD_REQUEST)

        token = DiscordLinkToken.objects.filter(code=code).select_related("user").first()
        if not token or token.used_at is not None:
            return Response({"error": "Invalid or already used link code."}, status=status.HTTP_400_BAD_REQUEST)
        if token.is_expired:
            return Response(
                {"error": "This link code has expired. Generate a new one in Plane settings."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        existing_other = (
            UserDiscordLink.objects.filter(discord_user_id=discord_user_id)
            .exclude(user_id=token.user_id)
            .select_related("user")
            .first()
        )
        if existing_other:
            return Response(
                {"error": "This Discord account is already linked to another Plane account. Unlink it first."},
                status=status.HTTP_409_CONFLICT,
            )

        now = timezone.now()
        with transaction.atomic():
            token.used_at = now
            token.save(update_fields=["used_at", "updated_at"])

            link, _ = UserDiscordLink.objects.get_or_create(user=token.user)
            link.discord_user_id = discord_user_id
            link.discord_username = discord_username
            link.dm_channel_id = ""
            link.linked_at = now
            link.last_error = ""
            link.save(
                update_fields=[
                    "discord_user_id",
                    "discord_username",
                    "dm_channel_id",
                    "linked_at",
                    "last_error",
                    "updated_at",
                ]
            )

        return Response(
            {
                "linked": True,
                "user": {
                    "id": str(token.user.id),
                    "email": token.user.email,
                    "display_name": token.user.display_name,
                },
                "discord": _serialize_discord_link(link, token.user),
            },
            status=status.HTTP_200_OK,
        )


class InternalDiscordUnlinkEndpoint(APIView):
    """Server-to-server endpoint used by `apps/discord-bot` `/unlink`."""

    permission_classes = [AllowAny]

    def post(self, request):
        auth_error = _require_internal_token(request)
        if auth_error is not None:
            return auth_error

        discord_user_id = str(request.data.get("discord_user_id") or "").strip()
        if not discord_user_id or not discord_user_id.isdigit():
            return Response({"error": "Valid numeric discord_user_id is required."}, status=status.HTTP_400_BAD_REQUEST)

        link = UserDiscordLink.objects.filter(discord_user_id=discord_user_id).select_related("user").first()
        if not link:
            return Response(
                {"error": "No Plane account is linked to this Discord user."},
                status=status.HTTP_404_NOT_FOUND,
            )

        email = link.user.email
        link.unlink()
        return Response({"unlinked": True, "email": email}, status=status.HTTP_200_OK)


class InternalDiscordPreferencesEndpoint(APIView):
    """Server-to-server endpoint for `/notifications` status and preference toggles."""

    permission_classes = [AllowAny]

    def get(self, request):
        auth_error = _require_internal_token(request)
        if auth_error is not None:
            return auth_error

        discord_user_id = str(request.query_params.get("discord_user_id") or "").strip()
        if not discord_user_id or not discord_user_id.isdigit():
            return Response({"error": "Valid numeric discord_user_id is required."}, status=status.HTTP_400_BAD_REQUEST)

        link = UserDiscordLink.objects.filter(discord_user_id=discord_user_id).select_related("user").first()
        if not link:
            return Response(
                {"error": "No Plane account is linked to this Discord user."},
                status=status.HTTP_404_NOT_FOUND,
            )

        return Response(
            {
                "user": {
                    "id": str(link.user.id),
                    "email": link.user.email,
                    "display_name": link.user.display_name,
                },
                "discord": _serialize_discord_link(link, link.user),
            },
            status=status.HTTP_200_OK,
        )

    def patch(self, request):
        auth_error = _require_internal_token(request)
        if auth_error is not None:
            return auth_error

        if not isinstance(request.data, dict):
            return Response({"error": "Invalid payload."}, status=status.HTTP_400_BAD_REQUEST)

        discord_user_id = str(request.data.get("discord_user_id") or "").strip()
        if not discord_user_id or not discord_user_id.isdigit():
            return Response({"error": "Valid numeric discord_user_id is required."}, status=status.HTTP_400_BAD_REQUEST)

        link = UserDiscordLink.objects.filter(discord_user_id=discord_user_id).select_related("user").first()
        if not link:
            return Response(
                {"error": "No Plane account is linked to this Discord user."},
                status=status.HTTP_404_NOT_FOUND,
            )

        _, error_response = _apply_preference_updates(link, request.data)
        if error_response is not None:
            return error_response

        return Response(
            {
                "user": {
                    "id": str(link.user.id),
                    "email": link.user.email,
                    "display_name": link.user.display_name,
                },
                "discord": _serialize_discord_link(link, link.user),
            },
            status=status.HTTP_200_OK,
        )


class InternalDiscordWingChannelEndpoint(APIView):
    """Server-to-server endpoint for configuring per-wing Discord notification channels from the bot."""

    permission_classes = [AllowAny]

    def get(self, request):
        auth_error = _require_internal_token(request)
        if auth_error is not None:
            return auth_error

        wings = Wing.objects.all().order_by("name")
        return Response(
            {
                "wings": [
                    {
                        "id": str(w.id),
                        "name": w.name,
                        "slug": w.slug,
                        "discord_channel_id": w.discord_channel_id,
                        "discord_notifications_enabled": w.discord_notifications_enabled,
                    }
                    for w in wings
                ]
            },
            status=status.HTTP_200_OK,
        )

    def post(self, request):
        auth_error = _require_internal_token(request)
        if auth_error is not None:
            return auth_error

        wing_identifier = str(request.data.get("wing") or request.data.get("wing_slug") or "").strip()
        channel_id = str(request.data.get("channel_id") or "").strip()
        enabled = request.data.get("enabled")

        if not wing_identifier:
            return Response({"error": "wing name or slug is required."}, status=status.HTTP_400_BAD_REQUEST)
        if channel_id and not channel_id.isdigit():
            return Response({"error": "channel_id must be numeric."}, status=status.HTTP_400_BAD_REQUEST)

        wing = Wing.objects.filter(
            Q(slug__iexact=wing_identifier) | Q(name__iexact=wing_identifier)
        ).first()
        if not wing:
            return Response({"error": f"Wing '{wing_identifier}' not found."}, status=status.HTTP_404_NOT_FOUND)

        update_fields = ["discord_channel_id", "updated_at"]
        wing.discord_channel_id = channel_id
        if isinstance(enabled, bool):
            wing.discord_notifications_enabled = enabled
            update_fields.append("discord_notifications_enabled")
        wing.save(update_fields=update_fields)

        return Response(
            {
                "wing": {
                    "id": str(wing.id),
                    "name": wing.name,
                    "slug": wing.slug,
                    "discord_channel_id": wing.discord_channel_id,
                    "discord_notifications_enabled": wing.discord_notifications_enabled,
                }
            },
            status=status.HTTP_200_OK,
        )


class InternalDiscordIssueActionEndpoint(APIView):
    """Server-to-server endpoint allowing interactive Discord buttons to update issue state."""

    permission_classes = [AllowAny]

    ACTION_TO_STATE_GROUP = {
        "in_progress": "started",
        "done": "completed",
    }

    def post(self, request):
        auth_error = _require_internal_token(request)
        if auth_error is not None:
            return auth_error

        discord_user_id = str(request.data.get("discord_user_id") or "").strip()
        issue_id = str(request.data.get("issue_id") or "").strip()
        action = str(request.data.get("action") or "").strip().lower()

        if not discord_user_id or not discord_user_id.isdigit():
            return Response({"error": "Valid numeric discord_user_id is required."}, status=status.HTTP_400_BAD_REQUEST)
        if not is_valid_uuid(issue_id):
            return Response({"error": "Valid issue_id is required."}, status=status.HTTP_400_BAD_REQUEST)
        target_group = self.ACTION_TO_STATE_GROUP.get(action)
        if not target_group:
            return Response({"error": "Unsupported action."}, status=status.HTTP_400_BAD_REQUEST)

        link = UserDiscordLink.objects.filter(discord_user_id=discord_user_id).select_related("user").first()
        if not link:
            return Response(
                {"error": "Your Discord account is not linked to Plane."},
                status=status.HTTP_403_FORBIDDEN,
            )

        issue = (
            Issue.objects.filter(pk=issue_id)
            .select_related("project", "project__workspace", "state")
            .first()
        )
        if not issue:
            return Response({"error": "Work item not found."}, status=status.HTTP_404_NOT_FOUND)

        is_allowed = ProjectMember.objects.filter(
            project_id=issue.project_id,
            member_id=link.user_id,
            is_active=True,
            role__gte=15,
        ).exists()
        if not is_allowed:
            return Response(
                {"error": "You do not have permission to update this work item."},
                status=status.HTTP_403_FORBIDDEN,
            )

        target_state = (
            State.objects.filter(project_id=issue.project_id, group=target_group)
            .order_by("-default", "sequence")
            .first()
        )
        if not target_state:
            return Response(
                {"error": f"No '{target_group}' state configured in project {issue.project.name}."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if issue.state_id != target_state.id:
            current_instance = json.dumps(IssueDetailSerializer(issue).data, cls=DjangoJSONEncoder)
            requested_data = json.dumps({"state_id": str(target_state.id)}, cls=DjangoJSONEncoder)
            with transaction.atomic():
                issue.state = target_state
                issue.save()

            issue_activity.delay(
                type="issue.activity.updated",
                requested_data=requested_data,
                actor_id=str(link.user_id),
                issue_id=str(issue.id),
                project_id=str(issue.project_id),
                current_instance=current_instance,
                epoch=int(timezone.now().timestamp()),
                notification=True,
                origin=resolve_app_base_url(),
            )

        return Response(
            {
                "issue_id": str(issue.id),
                "identifier": f"{issue.project.identifier}-{issue.sequence_id}",
                "name": issue.name,
                "state_name": target_state.name,
                "state_group": target_state.group,
                "url": build_issue_url(str(issue.project.workspace.slug), str(issue.project_id), str(issue.id)),
            },
            status=status.HTTP_200_OK,
        )
