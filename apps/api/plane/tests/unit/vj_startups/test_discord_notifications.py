# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

from datetime import timedelta
import json
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from plane.bgtasks.notification_task import notifications
from plane.db.models import Issue, IssueComment, IssueSubscriber, Project, ProjectMember, State, User, Workspace
from plane.vj_startups.models.discord import DiscordLinkToken, UserDiscordLink
from plane.vj_startups.models.extension import VJProjectExtension
from plane.vj_startups.models.organization import Wing
from plane.vj_startups.services.discord_notifications import (
    DiscordNotificationService,
    DiscordRetryableError,
    format_html_for_discord,
)


def _make_user(prefix="u"):
    uid = uuid4().hex[:8]
    user = User.objects.create(
        email=f"{prefix}-{uid}@vnrvjiet.in",
        username=f"{prefix}_{uid}",
        first_name="Test",
        last_name="Member",
        display_name=f"User {uid}",
    )
    user.set_password("test-pass-123")
    user.save()
    return user


def _make_project_context(owner):
    workspace = Workspace.objects.create(
        name="VJ Test Workspace",
        slug=f"ws-{uuid4().hex[:6]}",
        owner=owner,
    )
    project = Project.objects.create(
        name="Core App",
        identifier=f"P{uuid4().hex[:4].upper()}",
        workspace=workspace,
        created_by=owner,
    )
    todo_state = State.objects.create(
        name="Todo",
        project=project,
        workspace=workspace,
        group="unstarted",
        sequence=10000,
        default=True,
    )
    started_state = State.objects.create(
        name="In Progress",
        project=project,
        workspace=workspace,
        group="started",
        sequence=20000,
    )
    done_state = State.objects.create(
        name="Done",
        project=project,
        workspace=workspace,
        group="completed",
        sequence=30000,
    )
    ProjectMember.objects.create(project=project, workspace=workspace, member=owner, role=20, is_active=True)
    return workspace, project, todo_state, started_state, done_state


@pytest.mark.unit
@pytest.mark.django_db
class TestUserDiscordLinkModel:
    def test_allows_event_and_delivery_modes(self):
        user = _make_user("model")
        link = UserDiscordLink.objects.create(
            user=user,
            discord_user_id="123456789012345678",
            discord_username="tester",
            is_enabled=True,
            delivery_mode=UserDiscordLink.DeliveryMode.WING_CHANNEL,
            notify_issue_assigned=True,
            notify_issue_property_change=False,
            notify_issue_state_change=False,
            notify_issue_completed=True,
            extra_preferences={"custom_event": False},
        )

        assert link.wants_channel_notifications() is True
        assert link.wants_dm_notifications() is False
        assert link.allows_event("issue_assigned") is True
        assert link.allows_event("issue_property_change") is False
        assert link.allows_event("issue_state_change") is False
        assert link.allows_event("issue_completed") is True
        assert link.allows_event("custom_event") is False
        assert link.allows_event("future_unconfigured_event") is True

        link.delivery_mode = UserDiscordLink.DeliveryMode.BOTH
        assert link.wants_channel_notifications() is True
        assert link.wants_dm_notifications() is True

        link.is_enabled = False
        assert link.allows_event("issue_assigned") is False

        link.is_enabled = True
        link.unlink()
        assert link.is_linked is False
        assert link.discord_user_id is None
        assert link.allows_event("issue_assigned") is False


