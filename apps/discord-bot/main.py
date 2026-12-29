# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

import asyncio
import hmac
import os

import discord
from discord.ext import commands
from fastapi import FastAPI, Header, HTTPException, Query
import uvicorn

from config import DISCORD_INTERNAL_TOKEN, INTERNAL_API_PORT, TOKEN
from bot_base import bot
import human_bingo
from logic.notifications import (
    NotifyRequestPayload,
    build_discord_embed,
    build_notification_view,
)

# FastAPI App for Health Checks and Plane Notification Delivery
app = FastAPI()


def _verify_internal_token(x_internal_token: str | None) -> None:
    if not DISCORD_INTERNAL_TOKEN or not x_internal_token or not hmac.compare_digest(
        DISCORD_INTERNAL_TOKEN, x_internal_token.strip()
    ):
        raise HTTPException(status_code=401, detail="Unauthorized")


@app.get("/")
async def home():
    return {"status": "Bot is alive"}


@app.get("/health")
async def health():
    return {"status": "ok", "latency": round(bot.latency * 1000, 2) if bot.is_ready() else "connecting"}


@app.get("/internal/resolve-member")
async def internal_resolve_member(
    username: str = Query(..., min_length=1),
    x_internal_token: str | None = Header(default=None, alias="X-Internal-Token"),
):
    _verify_internal_token(x_internal_token)
    if not bot.is_ready():
        raise HTTPException(status_code=503, detail="Discord bot gateway is not ready yet")

    target = username.strip().lstrip("@").lower()
    for guild in bot.guilds:
        for member in guild.members:
            if member.bot:
                continue
            candidates = [
                (member.name or "").lower(),
                (member.global_name or "").lower(),
                (member.display_name or "").lower(),
            ]
            if target in candidates:
                return {
                    "discord_user_id": str(member.id),
                    "discord_username": str(member.name),
                    "display_name": str(member.display_name),
                }

    raise HTTPException(status_code=404, detail=f"No server member matching '@{username.strip().lstrip('@')}' was found.")


@app.post("/internal/notify")
async def internal_notify(
    payload: NotifyRequestPayload,
    x_internal_token: str | None = Header(default=None, alias="X-Internal-Token"),
):
    _verify_internal_token(x_internal_token)

    if not bot.is_ready():
        raise HTTPException(status_code=503, detail="Discord bot gateway is not ready yet")

    embed = build_discord_embed(payload)
    view = build_notification_view(payload)
    send_kwargs: dict = {"embed": embed}
    if view is not None:
        send_kwargs["view"] = view

    # Per-wing / server channel delivery
    if payload.channel_id:
        if not payload.channel_id.isdigit():
            raise HTTPException(status_code=400, detail="Invalid channel_id")
        cid = int(payload.channel_id)
        try:
            channel = bot.get_channel(cid) or await bot.fetch_channel(cid)
        except discord.NotFound:
            raise HTTPException(status_code=404, detail="Discord channel not found")
        except discord.Forbidden:
            raise HTTPException(status_code=403, detail="Bot lacks access to target Discord channel")
        except discord.HTTPException as exc:
            raise HTTPException(status_code=502, detail=f"Discord API error fetching channel: {exc}")

        if payload.content:
            send_kwargs["content"] = payload.content[:2000]
        mention_objs = [discord.Object(id=int(uid)) for uid in payload.mention_user_ids if str(uid).isdigit()]
        send_kwargs["allowed_mentions"] = discord.AllowedMentions(users=mention_objs, everyone=False, roles=False)

        try:
            message = await channel.send(**send_kwargs)
        except discord.Forbidden:
            raise HTTPException(status_code=403, detail="Bot lacks permission to send messages in target channel")
        except discord.HTTPException as exc:
            raise HTTPException(status_code=502, detail=f"Discord API error sending channel message: {exc}")

        return {
            "delivered": True,
            "channel_id": str(message.channel.id),
            "message_id": str(message.id),
        }

    # Direct message delivery
    if not payload.discord_user_id or not payload.discord_user_id.isdigit():
        raise HTTPException(status_code=400, detail="Invalid or missing discord_user_id / channel_id")

    uid = int(payload.discord_user_id)
    try:
        user = bot.get_user(uid) or await bot.fetch_user(uid)
    except discord.NotFound:
        raise HTTPException(status_code=404, detail="Discord user not found")
    except discord.HTTPException as exc:
        raise HTTPException(status_code=502, detail=f"Discord API error fetching user: {exc}")

    try:
        message = await user.send(**send_kwargs)
    except discord.Forbidden:
        raise HTTPException(
            status_code=403,
            detail="Discord DMs are disabled or blocked for this user (code 50007). "
            "Enable 'Direct Messages' for this server in Discord privacy settings.",
        )
    except discord.HTTPException as exc:
        raise HTTPException(status_code=502, detail=f"Discord API error sending DM: {exc}")

    return {
        "delivered": True,
        "dm_channel_id": str(message.channel.id),
        "message_id": str(message.id),
    }


async def load_extensions():
    extensions = [
        "cogs.general",
        "cogs.tasks",
        "cogs.wings",
        "cogs.meetings",
        "cogs.analytics",
        "cogs.admin",
        "cogs.events",
        "cogs.plane_link",
    ]
    for ext in extensions:
        try:
            await bot.load_extension(ext)
            print(f"✅ Loaded extension: {ext}")
        except Exception as e:
            print(f"❌ Failed to load extension {ext}: {e}")


@bot.event
async def on_ready():
    # Human Bingo setup
    if not getattr(bot, "bingo_loaded", False):
        try:
            await human_bingo.setup(bot)
            bot.bingo_loaded = True
            print("✅ Human Bingo module loaded.")
        except Exception as e:
            print(f"❌ Human Bingo load failed: {e}")

    print(f"🚀 {bot.user} is online and operational!")


@bot.event
async def on_command_error(ctx, error):
    if isinstance(error, commands.CommandNotFound):
        return
    print(f"❌ Command Error: {error}")


async def start_bot():
    async with bot:
        await load_extensions()
        await bot.start(TOKEN)


async def main():
    config = uvicorn.Config(app, host="0.0.0.0", port=INTERNAL_API_PORT, log_level="info")
    server = uvicorn.Server(config)

    if TOKEN:
        await asyncio.gather(server.serve(), start_bot())
    else:
        print("⚠️ DISCORD_TOKEN is not set; starting FastAPI server only.")
        await server.serve()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
else:
    # ASGI entry point (e.g., uvicorn main:app)
    @app.on_event("startup")
    async def startup_event():
        if TOKEN and os.getenv("DISABLE_BOT_AUTOSTART") != "1":
            asyncio.create_task(start_bot())
