# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

from django.utils import timezone
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from plane.authentication.session import BaseSessionAuthentication
from plane.vj_startups.config import fcm_web_config
from plane.vj_startups.models.fcm import NotificationDeviceToken


class PushNotificationConfigEndpoint(APIView):
    """
    GET /api/vj-startups/notifications/push-config/
    Returns WebSocket capability and browser-safe Firebase config for the signed-in user.
    """

    authentication_classes = [BaseSessionAuthentication]
    permission_classes = [IsAuthenticated]

    def get(self, request, *args, **kwargs):
        cfg = fcm_web_config()
        active_devices = NotificationDeviceToken.objects.filter(user=request.user, is_active=True).count()
        return Response(
            {
                "websocket_enabled": True,
                "websocket_path": "/live/notifications/",
                "active_devices": active_devices,
                **cfg,
            },
            status=status.HTTP_200_OK,
        )


class NotificationDeviceTokenEndpoint(APIView):
    """
    POST /api/vj-startups/notifications/push-tokens/ - register or refresh an FCM device token
    DELETE /api/vj-startups/notifications/push-tokens/ - disable an FCM device token for this user
    """

    # Same as other Plane web endpoints: uses session cookie without CSRF header requirement.
    authentication_classes = [BaseSessionAuthentication]
    permission_classes = [IsAuthenticated]

    def post(self, request, *args, **kwargs):
        token = str(request.data.get("token") or "").strip()
        if not token or len(token) > 512:
            return Response({"error": "A valid device token is required."}, status=status.HTTP_400_BAD_REQUEST)

        device_type = str(request.data.get("device_type") or "web").strip()[:32] or "web"
        user_agent = str(request.META.get("HTTP_USER_AGENT") or "")[:255]

        obj, _ = NotificationDeviceToken.all_objects.update_or_create(
            token=token,
            defaults={
                "user": request.user,
                "device_type": device_type,
                "user_agent": user_agent,
                "is_active": True,
                "deleted_at": None,
                "last_seen_at": timezone.now(),
            },
        )
        return Response(
            {"id": str(obj.id), "is_active": obj.is_active, "device_type": obj.device_type},
            status=status.HTTP_200_OK,
        )

    def delete(self, request, *args, **kwargs):
        token = str((request.data or {}).get("token") or request.query_params.get("token") or "").strip()
        qs = NotificationDeviceToken.objects.filter(user=request.user, is_active=True)
        if token:
            qs = qs.filter(token=token)
        deactivated = qs.update(is_active=False)
        return Response({"deactivated": deactivated}, status=status.HTTP_200_OK)