@pytest.mark.unit
@pytest.mark.django_db
class TestDiscordLinkingAndWingChannelEndpoints:
    def test_self_serve_link_code_flow_and_duplicate_guard(self, monkeypatch):
        monkeypatch.setenv("DISCORD_INTERNAL_TOKEN", "secret-discord-token")
        user_a = _make_user("a")
        user_b = _make_user("b")

        client_a = APIClient()
        client_a.force_authenticate(user=user_a)

        r1 = client_a.post("/api/vj-startups/users/me/discord/link-code/")
        assert r1.status_code == 201
        old_code = r1.json()["code"].replace("-", "")

        r2 = client_a.post("/api/vj-startups/users/me/discord/link-code/")
        assert r2.status_code == 201
        new_code = r2.json()["code"]
        assert DiscordLinkToken.objects.get(code=old_code).used_at is not None

        internal = APIClient()
        unauth = internal.post(
            "/api/vj-startups/internal/discord/link/",
            data={"code": new_code, "discord_user_id": "998877665544332211"},
            format="json",
        )
        assert unauth.status_code == 401

        linked = internal.post(
            "/api/vj-startups/internal/discord/link/",
            data={
                "code": new_code.lower(),
                "discord_user_id": "998877665544332211",
                "discord_username": "alice_dev",
            },
            format="json",
            HTTP_X_INTERNAL_TOKEN="secret-discord-token",
        )
        assert linked.status_code == 200
        assert linked.json()["discord"]["is_linked"] is True
        assert linked.json()["discord"]["discord_username"] == "alice_dev"
        assert linked.json()["discord"]["delivery_mode"] == "wing_channel"

        reused = internal.post(
            "/api/vj-startups/internal/discord/link/",
            data={"code": new_code, "discord_user_id": "998877665544332211"},
            format="json",
            HTTP_X_INTERNAL_TOKEN="secret-discord-token",
        )
        assert reused.status_code == 400

        client_b = APIClient()
        client_b.force_authenticate(user=user_b)
        b_code = client_b.post("/api/vj-startups/users/me/discord/link-code/").json()["code"]
        conflict = internal.post(
            "/api/vj-startups/internal/discord/link/",
            data={"code": b_code, "discord_user_id": "998877665544332211"},
            format="json",
            HTTP_X_INTERNAL_TOKEN="secret-discord-token",
        )
        assert conflict.status_code == 409

        pref_resp = client_a.patch(
            "/api/vj-startups/users/me/discord/",
            data={"notify_issue_property_change": True, "delivery_mode": "both", "is_enabled": False},
            format="json",
        )
        assert pref_resp.status_code == 200
        assert pref_resp.json()["notify_issue_property_change"] is True
        assert pref_resp.json()["delivery_mode"] == "both"
        assert pref_resp.json()["is_enabled"] is False

        bad_mode = client_a.patch(
            "/api/vj-startups/users/me/discord/",
            data={"delivery_mode": "invalid"},
            format="json",
        )
        assert bad_mode.status_code == 400

        unlink_resp = client_a.delete("/api/vj-startups/users/me/discord/")
        assert unlink_resp.status_code == 200
        assert unlink_resp.json()["is_linked"] is False

    def test_link_by_username_resolves_via_bot(self, monkeypatch):
        monkeypatch.setenv("DISCORD_BOT_INTERNAL_URL", "http://discord-bot:8000")
        monkeypatch.setenv("DISCORD_INTERNAL_TOKEN", "secret-discord-token")
        user = _make_user("uname")

        client = APIClient()
        client.force_authenticate(user=user)

        bot_resp = MagicMock(status_code=200)
        bot_resp.json.return_value = {"discord_user_id": "777666555444333222", "discord_username": "manojkumar"}
        with patch("plane.vj_startups.views.discord.requests.get", return_value=bot_resp) as mock_get:
            resp = client.post(
                "/api/vj-startups/users/me/discord/link-username/",
                data={"discord_username": "@manojkumar"},
                format="json",
            )
        assert resp.status_code == 200
        assert resp.json()["is_linked"] is True
        assert resp.json()["discord_user_id"] == "777666555444333222"
        assert mock_get.call_args.kwargs["params"] == {"username": "manojkumar"}

    def test_internal_wing_channel_mapping(self, monkeypatch):
        monkeypatch.setenv("DISCORD_INTERNAL_TOKEN", "secret-discord-token")
        wing = Wing.objects.create(name="Infra", slug="infra")

        internal = APIClient()
        resp = internal.post(
            "/api/vj-startups/internal/discord/wing-channel/",
            data={"wing": "Infra", "channel_id": "1482354101931999425", "enabled": True},
            format="json",
            HTTP_X_INTERNAL_TOKEN="secret-discord-token",
        )
        assert resp.status_code == 200
        wing.refresh_from_db()
        assert wing.discord_channel_id == "1482354101931999425"
        assert wing.discord_notifications_enabled is True

    def test_expired_link_code_rejected(self, monkeypatch):
        monkeypatch.setenv("DISCORD_INTERNAL_TOKEN", "secret-discord-token")
        user = _make_user("exp")
        DiscordLinkToken.objects.create(
            user=user,
            code="EXP12345",
            expires_at=timezone.now() - timedelta(minutes=1),
        )
        internal = APIClient()
        resp = internal.post(
            "/api/vj-startups/internal/discord/link/",
            data={"code": "EXP1-2345", "discord_user_id": "111222333444555666"},
            format="json",
            HTTP_X_INTERNAL_TOKEN="secret-discord-token",
        )
        assert resp.status_code == 400

    def test_internal_issue_action_permissions_and_state_update(self, monkeypatch):
        monkeypatch.setenv("DISCORD_INTERNAL_TOKEN", "secret-discord-token")
        owner = _make_user("owner")
        outsider = _make_user("outsider")
        _, project, todo_state, _, done_state = _make_project_context(owner)
        issue = Issue.objects.create(
            name="Ship Discord Alerts",
            workspace=project.workspace,
            project=project,
            state=todo_state,
            created_by=owner,
        )
        UserDiscordLink.objects.create(user=owner, discord_user_id="100000000000000001")
        UserDiscordLink.objects.create(user=outsider, discord_user_id="200000000000000002")

        internal = APIClient()
        denied = internal.post(
            "/api/vj-startups/internal/discord/issue-action/",
            data={"discord_user_id": "200000000000000002", "issue_id": str(issue.id), "action": "done"},
            format="json",
            HTTP_X_INTERNAL_TOKEN="secret-discord-token",
        )
        assert denied.status_code == 403

        with patch("plane.vj_startups.views.discord.issue_activity.delay") as mock_activity:
            ok = internal.post(
                "/api/vj-startups/internal/discord/issue-action/",
                data={"discord_user_id": "100000000000000001", "issue_id": str(issue.id), "action": "done"},
                format="json",
                HTTP_X_INTERNAL_TOKEN="secret-discord-token",
            )
        assert ok.status_code == 200
        assert ok.json()["state_group"] == "completed"
        issue.refresh_from_db()
        assert issue.state_id == done_state.id
        mock_activity.assert_called_once()


