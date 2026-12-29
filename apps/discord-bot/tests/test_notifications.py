# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

from pathlib import Path
import sys
import unittest
from unittest.mock import AsyncMock, MagicMock, PropertyMock, patch

BOT_DIR = Path(__file__).resolve().parents[1]
if str(BOT_DIR) not in sys.path:
    sys.path.insert(0, str(BOT_DIR))


class TestDiscordBotNotifications(unittest.TestCase):
    def test_embed_and_issue_id_footer_extraction(self):
        try:
            from logic.notifications import (
                NotifyRequestPayload,
                build_discord_embed,
                extract_issue_id_from_message,
            )
        except ImportError as exc:
            self.skipTest(f"Bot dependencies not installed in current Python environment: {exc}")

        issue_uuid = "11111111-2222-3333-4444-555555555555"
        payload = NotifyRequestPayload(
            channel_id="1482354101931999425",
            content="<@123456789012345678>",
            mention_user_ids=["123456789012345678"],
            event_type="issue_assigned",
            title="Assigned to you: PROJ-42 Setup Discord alerts",
            description="Test description",
            url="https://vjos.vjstartup.com/vj-startups/projects/1/issues/2",
            footer="VJ Startups • Infra Wing",
            issue={
                "id": issue_uuid,
                "identifier": "PROJ-42",
                "name": "Setup Discord alerts",
                "project_id": "1",
                "workspace_slug": "vj-startups",
                "state_name": "Todo",
                "state_group": "unstarted",
            },
        )
        embed = build_discord_embed(payload)
        self.assertIn(f"Issue ID: {issue_uuid}", embed.footer.text)

        mock_msg = MagicMock()
        mock_msg.embeds = [embed]
        self.assertEqual(extract_issue_id_from_message(mock_msg), issue_uuid)

    def test_internal_notify_channel_dm_and_resolve_member(self):
        try:
            import os
            os.environ["DISABLE_BOT_AUTOSTART"] = "1"
            from fastapi.testclient import TestClient
            import main as bot_main
        except ImportError as exc:
            self.skipTest(f"Bot dependencies not installed in current Python environment: {exc}")

        client = TestClient(bot_main.app)

        with patch.object(bot_main, "DISCORD_INTERNAL_TOKEN", "bot-internal-secret"):
            unauth = client.post("/internal/notify", json={"discord_user_id": "123", "title": "T"})
            self.assertEqual(unauth.status_code, 401)

            # Channel delivery
            mock_sent = MagicMock(id=555666, channel=MagicMock(id=1482354101931999425))
            mock_text_channel = MagicMock()
            mock_text_channel.send = AsyncMock(return_value=mock_sent)

            # Member resolution
            mock_member = MagicMock(id=123456789012345678, bot=False, global_name="Manoj", display_name="Manoj")
            mock_member.name = "manojkumar"
            mock_guild = MagicMock(members=[mock_member])

            with (
                patch.object(bot_main.bot, "is_ready", return_value=True),
                patch.object(bot_main.bot, "get_channel", return_value=mock_text_channel),
                patch.object(type(bot_main.bot), "guilds", new_callable=PropertyMock, return_value=[mock_guild]),
            ):
                ch_resp = client.post(
                    "/internal/notify",
                    json={
                        "channel_id": "1482354101931999425",
                        "content": "<@123456789012345678>",
                        "mention_user_ids": ["123456789012345678"],
                        "event_type": "issue_assigned",
                        "title": "Assigned",
                    },
                    headers={"X-Internal-Token": "bot-internal-secret"},
                )
                self.assertEqual(ch_resp.status_code, 200)
                self.assertEqual(ch_resp.json()["channel_id"], "1482354101931999425")
                mock_text_channel.send.assert_awaited_once()

                res_resp = client.get(
                    "/internal/resolve-member",
                    params={"username": "@manojkumar"},
                    headers={"X-Internal-Token": "bot-internal-secret"},
                )
                self.assertEqual(res_resp.status_code, 200)
                self.assertEqual(res_resp.json()["discord_user_id"], "123456789012345678")


if __name__ == "__main__":
    unittest.main()
