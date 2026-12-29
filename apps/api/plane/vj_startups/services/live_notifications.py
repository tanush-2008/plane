# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""
Real-time notification dispatch bridging Celery notifications to:
  1. Redis pub/sub -> `apps/live` WebSocket connections (instant in-app bell & toasts)
  2. Firebase Cloud Messaging HTTP v1 (background browser push when enabled)
"""

import json
import os
import threading
import time

import jwt
import requests
from django.conf import settings
from django.utils import timezone

from plane.settings.redis import redis_instance
from plane.utils.exception_logger import log_exception
from plane.vj_startups.config import NOTIFICATIONS_REDIS_CHANNEL, fcm_service_account
from plane.vj_startups.models.fcm import NotificationDeviceToken

FCM_SCOPE = "https://www.googleapis.com/auth/firebase.messaging"
OAUTH_TOKEN_URL = "https://oauth2.googleapis.com/token"
FCM_ENDPOINT_TEMPLATE = "https://fcm.googleapis.com/v1/projects/{project_id}/messages:send"

_token_lock = threading.Lock()
_token_cache = {"access_token": None, "expires_at": 0.0, "client_email": None}


def _notification_issue_url(event):
    slug = event.get("workspace_slug")
    project_id = event.get("project_id")
    issue_id = event.get("entity_identifier")
    if slug and project_id and issue_id:
        return f"/{slug}/projects/{project_id}/issues/{issue_id}"
    return f"/{slug}/notifications" if slug else "/"


def build_realtime_payload(notification, workspace_slug=None):
    """Build a compact JSON-serializable event for WebSocket and FCM delivery."""
    issue_data = (notification.data or {}).get("issue") if isinstance(notification.data, dict) else None
    ws_slug = workspace_slug or getattr(getattr(notification, "workspace", None), "slug", None)
    sender = str(getattr(notification, "sender", "") or "")
    title = str(getattr(notification, "title", "") or "New notification").strip() or "New notification"
    created = getattr(notification, "created_at", None) or timezone.now()

    payload = {
        "type": "notification.created",
        "id": str(notification.id),
        "workspace_id": str(notification.workspace_id) if notification.workspace_id else None,
        "workspace_slug": ws_slug,
        "project_id": str(notification.project_id) if notification.project_id else None,
        "receiver_id": str(notification.receiver_id),
        "triggered_by_id": str(notification.triggered_by_id) if notification.triggered_by_id else None,
        "entity_identifier": str(notification.entity_identifier) if notification.entity_identifier else None,
        "entity_name": str(getattr(notification, "entity_name", "") or "issue"),
        "title": title,
        "sender": sender,
        "is_mentioned": "mentioned" in sender.lower(),
        "issue": issue_data if isinstance(issue_data, dict) else None,
        "created_at": created.isoformat() if hasattr(created, "isoformat") else str(created),
    }
    payload["url"] = _notification_issue_url(payload)
    return payload


def publish_websocket_notifications(notifications, workspace_slug=None):
    """Publish created notifications to Redis pub/sub for live WebSocket fan-out."""
    if not notifications:
        return 0
    try:
        client = redis_instance()
        pipe = client.pipeline()
        count = 0
        for notif in notifications:
            if not getattr(notif, "receiver_id", None):
                continue
            payload = build_realtime_payload(notif, workspace_slug=workspace_slug)
            pipe.publish(NOTIFICATIONS_REDIS_CHANNEL, json.dumps(payload))
            count += 1
        if count:
            pipe.execute()
        return count
    except Exception as exc:
        log_exception(exc)
        return 0


def _get_fcm_access_token(service_account):
    """Obtain and cache a short-lived Google OAuth2 bearer token using the Firebase service account."""
    now = time.time()
    with _token_lock:
        if (
            _token_cache["access_token"]
            and _token_cache["client_email"] == service_account["client_email"]
            and now < _token_cache["expires_at"] - 60
        ):
            return _token_cache["access_token"]

        assertion = jwt.encode(
            {
                "iss": service_account["client_email"],
                "scope": FCM_SCOPE,
                "aud": service_account.get("token_uri") or OAUTH_TOKEN_URL,
                "iat": int(now),
                "exp": int(now) + 3600,
            },
            service_account["private_key"],
            algorithm="RS256",
        )
        res = requests.post(
            service_account.get("token_uri") or OAUTH_TOKEN_URL,
            data={
                "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
                "assertion": assertion,
            },
            timeout=5,
        )
        res.raise_for_status()
        body = res.json()
        access_token = body["access_token"]
        expires_in = int(body.get("expires_in", 3600))
        _token_cache["access_token"] = access_token
        _token_cache["expires_at"] = now + expires_in
        _token_cache["client_email"] = service_account["client_email"]
        return access_token


def _is_unregistered_fcm_error(response):
    if response.status_code == 404:
        return True
    if response.status_code != 400:
        return False
    text = response.text or ""
    return "UNREGISTERED" in text or "registration token is not a valid" in text


def _build_fcm_message_body(device_token, event):
    issue = event.get("issue") or {}
    prefix = ""
    if issue.get("identifier") and issue.get("sequence_id") is not None:
        prefix = f"[{issue['identifier']}-{issue['sequence_id']}] "
    title = f"{prefix}{issue.get('name') or 'VJ Startups Update'}"[:120]
    body = (event.get("title") or "You have a new update")[:240]
    url = str(event.get("url") or "/")
    web_base = str(getattr(settings, "WEB_URL", "") or os.environ.get("WEB_URL", "")).strip().rstrip("/")
    webpush = {"headers": {"Urgency": "high"}}
    if url.startswith("https://"):
        webpush["fcm_options"] = {"link": url}
    elif web_base.startswith("https://"):
        rel = url if url.startswith("/") else f"/{url}"
        webpush["fcm_options"] = {"link": f"{web_base}{rel}"}
    return {
        "message": {
            "token": device_token,
            "notification": {"title": title, "body": body},
            "data": {
                "notification_id": event["id"],
                "workspace_slug": str(event.get("workspace_slug") or ""),
                "project_id": str(event.get("project_id") or ""),
                "issue_id": str(event.get("entity_identifier") or ""),
                "url": url,
            },
            "webpush": webpush,
        }
    }


def send_fcm_notifications(notifications, workspace_slug=None):
    """Deliver FCM HTTP v1 push notifications to active registered devices when configured."""
    if not notifications:
        return 0
    service_account = fcm_service_account()
    if not service_account:
        return 0

    try:
        receiver_ids = {n.receiver_id for n in notifications if getattr(n, "receiver_id", None)}
        if not receiver_ids:
            return 0
        tokens = list(
            NotificationDeviceToken.objects.filter(user_id__in=receiver_ids, is_active=True).values(
                "user_id", "token"
            )
        )
        if not tokens:
            return 0

        tokens_by_user = {}
        for row in tokens:
            tokens_by_user.setdefault(str(row["user_id"]), []).append(row["token"])

        bearer = _get_fcm_access_token(service_account)
        endpoint = FCM_ENDPOINT_TEMPLATE.format(project_id=service_account["project_id"])
        headers = {"Authorization": f"Bearer {bearer}", "Content-Type": "application/json"}

        sent = 0
        stale_tokens = []
        for notif in notifications:
            user_tokens = tokens_by_user.get(str(notif.receiver_id), [])
            if not user_tokens:
                continue
            event = build_realtime_payload(notif, workspace_slug=workspace_slug)
            for token in user_tokens:
                try:
                    resp = requests.post(
                        endpoint,
                        headers=headers,
                        json=_build_fcm_message_body(token, event),
                        timeout=4,
                    )
                    if resp.ok:
                        sent += 1
                    elif _is_unregistered_fcm_error(resp):
                        stale_tokens.append(token)
                except Exception as send_err:
                    log_exception(send_err)

        if stale_tokens:
            NotificationDeviceToken.objects.filter(token__in=stale_tokens).update(is_active=False)
        return sent
    except Exception as exc:
        log_exception(exc)
        return 0


def dispatch_live_notifications(notifications, workspace_slug=None):
    """Fan out created notifications over both Redis WebSocket pub/sub and FCM push."""
    if not notifications:
        return
    publish_websocket_notifications(notifications, workspace_slug=workspace_slug)
    send_fcm_notifications(notifications, workspace_slug=workspace_slug)
