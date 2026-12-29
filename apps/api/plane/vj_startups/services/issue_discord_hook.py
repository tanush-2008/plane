# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

from __future__ import annotations

import logging
from typing import Any, Iterable

from plane.db.models import IssueAssignee, IssueComment, State, User
from plane.settings.redis import redis_instance
from plane.utils.exception_logger import log_exception
from plane.vj_startups.bgtasks.discord_notification_task import (
    send_discord_channel_notification,
    send_discord_dm_notification,
)
from plane.vj_startups.models.discord import UserDiscordLink
from plane.vj_startups.services.discord_notifications import (
    build_issue_url,
    format_html_for_discord,
    resolve_wing_channel_for_issue,
)

logger = logging.getLogger("plane.worker")


def _get_issue_origin(issue_id: str) -> str | None:
    try:
        ri = redis_instance()
        raw = ri.get(str(issue_id))
        if raw:
            return raw.decode() if isinstance(raw, (bytes, bytearray)) else str(raw)
    except Exception:
        return None
    return None


def _user_display_name(user: User | None) -> str:
    if not user:
        return "Someone"
    full_name = f"{user.first_name} {user.last_name}".strip()
    return user.display_name or full_name or user.email or "Someone"


def _build_issue_meta(issue, project) -> dict[str, Any]:
    return {
        "id": str(issue.id),
        "identifier": f"{project.identifier}-{issue.sequence_id}",
        "name": str(issue.name),
        "project_id": str(project.id),
        "workspace_slug": str(project.workspace.slug),
        "state_name": issue.state.name if issue.state else "",
        "state_group": issue.state.group if issue.state else "",
    }


def _build_channel_mentions(
    target_user_ids: Iterable[str],
    event_type: str,
    links_by_user: dict[str, UserDiscordLink],
    users_by_id: dict[str, User],
) -> tuple[str, list[str], bool]:
    """
    Build Discord message `content` and `allowed_mentions` user IDs for a wing channel.
    Returns (content_text, discord_user_ids, any_eligible).
    """
    tokens: list[str] = []
    discord_ids: list[str] = []
    any_eligible = False

    for uid in dict.fromkeys(str(u) for u in target_user_ids if u):
        link = links_by_user.get(uid)
        if link is not None:
            if not link.wants_channel_notifications() or not link.allows_event(event_type, require_link=False):
                continue
            any_eligible = True
            if link.discord_user_id:
                tokens.append(f"<@{link.discord_user_id}>")
                discord_ids.append(link.discord_user_id)
                continue
        else:
            # Unlinked users still trigger wing channel visibility unless property_change (quiet by default).
            if event_type == "issue_property_change":
                continue
            any_eligible = True

        user_obj = users_by_id.get(uid)
        if user_obj:
            tokens.append(f"**@{_user_display_name(user_obj)}**")

    content = " ".join(tokens)
    return content, discord_ids, any_eligible


