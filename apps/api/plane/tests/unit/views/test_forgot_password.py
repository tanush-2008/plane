# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

from unittest.mock import patch

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from plane.db.models import User
from plane.license.models import Instance, InstanceConfiguration


@pytest.mark.unit
@pytest.mark.django_db
class TestForgotPasswordEmailNormalization:
    def setup_method(self):
        self.client = APIClient()
        Instance.objects.get_or_create(
            defaults={
                "instance_name": "Plane Test",
                "instance_id": "test-instance-id",
                "current_version": "1.0.0",
                "latest_version": "1.0.0",
                "last_checked_at": timezone.now(),
                "is_setup_done": True,
            }
        )
        InstanceConfiguration.objects.update_or_create(
            key="EMAIL_HOST",
            defaults={"value": "localhost", "is_encrypted": False},
        )
        self.user = User.objects.create_user(
            email="25071a3908@vnrvjiet.in",
            username="chandradeep",
            password="StrongTestPassword123!",
        )

    def test_forgot_password_normalizes_mixed_case_and_whitespace(self):
        with patch("plane.authentication.views.app.password_management.forgot_password.delay") as mock_delay:
            res = self.client.post(
                "/auth/forgot-password/",
                {"email": "  25071A3908@vnrvjiet.in  "},
                format="json",
            )
        assert res.status_code == 200
        mock_delay.assert_called_once()
        assert mock_delay.call_args[0][1] == "25071a3908@vnrvjiet.in"

    def test_space_forgot_password_normalizes_mixed_case_and_whitespace(self):
        with patch("plane.authentication.views.space.password_management.forgot_password.delay") as mock_delay:
            res = self.client.post(
                "/auth/spaces/forgot-password/",
                {"email": " 25071A3908@vnrvjiet.in "},
                format="json",
            )
        assert res.status_code == 200
        mock_delay.assert_called_once()
        assert mock_delay.call_args[0][1] == "25071a3908@vnrvjiet.in"

    def test_forgot_password_missing_email_returns_invalid_email(self):
        res = self.client.post("/auth/forgot-password/", {}, format="json")
        assert res.status_code == 400
        assert res.json()["error_message"] == "INVALID_EMAIL"