@pytest.mark.unit
@pytest.mark.django_db
class TestDiscordNotificationServiceAndHook:
    def test_channel_and_dm_delivery_and_fallback(self, monkeypatch):
        user = _make_user("svc")
        link = UserDiscordLink.objects.create(
            user=user,
            discord_user_id="555444333222111000",
            discord_username="svc_user",
            delivery_mode=UserDiscordLink.DeliveryMode.BOTH,
        )
        monkeypatch.setenv("DISCORD_BOT_INTERNAL_URL", "http://discord-bot:8000")
        monkeypatch.setenv("DISCORD_INTERNAL_TOKEN", "bot-secret")
        monkeypatch.setenv("DISCORD_BOT_TOKEN", "bot-token")

        bot_ch_ok = MagicMock(status_code=200, content=b'{"delivered": true, "channel_id": "1482354101931999425"}')
        bot_ch_ok.json.return_value = {"delivered": True, "channel_id": "1482354101931999425"}
        with patch("plane.vj_startups.services.discord_notifications.requests.post", return_value=bot_ch_ok) as mock_ch:
            ch_delivered = DiscordNotificationService.send_to_channel(
                channel_id="1482354101931999425",
                event_type="issue_assigned",
                payload_data={
                    "content": "<@555444333222111000>",
                    "mention_user_ids": ["555444333222111000"],
                    "title": "Assigned",
                },
            )
        assert ch_delivered is True
        assert mock_ch.call_args.kwargs["json"]["channel_id"] == "1482354101931999425"
        assert mock_ch.call_args.kwargs["json"]["mention_user_ids"] == ["555444333222111000"]

        bot_ok = MagicMock(status_code=200, content=b'{"delivered": true, "dm_channel_id": "dm-99"}')
        bot_ok.json.return_value = {"delivered": True, "dm_channel_id": "dm-99"}

        with patch("plane.vj_startups.services.discord_notifications.requests.post", return_value=bot_ok):
            delivered = DiscordNotificationService.send_to_user(
                user_id=str(user.id),
                event_type="issue_assigned",
                payload_data={"title": "Assigned", "description": "Hello"},
            )
        assert delivered is True
        link.refresh_from_db()
        assert link.dm_channel_id == "dm-99"
        assert link.last_error == ""

        bot_503 = MagicMock(status_code=503, text="starting", content=b"starting")
        rest_msg_ok = MagicMock(status_code=200, content=b'{"id": "m1"}')
        with patch(
            "plane.vj_startups.services.discord_notifications.requests.post",
            side_effect=[bot_503, rest_msg_ok],
        ) as mock_fallback:
            delivered_fb = DiscordNotificationService.send_to_user(
                user_id=str(user.id),
                event_type="issue_comment",
                payload_data={"title": "Comment", "description": "Fallback"},
            )
        assert delivered_fb is True
        assert mock_fallback.call_count == 2
        assert "/channels/dm-99/messages" in mock_fallback.call_args_list[1].args[0]

        monkeypatch.delenv("DISCORD_BOT_INTERNAL_URL", raising=False)
        rest_429 = MagicMock(status_code=429, text="rate limited", content=b"rate limited")
        rest_429.json.return_value = {"message": "You are being rate limited."}
        with patch("plane.vj_startups.services.discord_notifications.requests.post", return_value=rest_429):
            with pytest.raises(DiscordRetryableError):
                DiscordNotificationService.send_to_user(
                    user_id=str(user.id),
                    event_type="issue_assigned",
                    payload_data={"title": "Assigned"},
                )

    def test_format_html_for_discord_resolves_mentions(self):
        user = _make_user("mention")
        html = (
            f'<p>Hey <mention-component entity_name="user_mention" '
            f'entity_identifier="{user.id}"></mention-component>, please check!</p>'
        )
        formatted = format_html_for_discord(html)
        assert f"@{user.display_name}" in formatted
        assert "<mention-component" not in formatted

    def test_notifications_task_routes_to_wing_channel_and_optional_dm(self):
        actor = _make_user("actor")
        assignee = _make_user("assignee")
        mentioned = _make_user("mentioned")
        workspace, project, todo_state, _, _ = _make_project_context(actor)
        wing = Wing.objects.create(
            name="Infra",
            slug="infra",
            discord_channel_id="1482354101931999425",
            discord_notifications_enabled=True,
        )
        VJProjectExtension.objects.create(project=project, wing=wing)

        ProjectMember.objects.create(project=project, workspace=workspace, member=assignee, role=15, is_active=True)
        ProjectMember.objects.create(project=project, workspace=workspace, member=mentioned, role=15, is_active=True)

        # Assignee uses default wing_channel only; mentioned user wants both wing_channel and DM
        UserDiscordLink.objects.create(
            user=assignee,
            discord_user_id="333111222333444555",
            delivery_mode=UserDiscordLink.DeliveryMode.WING_CHANNEL,
        )
        UserDiscordLink.objects.create(
            user=mentioned,
            discord_user_id="444111222333444555",
            delivery_mode=UserDiscordLink.DeliveryMode.BOTH,
        )

        issue = Issue.objects.create(
            name="Wire Discord Notifications",
            workspace=workspace,
            project=project,
            state=todo_state,
            created_by=actor,
        )
        IssueSubscriber.objects.create(workspace=workspace, project=project, issue=issue, subscriber=assignee)
        comment = IssueComment.objects.create(
            workspace=workspace,
            project=project,
            issue=issue,
            actor=actor,
            comment_html=(
                f'<p>Ping <mention-component entity_name="user_mention" '
                f'entity_identifier="{mentioned.id}"></mention-component></p>'
            ),
        )

        activities_payload = [
            {
                "id": str(uuid4()),
                "verb": "updated",
                "field": "assignees",
                "actor_id": str(actor.id),
                "old_value": "",
                "new_value": assignee.display_name,
                "old_identifier": None,
                "new_identifier": str(assignee.id),
                "issue_comment": None,
                "issue_detail": {"id": str(issue.id)},
                "comment": "added assignee",
                "created_at": timezone.now().isoformat(),
            },
            {
                "id": str(uuid4()),
                "verb": "created",
                "field": "comment",
                "actor_id": str(actor.id),
                "old_value": "",
                "new_value": comment.comment_html,
                "old_identifier": None,
                "new_identifier": str(comment.id),
                "issue_comment": str(comment.id),
                "issue_detail": {"id": str(issue.id)},
                "comment": "created a comment",
                "created_at": timezone.now().isoformat(),
            },
        ]

        with (
            patch("plane.vj_startups.services.issue_discord_hook.send_discord_channel_notification.delay") as mock_ch,
            patch("plane.vj_startups.services.issue_discord_hook.send_discord_dm_notification.delay") as mock_dm,
        ):
            notifications(
                type="issue.activity.updated",
                issue_id=str(issue.id),
                project_id=str(project.id),
                actor_id=str(actor.id),
                subscriber=False,
                issue_activities_created=json.dumps(activities_payload),
                requested_data=json.dumps({"assignee_ids": [str(assignee.id)]}),
                current_instance=json.dumps({"description_html": "<p></p>"}),
            )

        ch_events = [(c.kwargs["channel_id"], c.kwargs["event_type"]) for c in mock_ch.call_args_list]
        assert ("1482354101931999425", "issue_mention") in ch_events
        assert ("1482354101931999425", "issue_assigned") in ch_events
        assert ("1482354101931999425", "issue_comment") in ch_events

        dm_calls = [(c.kwargs["user_id"], c.kwargs["event_type"]) for c in mock_dm.call_args_list]
        assert dm_calls == [(str(mentioned.id), "issue_mention")]