def _classify_activity(
    *,
    activity: dict[str, Any],
    issue,
    project,
    actor_name: str,
    comment_map: dict[str, IssueComment],
    completed_state_ids: set[str],
    recipient_id: str | None = None,
) -> tuple[str, str, str, list[dict[str, Any]]] | None:
    field = activity.get("field")
    verb = activity.get("verb")
    issue_key = f"{project.identifier}-{issue.sequence_id}"
    old_val = str(activity.get("old_value") or "").strip()
    new_val = str(activity.get("new_value") or "").strip()
    base_fields = [
        {"name": "Project", "value": project.name, "inline": True},
        {"name": "State", "value": issue.state.name if issue.state else "—", "inline": True},
    ]

    if field == "assignees":
        assigned_id = str(activity.get("new_identifier") or "")
        if assigned_id and (recipient_id is None or assigned_id == str(recipient_id)):
            target_label = "you" if recipient_id else f"**{new_val or 'a member'}**"
            title_target = "to you" if recipient_id else f"to {new_val}" if new_val else ""
            return (
                "issue_assigned",
                f"Assigned {title_target}: {issue_key} {issue.name}".replace("  ", " "),
                f"**{actor_name}** assigned this work item to {target_label}.",
                base_fields,
            )
        action_desc = f"assigned **{new_val}**" if new_val else f"unassigned **{old_val}**"
        return (
            "issue_property_change",
            f"Assignees updated: {issue_key} {issue.name}",
            f"**{actor_name}** {action_desc}.",
            base_fields,
        )

    if field == "comment":
        if verb == "deleted":
            return (
                "issue_comment",
                f"Comment deleted: {issue_key} {issue.name}",
                f"**{actor_name}** deleted a comment.",
                base_fields,
            )
        comment_id = str(activity.get("issue_comment") or "")
        comment_obj = comment_map.get(comment_id)
        raw_comment = (
            comment_obj.comment_html
            if comment_obj and comment_obj.comment_html
            else activity.get("new_value") or ""
        )
        snippet = format_html_for_discord(raw_comment, max_length=350)
        heading = "New comment" if verb == "created" else "Comment updated"
        desc = f"**{actor_name}** commented:\n> {snippet}" if snippet else f"**{actor_name}** {verb} a comment."
        return (
            "issue_comment",
            f"{heading} on {issue_key}: {issue.name}",
            desc,
            base_fields,
        )

    if field == "state":
        new_state_id = str(activity.get("new_identifier") or "")
        is_completed = new_state_id in completed_state_ids
        event_type = "issue_completed" if is_completed else "issue_state_change"
        title_prefix = "Completed" if is_completed else "Status updated"
        desc = (
            f"**{actor_name}** moved this work item from **{old_val or 'None'}** to **{new_val or 'None'}**."
        )
        return (
            event_type,
            f"{title_prefix}: {issue_key} {issue.name}",
            desc,
            base_fields,
        )

    if not field and verb == "created":
        return None

    field_label = (field or "property").replace("_", " ")
    if old_val and new_val:
        change_text = f"changed **{field_label}** from `{old_val}` to `{new_val}`"
    elif new_val:
        change_text = f"set **{field_label}** to `{new_val}`"
    elif old_val:
        change_text = f"cleared **{field_label}** (was `{old_val}`)"
    else:
        change_text = activity.get("comment") or f"updated **{field_label}**"

    return (
        "issue_property_change",
        f"Updated: {issue_key} {issue.name}",
        f"**{actor_name}** {change_text}.",
        base_fields,
    )


