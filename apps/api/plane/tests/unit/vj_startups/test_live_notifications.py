# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

import base64
import json
import uuid
from unittest.mock import MagicMock, patch

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from django.utils import timezone
from rest_framework.test import APIRequestFactory, force_authenticate

from plane.vj_startups import config
from plane.vj_startups.models.fcm import NotificationDeviceToken
from plane.vj_startups.services import live_notifications
from plane.vj_startups.views.notifications import (
    NotificationDeviceTokenEndpoint,
    PushNotificationConfigEndpoint,
)


def _fake_service_account():
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("utf-8")
    return {
        "type": "service_account",
        "project_id": "vj-test-project",
        "client_email": "fcm-test@vj-test-project.iam.gserviceaccount.com",
        "private_key": pem,
        "token_uri": "https://oauth2.googleapis.com/token",
    }


def _fake_notification(**overrides):
    notif = MagicMock()
    notif.id = overrides.get("id", uuid.uuid4())
    notif.workspace_id = overrides.get("workspace_id", uuid.uuid4())
    notif.workspace = MagicMock(slug=overrides.get("workspace_slug", "vj-startups"))
    notif.project_id = overrides.get("project_id", uuid.uuid4())
    notif.receiver_id = overrides.get("receiver_id", uuid.uuid4())
    notif.triggered_by_id = overrides.get("triggered_by_id", uuid.uuid4())
    notif.entity_identifier = overrides.get("entity_identifier", uuid.uuid4())
    notif.entity_name = "issue"
    notif.title = overrides.get("title", "Assigned issue to you")
    notif.sender = overrides.get("sender", "in_app:issue_activities:assigned")
    notif.data = {
        "issue": {
            "id": str(notif.entity_identifier),
            "name": "Ship live notifications",
            "identifier": "VJ",
            "sequence_id": 42,
        }
    }
    notif.created_at = timezone.now()
    return notif


@pytest.fixture(autouse=True)
def clean_fcm_env(monkeypatch):
    for key in (
        "FIREBASE_SERVICE_ACCOUNT_JSON",
        "FIREBASE_SERVICE_ACCOUNT_FILE",
        "FIREBASE_API_KEY",
        "FIREBASE_AUTH_DOMAIN",
        "FIREBASE_PROJECT_ID",
        "FIREBASE_STORAGE_BUCKET",
        "FIREBASE_MESSAGING_SENDER_ID",
        "FIREBASE_APP_ID",
        "FIREBASE_VAPID_KEY",
    ):
        monkeypatch.delenv(key, raising=False)
    live_notifications._token_cache.update({"access_token": None, "expires_at": 0.0, "client_email": None})


@pytest.mark.unit
class TestLiveNotificationsConfig:
    def test_fcm_disabled_by_default_without_secrets(self):
        cfg = config.fcm_web_config()
        assert cfg["fcm_enabled"] is False
        assert cfg["firebase_config"] is None
        assert cfg["vapid_key"] is None
        assert cfg["service_worker_url"] == "/firebase-messaging-sw.js"

    def test_base64_service_account_and_web_vars_enable_fcm(self, monkeypatch):
        sa = _fake_service_account()
        encoded = base64.b64encode(json.dumps(sa).encode("utf-8")).decode("utf-8")
        monkeypatch.setenv("FIREBASE_SERVICE_ACCOUNT_JSON", encoded)
        monkeypatch.setenv("FIREBASE_API_KEY", "AIzaTestKey")
        monkeypatch.setenv("FIREBASE_MESSAGING_SENDER_ID", "1234567890")
        monkeypatch.setenv("FIREBASE_APP_ID", "1:1234567890:web:abcdef")
        monkeypatch.setenv("FIREBASE_VAPID_KEY", "BTestVapidKey")

        cfg = config.fcm_web_config()
        assert cfg["fcm_enabled"] is True
        assert cfg["firebase_config"]["projectId"] == "vj-test-project"
        assert cfg["firebase_config"]["authDomain"] == "vj-test-project.firebaseapp.com"
        assert cfg["vapid_key"] == "BTestVapidKey"


