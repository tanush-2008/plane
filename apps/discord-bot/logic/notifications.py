# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

from __future__ import annotations

import re
from datetime import datetime
from typing import Optional

import discord
from pydantic import BaseModel, Field

from logic.plane_client import plane_request

ISSUE_ID_FOOTER_RE = re.compile(r"Issue ID:\s*([0-9a-fA-F-]{36})")


class EmbedFieldPayload(BaseModel):
    name: str
    value: str = "-"
    inline: bool = True


class IssueMetadataPayload(BaseModel):
    id: str
    identifier: str = ""
    name: str = ""
    project_id: str = ""
    workspace_slug: str = ""
    state_name: str = ""
    state_group: str = ""


class NotifyRequestPayload(BaseModel):
    discord_user_id: Optional[str] = None
    channel_id: Optional[str] = None
    dm_channel_id: Optional[str] = None
    content: str = ""
    mention_user_ids: list[str] = Field(default_factory=list)
    event_type: str = "notification"
    title: str
    description: str = ""
    url: str = ""
    color: int = 0x5865F2
    fields: list[EmbedFieldPayload] = Field(default_factory=list)
    footer: str = "Plane Notifications"
    timestamp: Optional[str] = None
    issue: Optional[IssueMetadataPayload] = None


def extract_issue_id_from_message(message: discord.Message | None) -> str | None:
    if not message or not message.embeds:
        return None
    footer_text = message.embeds[0].footer.text if message.embeds[0].footer else None
    if not footer_text:
        return None
    match = ISSUE_ID_FOOTER_RE.search(footer_text)
    return match.group(1) if match else None


class IssueNotificationView(discord.ui.View):
    """Persistent action buttons attached to Plane issue notification DMs."""

    def __init__(self, url: str = "", include_actions: bool = True, state_group: str = ""):
        super().__init__(timeout=None)
        if url:
            self.add_item(
                discord.ui.Button(
                    label="Open in Plane",
                    style=discord.ButtonStyle.link,
                    url=url,
                )
            )
        if not include_actions:
            self.remove_item(self.mark_in_progress)
            self.remove_item(self.mark_done)
        elif state_group == "completed":
            self.remove_item(self.mark_done)

    async def _handle_issue_action(self, interaction: discord.Interaction, action: str) -> None:
        issue_id = extract_issue_id_from_message(interaction.message)
        if not issue_id:
            await interaction.response.send_message("❌ Could not identify the work item for this message.", ephemeral=True)
            return

        await interaction.response.defer(ephemeral=True)
        status_code, data = await plane_request(
            "POST",
            "/api/vj-startups/internal/discord/issue-action/",
            payload={
                "discord_user_id": str(interaction.user.id),
                "issue_id": issue_id,
                "action": action,
            },
        )
        if status_code != 200:
            err = data.get("error") or f"Plane API returned HTTP {status_code}."
            await interaction.followup.send(f"❌ {err}", ephemeral=True)
            return

        identifier = data.get("identifier") or issue_id
        state_name = data.get("state_name") or ("In Progress" if action == "in_progress" else "Done")
        await interaction.followup.send(f"✅ Updated **{identifier}** to **{state_name}**.", ephemeral=True)

        # Refresh the State field on the original DM embed when possible.
        try:
            if interaction.message and interaction.message.embeds:
                old_embed = interaction.message.embeds[0]
                updated_embed = discord.Embed(
                    title=old_embed.title,
                    description=old_embed.description,
                    url=old_embed.url,
                    color=discord.Color.green() if data.get("state_group") == "completed" else old_embed.color,
                    timestamp=old_embed.timestamp,
                )
                replaced_state = False
                for field in old_embed.fields:
                    if field.name == "State":
                        updated_embed.add_field(name="State", value=state_name, inline=field.inline)
                        replaced_state = True
                    else:
                        updated_embed.add_field(name=field.name, value=field.value, inline=field.inline)
                if not replaced_state:
                    updated_embed.add_field(name="State", value=state_name, inline=True)
                if old_embed.footer and old_embed.footer.text:
                    updated_embed.set_footer(text=old_embed.footer.text)
                issue_url = data.get("url") or (old_embed.url or "")
                new_view = IssueNotificationView(
                    url=issue_url,
                    include_actions=True,
                    state_group=str(data.get("state_group") or ""),
                )
                await interaction.message.edit(embed=updated_embed, view=new_view)
        except Exception:
            pass

    @discord.ui.button(
        label="In Progress",
        style=discord.ButtonStyle.secondary,
        emoji="⏳",
        custom_id="plane_notif_in_progress",
    )
    async def mark_in_progress(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._handle_issue_action(interaction, "in_progress")

    @discord.ui.button(
        label="Mark Done",
        style=discord.ButtonStyle.success,
        emoji="✅",
        custom_id="plane_notif_done",
    )
    async def mark_done(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._handle_issue_action(interaction, "done")


def build_discord_embed(payload: NotifyRequestPayload) -> discord.Embed:
    parsed_ts = None
    if payload.timestamp:
        try:
            parsed_ts = datetime.fromisoformat(payload.timestamp.replace("Z", "+00:00"))
        except ValueError:
            parsed_ts = None

    embed = discord.Embed(
        title=payload.title[:256],
        description=payload.description[:4096] if payload.description else None,
        url=payload.url or None,
        color=discord.Color(payload.color),
        timestamp=parsed_ts,
    )
    for field in payload.fields[:25]:
        embed.add_field(
            name=field.name[:256],
            value=(field.value or "-")[:1024],
            inline=field.inline,
        )

    footer_text = payload.footer or "Plane Notifications"
    if payload.issue and payload.issue.id:
        footer_text = f"{footer_text} • Issue ID: {payload.issue.id}"
    embed.set_footer(text=footer_text[:2048])
    return embed


def build_notification_view(payload: NotifyRequestPayload) -> discord.ui.View | None:
    has_issue = bool(payload.issue and payload.issue.id and payload.event_type != "test")
    if not payload.url and not has_issue:
        return None
    return IssueNotificationView(
        url=payload.url,
        include_actions=has_issue,
        state_group=payload.issue.state_group if payload.issue else "",
    )