def dispatch_issue_discord_notifications(
    *,
    issue,
    project,
    actor: User | None,
    actor_id: str,
    issue_activities_created: list[dict[str, Any]] | None,
    issue_subscribers: Iterable[Any],
    comment_mentions: Iterable[str],
    new_mentions: Iterable[str],
) -> int:
    """
    Enqueue per-wing Discord channel notifications (with @user mentions) and any
    user-configured Discord DMs for issue assignments, comments, mentions, and state changes.
    Returns the number of queued Celery notification tasks.
    """
    try:
        if not issue or not project:
            return 0

        activities = issue_activities_created or []
        subscriber_ids = [str(uid) for uid in issue_subscribers if str(uid) != str(actor_id)]
        comment_mention_ids = list(dict.fromkeys(str(uid) for uid in comment_mentions if str(uid) != str(actor_id)))
        desc_mention_ids = list(dict.fromkeys(str(uid) for uid in new_mentions if str(uid) != str(actor_id)))

        assignee_ids = [
            str(uid)
            for uid in IssueAssignee.objects.filter(
                issue_id=issue.id,
                project_id=project.id,
            ).values_list("assignee_id", flat=True)
            if str(uid) != str(actor_id)
        ]

        candidate_ids = set(subscriber_ids) | set(comment_mention_ids) | set(desc_mention_ids) | set(assignee_ids)
        if not candidate_ids:
            return 0

        links_by_user = {
            str(link.user_id): link
            for link in UserDiscordLink.objects.filter(user_id__in=candidate_ids)
        }
        channel_id, wing = resolve_wing_channel_for_issue(str(project.id), candidate_ids)
        has_dm_users = any(link.wants_dm_notifications() for link in links_by_user.values())

        if not channel_id and not has_dm_users:
            return 0

        users_by_id = {
            str(u.id): u
            for u in User.objects.filter(id__in=candidate_ids).only(
                "id", "display_name", "first_name", "last_name", "email"
            )
        }

        origin = _get_issue_origin(str(issue.id))
        issue_url = build_issue_url(str(project.workspace.slug), str(project.id), str(issue.id), origin=origin)
        issue_meta = _build_issue_meta(issue, project)
        issue_key = issue_meta["identifier"]
        actor_name = _user_display_name(actor)
        wing_label = f"{wing.name} Wing" if wing else project.name
        footer = f"{project.workspace.name} • {wing_label}"

        comment_ids = [str(a.get("issue_comment")) for a in activities if a.get("issue_comment")]
        comment_map = (
            {str(c.id): c for c in IssueComment.objects.filter(id__in=comment_ids)}
            if comment_ids
            else {}
        )

        state_ids = [
            str(a.get("new_identifier"))
            for a in activities
            if a.get("field") == "state" and a.get("new_identifier")
        ]
        completed_state_ids = (
            {
                str(sid)
                for sid in State.objects.filter(
                    project_id=project.id,
                    pk__in=state_ids,
                    group="completed",
                ).values_list("id", flat=True)
            }
            if state_ids
            else set()
        )

        queued = 0
        notified_comment_mentions: set[str] = set()

        # 1. Comment mentions (channel batch + individual DMs)
        if comment_mention_ids:
            comment_activity = next(
                (a for a in activities if a.get("issue_comment") or a.get("field") == "comment"),
                None,
            )
            comment_obj = (
                comment_map.get(str(comment_activity.get("issue_comment")))
                if comment_activity and comment_activity.get("issue_comment")
                else None
            )
            raw_html = (
                comment_obj.comment_html
                if comment_obj and comment_obj.comment_html
                else (comment_activity.get("new_value") if comment_activity else "")
            )
            snippet = format_html_for_discord(raw_html, max_length=350)
            activity_id = (comment_activity or {}).get("id") or "comment"
            fields = [
                {"name": "Project", "value": project.name, "inline": True},
                {"name": "State", "value": issue.state.name if issue.state else "—", "inline": True},
            ]

            if channel_id:
                mention_text, mention_discord_ids, any_eligible = _build_channel_mentions(
                    comment_mention_ids,
                    "issue_mention",
                    links_by_user,
                    users_by_id,
                )
                if any_eligible:
                    desc = (
                        f"**{actor_name}** mentioned {mention_text or 'you'} in a comment:\n> {snippet}"
                        if snippet
                        else f"**{actor_name}** mentioned {mention_text or 'you'} in a comment."
                    )
                    send_discord_channel_notification.delay(
                        channel_id=channel_id,
                        event_type="issue_mention",
                        payload_data={
                            "content": mention_text,
                            "mention_user_ids": mention_discord_ids,
                            "title": f"Mentioned in {issue_key}: {issue.name}",
                            "description": desc,
                            "url": issue_url,
                            "fields": fields,
                            "footer": footer,
                            "issue": issue_meta,
                        },
                        dedupe_key=f"ch:mention:comment:{issue.id}:{activity_id}:{channel_id}",
                    )
                    queued += 1

            for mention_id in comment_mention_ids:
                notified_comment_mentions.add(mention_id)
                link = links_by_user.get(mention_id)
                if not link or not link.wants_dm_notifications() or not link.allows_event("issue_mention"):
                    continue
                dm_desc = (
                    f"**{actor_name}** mentioned you in a comment:\n> {snippet}"
                    if snippet
                    else f"**{actor_name}** mentioned you in a comment."
                )
                send_discord_dm_notification.delay(
                    user_id=mention_id,
                    event_type="issue_mention",
                    payload_data={
                        "title": f"Mentioned in {issue_key}: {issue.name}",
                        "description": dm_desc,
                        "url": issue_url,
                        "fields": fields,
                        "footer": footer,
                        "issue": issue_meta,
                    },
                    dedupe_key=f"mention:comment:{issue.id}:{activity_id}:{mention_id}",
                )
                queued += 1

        # 2. Description mentions (channel batch + individual DMs)
        remaining_desc_mentions = [m for m in desc_mention_ids if m not in notified_comment_mentions]
        if remaining_desc_mentions:
            fields = [
                {"name": "Project", "value": project.name, "inline": True},
                {"name": "State", "value": issue.state.name if issue.state else "—", "inline": True},
            ]
            if channel_id:
                mention_text, mention_discord_ids, any_eligible = _build_channel_mentions(
                    remaining_desc_mentions,
                    "issue_mention",
                    links_by_user,
                    users_by_id,
                )
                if any_eligible:
                    send_discord_channel_notification.delay(
                        channel_id=channel_id,
                        event_type="issue_mention",
                        payload_data={
                            "content": mention_text,
                            "mention_user_ids": mention_discord_ids,
                            "title": f"Mentioned in {issue_key}: {issue.name}",
                            "description": (
                                f"**{actor_name}** mentioned {mention_text or 'you'} in the work item description."
                            ),
                            "url": issue_url,
                            "fields": fields,
                            "footer": footer,
                            "issue": issue_meta,
                        },
                        dedupe_key=f"ch:mention:desc:{issue.id}:{channel_id}",
                    )
                    queued += 1

            for mention_id in remaining_desc_mentions:
                link = links_by_user.get(mention_id)
                if not link or not link.wants_dm_notifications() or not link.allows_event("issue_mention"):
                    continue
                send_discord_dm_notification.delay(
                    user_id=mention_id,
                    event_type="issue_mention",
                    payload_data={
                        "title": f"Mentioned in {issue_key}: {issue.name}",
                        "description": f"**{actor_name}** mentioned you in the work item description.",
                        "url": issue_url,
                        "fields": fields,
                        "footer": footer,
                        "issue": issue_meta,
                    },
                    dedupe_key=f"mention:desc:{issue.id}:{mention_id}",
                )
                queued += 1

        # 3. Wing channel notifications once per activity (pinging relevant linked users)
        if channel_id:
            default_channel_targets = assignee_ids or subscriber_ids
            for activity in activities:
                issue_detail = activity.get("issue_detail") or {}
                if issue_detail.get("id") and str(issue_detail.get("id")) != str(issue.id):
                    continue
                if activity.get("field") == "description":
                    continue

                classified = _classify_activity(
                    activity=activity,
                    issue=issue,
                    project=project,
                    actor_name=actor_name,
                    comment_map=comment_map,
                    completed_state_ids=completed_state_ids,
                    recipient_id=None,
                )
                if not classified:
                    continue
                event_type, title, description, fields = classified

                if event_type == "issue_assigned" and activity.get("new_identifier"):
                    target_ids = [str(activity["new_identifier"])]
                else:
                    target_ids = default_channel_targets

                target_ids = [uid for uid in target_ids if uid != str(actor_id)]
                mention_text, mention_discord_ids, any_eligible = _build_channel_mentions(
                    target_ids,
                    event_type,
                    links_by_user,
                    users_by_id,
                )
                if not any_eligible:
                    continue

                activity_id = activity.get("id") or f"{event_type}:{activity.get('field')}"
                send_discord_channel_notification.delay(
                    channel_id=channel_id,
                    event_type=event_type,
                    payload_data={
                        "content": mention_text,
                        "mention_user_ids": mention_discord_ids,
                        "title": title,
                        "description": description,
                        "url": issue_url,
                        "fields": fields,
                        "footer": footer,
                        "issue": issue_meta,
                    },
                    dedupe_key=f"ch:sub:{issue.id}:{activity_id}:{channel_id}:{event_type}",
                )
                queued += 1

        # 4. Per-user DMs (only for users with delivery_mode in ('dm', 'both'))
        for subscriber_id in subscriber_ids:
            link = links_by_user.get(subscriber_id)
            if not link or not link.wants_dm_notifications():
                continue
            for activity in activities:
                issue_detail = activity.get("issue_detail") or {}
                if issue_detail.get("id") and str(issue_detail.get("id")) != str(issue.id):
                    continue
                if activity.get("field") == "description":
                    continue

                classified = _classify_activity(
                    activity=activity,
                    issue=issue,
                    project=project,
                    actor_name=actor_name,
                    comment_map=comment_map,
                    completed_state_ids=completed_state_ids,
                    recipient_id=subscriber_id,
                )
                if not classified:
                    continue
                event_type, title, description, fields = classified
                if not link.allows_event(event_type):
                    continue

                activity_id = activity.get("id") or f"{event_type}:{activity.get('field')}"
                send_discord_dm_notification.delay(
                    user_id=subscriber_id,
                    event_type=event_type,
                    payload_data={
                        "title": title,
                        "description": description,
                        "url": issue_url,
                        "fields": fields,
                        "footer": footer,
                        "issue": issue_meta,
                    },
                    dedupe_key=f"sub:{issue.id}:{activity_id}:{subscriber_id}:{event_type}",
                )
                queued += 1

        return queued
    except Exception as exc:
        log_exception(exc, warning=True)
        return 0
