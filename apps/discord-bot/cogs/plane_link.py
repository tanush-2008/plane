# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

from __future__ import annotations

from typing import Optional

import discord
from discord import app_commands
from discord.ext import commands

from config import APP_BASE_URL
from logic.notifications import IssueNotificationView
from logic.plane_client import plane_request
from utils import is_wing_master

DELIVERY_MODE_LABELS = {
    "wing_channel": "Wing Channel (@mentions)",
    "dm": "Direct Message (DM)",
    "both": "Wing Channel & DM",
}


def _format_preferences_embed(user_info: dict, discord_info: dict) -> discord.Embed:
    is_enabled = bool(discord_info.get("is_enabled", True))
    delivery_mode = str(discord_info.get("delivery_mode") or "wing_channel")
    wing_name = str(discord_info.get("wing_name") or "")
    wing_channel_configured = bool(discord_info.get("wing_channel_configured"))

    color = discord.Color.green() if is_enabled else discord.Color.orange()
    embed = discord.Embed(
        title="🔔 Plane Discord Notifications",
        description=(
            f"Linked to **{user_info.get('display_name') or user_info.get('email')}** "
            f"(`{user_info.get('email')}`)"
        ),
        color=color,
    )
    embed.add_field(
        name="Notifications",
        value="✅ Enabled" if is_enabled else "⏸️ Paused",
        inline=True,
    )
    embed.add_field(
        name="Delivery Mode",
        value=DELIVERY_MODE_LABELS.get(delivery_mode, delivery_mode),
        inline=True,
    )
    if wing_name:
        channel_note = "✅ Configured" if wing_channel_configured else "⚠️ No channel set"
        embed.add_field(name=f"Wing ({wing_name})", value=channel_note, inline=True)

    if discord_info.get("last_error"):
        embed.add_field(
            name="Last Delivery Note",
            value=str(discord_info["last_error"])[:1024],
            inline=False,
        )

    toggle_lines = [
        ("Issue assigned", "notify_issue_assigned"),
        ("@Mentions", "notify_issue_mention"),
        ("Comments", "notify_issue_comment"),
        ("State changes", "notify_issue_state_change"),
        ("Issue completed", "notify_issue_completed"),
        ("Property changes", "notify_issue_property_change"),
        ("Invites & onboarding", "notify_invites_and_onboarding"),
        ("Reminders", "notify_reminders"),
    ]
    summary = "\n".join(
        f"{'✅' if discord_info.get(key) else '⬜'} {label}" for label, key in toggle_lines
    )
    embed.add_field(name="Subscribed Events", value=summary, inline=False)
    embed.set_footer(text="Customize individual events in Plane -> Profile -> Notifications")
    return embed


class NotificationPrefsView(discord.ui.View):
    def __init__(self, is_enabled: bool):
        super().__init__(timeout=180)
        self.is_enabled = is_enabled
        self.toggle_button.label = "Pause Notifications" if is_enabled else "Resume Notifications"
        self.toggle_button.style = (
            discord.ButtonStyle.secondary if is_enabled else discord.ButtonStyle.success
        )
        if APP_BASE_URL:
            self.add_item(
                discord.ui.Button(
                    label="Open Plane Settings",
                    style=discord.ButtonStyle.link,
                    url=f"{APP_BASE_URL}/settings/profile/notifications",
                )
            )

    @discord.ui.button(label="Pause Notifications", style=discord.ButtonStyle.secondary)
    async def toggle_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.defer(ephemeral=True)
        new_state = not self.is_enabled
        status_code, data = await plane_request(
            "PATCH",
            "/api/vj-startups/internal/discord/preferences/",
            payload={
                "discord_user_id": str(interaction.user.id),
                "is_enabled": new_state,
            },
        )
        if status_code != 200:
            err = data.get("error") or f"Failed to update preferences (HTTP {status_code})."
            await interaction.followup.send(f"❌ {err}", ephemeral=True)
            return

        user_info = data.get("user") or {}
        discord_info = data.get("discord") or {}
        embed = _format_preferences_embed(user_info, discord_info)
        await interaction.edit_original_response(
            embed=embed,
            view=NotificationPrefsView(is_enabled=bool(discord_info.get("is_enabled", True))),
        )


class PlaneLinkCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @commands.Cog.listener()
    async def on_ready(self):
        if not getattr(self.bot, "_plane_notif_view_loaded", False):
            self.bot.add_view(IssueNotificationView())
            self.bot._plane_notif_view_loaded = True

    @app_commands.command(name="link", description="Link your Discord account to Plane using a verification code")
    @app_commands.describe(code="One-time verification code generated in Plane Profile -> Notifications")
    async def link_account(self, interaction: discord.Interaction, code: Optional[str] = None):
        if not code or not code.strip():
            settings_hint = (
                f"\nOpen settings: {APP_BASE_URL}/settings/profile/notifications"
                if APP_BASE_URL
                else ""
            )
            await interaction.response.send_message(
                "To link your Discord account with Plane:\n"
                "1. Open **Plane -> Profile Settings -> Notifications**.\n"
                "2. Generate a verification code (or enter your Discord username directly).\n"
                "3. Run `/link <code>` here." + settings_hint,
                ephemeral=True,
            )
            return

        await interaction.response.defer(ephemeral=True)
        status_code, data = await plane_request(
            "POST",
            "/api/vj-startups/internal/discord/link/",
            payload={
                "code": code.strip(),
                "discord_user_id": str(interaction.user.id),
                "discord_username": str(interaction.user.name),
            },
        )
        if status_code != 200:
            err = data.get("error") or f"Unable to link account (HTTP {status_code})."
            await interaction.followup.send(f"❌ {err}", ephemeral=True)
            return

        user_info = data.get("user") or {}
        email = user_info.get("email") or "your Plane account"
        await interaction.followup.send(
            f"✅ Linked your Discord account to **{email}**!\n"
            "You will now receive Plane `@mentions` in your wing channels (and/or DMs based on your settings). "
            "Use `/notifications` anytime to inspect or pause alerts.",
            ephemeral=True,
        )

    @app_commands.command(name="unlink", description="Unlink your Discord account from Plane notifications")
    async def unlink_account(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        status_code, data = await plane_request(
            "POST",
            "/api/vj-startups/internal/discord/unlink/",
            payload={"discord_user_id": str(interaction.user.id)},
        )
        if status_code != 200:
            err = data.get("error") or f"Unable to unlink account (HTTP {status_code})."
            await interaction.followup.send(f"❌ {err}", ephemeral=True)
            return

        email = data.get("email") or "Plane"
        await interaction.followup.send(
            f"✅ Unlinked your Discord account from **{email}**.",
            ephemeral=True,
        )

    @app_commands.command(name="notifications", description="View or pause your Plane Discord notifications")
    async def notifications_status(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        status_code, data = await plane_request(
            "GET",
            "/api/vj-startups/internal/discord/preferences/",
            params={"discord_user_id": str(interaction.user.id)},
        )
        if status_code == 404:
            await interaction.followup.send(
                "Your Discord account is not linked to Plane yet.\n"
                "Open **Plane -> Profile Settings -> Notifications** and generate a code or link by username.",
                ephemeral=True,
            )
            return
        if status_code != 200:
            err = data.get("error") or f"Unable to fetch notification settings (HTTP {status_code})."
            await interaction.followup.send(f"❌ {err}", ephemeral=True)
            return

        user_info = data.get("user") or {}
        discord_info = data.get("discord") or {}
        embed = _format_preferences_embed(user_info, discord_info)
        view = NotificationPrefsView(is_enabled=bool(discord_info.get("is_enabled", True)))
        await interaction.followup.send(embed=embed, view=view, ephemeral=True)

    @app_commands.command(
        name="setwingchannel",
        description="Bind a Discord channel to a Plane Wing for issue notifications (Wing Master / Admin)",
    )
    @app_commands.describe(
        wing="Wing name or slug in Plane (e.g., Infra, Vision, Talent)",
        channel="Target Discord text channel (defaults to the current channel)",
    )
    async def set_wing_channel(
        self,
        interaction: discord.Interaction,
        wing: str,
        channel: Optional[discord.TextChannel] = None,
    ):
        if not is_wing_master(interaction.user, wing):
            await interaction.response.send_message(
                f"❌ Restricted to Admins or {wing} Wing Masters.",
                ephemeral=True,
            )
            return

        target_channel = channel or interaction.channel
        if not target_channel or not isinstance(target_channel, discord.abc.GuildChannel):
            await interaction.response.send_message(
                "❌ Please run this in a server text channel or select a channel.",
                ephemeral=True,
            )
            return

        await interaction.response.defer(ephemeral=True)
        status_code, data = await plane_request(
            "POST",
            "/api/vj-startups/internal/discord/wing-channel/",
            payload={
                "wing": wing.strip(),
                "channel_id": str(target_channel.id),
                "enabled": True,
            },
        )
        if status_code != 200:
            err = data.get("error") or f"Failed to map wing channel (HTTP {status_code})."
            await interaction.followup.send(f"❌ {err}", ephemeral=True)
            return

        wing_info = data.get("wing") or {}
        wing_name = wing_info.get("name") or wing
        await interaction.followup.send(
            f"✅ Plane notifications for **{wing_name}** will now be posted in {target_channel.mention}.",
            ephemeral=True,
        )


async def setup(bot: commands.Bot):
    await bot.add_cog(PlaneLinkCog(bot))