@pytest.mark.unit
class TestRealtimeDispatch:
    def test_publish_websocket_notifications_pushes_to_redis_pipeline(self):
        notif = _fake_notification(sender="in_app:issue_activities:mentioned")
        mock_redis = MagicMock()
        mock_pipe = mock_redis.pipeline.return_value

        with patch.object(live_notifications, "redis_instance", return_value=mock_redis):
            count = live_notifications.publish_websocket_notifications([notif], workspace_slug="vj-startups")

        assert count == 1
        channel, raw_payload = mock_pipe.publish.call_args.args
        assert channel == config.NOTIFICATIONS_REDIS_CHANNEL
        payload = json.loads(raw_payload)
        assert payload["id"] == str(notif.id)
        assert payload["receiver_id"] == str(notif.receiver_id)
        assert payload["is_mentioned"] is True
        assert payload["url"] == f"/vj-startups/projects/{notif.project_id}/issues/{notif.entity_identifier}"
        mock_pipe.execute.assert_called_once()

    def test_publish_handles_redis_errors_gracefully(self):
        notif = _fake_notification()
        with patch.object(live_notifications, "redis_instance", side_effect=RuntimeError("redis down")):
            assert live_notifications.publish_websocket_notifications([notif]) == 0

    def test_send_fcm_notifications_sends_and_prunes_unregistered_tokens(self, monkeypatch):
        sa = _fake_service_account()
        monkeypatch.setenv("FIREBASE_SERVICE_ACCOUNT_JSON", json.dumps(sa))
        notif = _fake_notification()

        token_ok = "fcm-token-valid"
        token_dead = "fcm-token-dead"

        token_res = MagicMock(status_code=200)
        token_res.raise_for_status.return_value = None
        token_res.json.return_value = {"access_token": "ya29.test-token", "expires_in": 3600}

        ok_send = MagicMock(ok=True, status_code=200, text="{}")
        dead_payload = '{"error":{"status":"NOT_FOUND","details":[{"errorCode":"UNREGISTERED"}]}}'
        dead_send = MagicMock(ok=False, status_code=404, text=dead_payload)

        with (
            patch.object(NotificationDeviceToken, "objects") as mgr,
            patch.object(live_notifications.requests, "post", side_effect=[token_res, ok_send, dead_send]) as post_mock,
        ):
            mgr.filter.return_value.values.return_value = [
                {"user_id": notif.receiver_id, "token": token_ok},
                {"user_id": notif.receiver_id, "token": token_dead},
            ]
            sent = live_notifications.send_fcm_notifications([notif], workspace_slug="vj-startups")

        assert sent == 1
        assert post_mock.call_count == 3
        mgr.filter.return_value.update.assert_called_once_with(is_active=False)

    def test_fcm_message_body_only_sets_https_link(self, monkeypatch):
        event = {
            "id": "notif-1",
            "workspace_slug": "vj-startups",
            "project_id": "proj-1",
            "entity_identifier": "issue-1",
            "title": "Assigned to you",
            "url": "/vj-startups/projects/proj-1/issues/issue-1",
            "issue": {"identifier": "VJS", "sequence_id": 7, "name": "Live alerts"},
        }
        monkeypatch.setenv("WEB_URL", "http://localhost:3000")
        with patch.object(live_notifications.settings, "WEB_URL", "http://localhost:3000", create=True):
            local_body = live_notifications._build_fcm_message_body("tok-1", event)
        assert "fcm_options" not in local_body["message"]["webpush"]

        monkeypatch.setenv("WEB_URL", "https://vjos.vjstartup.com/")
        with patch.object(live_notifications.settings, "WEB_URL", "https://vjos.vjstartup.com/", create=True):
            prod_body = live_notifications._build_fcm_message_body("tok-1", event)
        assert prod_body["message"]["webpush"]["fcm_options"]["link"] == (
            "https://vjos.vjstartup.com/vj-startups/projects/proj-1/issues/issue-1"
        )


@pytest.mark.unit
class TestNotificationEndpoints:
    def test_push_config_endpoint_never_leaks_service_account(self, monkeypatch):
        sa = _fake_service_account()
        monkeypatch.setenv("FIREBASE_SERVICE_ACCOUNT_JSON", json.dumps(sa))
        user = MagicMock(id=uuid.uuid4(), is_authenticated=True)
        req = APIRequestFactory().get("/api/vj-startups/notifications/push-config/")
        force_authenticate(req, user=user)

        with patch.object(NotificationDeviceToken, "objects") as mgr:
            mgr.filter.return_value.count.return_value = 2
            res = PushNotificationConfigEndpoint.as_view()(req)

        assert res.status_code == 200
        assert res.data["websocket_enabled"] is True
        assert res.data["websocket_path"] == "/live/notifications/"
        assert res.data["active_devices"] == 2
        assert "private_key" not in json.dumps(res.data)

    def test_device_token_register_and_delete(self):
        user = MagicMock(id=uuid.uuid4(), is_authenticated=True)
        factory = APIRequestFactory()

        bad_req = factory.post("/api/vj-startups/notifications/push-tokens/", {"token": ""}, format="json")
        force_authenticate(bad_req, user=user)
        assert NotificationDeviceTokenEndpoint.as_view()(bad_req).status_code == 400

        req = factory.post(
            "/api/vj-startups/notifications/push-tokens/",
            {"token": "fcm-browser-token-123", "device_type": "web"},
            format="json",
        )
        force_authenticate(req, user=user)
        with patch.object(NotificationDeviceToken, "all_objects") as all_mgr:
            saved_obj = MagicMock(id=uuid.uuid4(), is_active=True, device_type="web")
            all_mgr.update_or_create.return_value = (saved_obj, True)
            res = NotificationDeviceTokenEndpoint.as_view()(req)
        assert res.status_code == 200
        assert res.data["is_active"] is True

        del_req = factory.delete(
            "/api/vj-startups/notifications/push-tokens/",
            {"token": "fcm-browser-token-123"},
            format="json",
        )
        force_authenticate(del_req, user=user)
        with patch.object(NotificationDeviceToken, "objects") as mgr:
            mgr.filter.return_value.filter.return_value.update.return_value = 1
            del_res = NotificationDeviceTokenEndpoint.as_view()(del_req)
        assert del_res.status_code == 200
        assert del_res.data["deactivated"] == 1
