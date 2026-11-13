"""
Уведомления, оставшиеся ветки: письмо по правилу (после коммита),
задача отправки (нет записи, уже отправлено, нет адреса, временный и
постоянный сбой SMTP), страницы списка и API без хозяйства.
"""
import smtplib
import uuid
from unittest import mock

import pytest
from django.test import Client
from rest_framework.test import APIClient

from apps.accounts.tests.factories import UserFactory
from apps.notifications.models import Notification, NotificationRule
from apps.notifications.services import create_notification
from apps.notifications.tasks import send_email_task

pytestmark = pytest.mark.django_db


def notification(user=None, **kw):
    user = user or UserFactory(role="admin")
    return Notification.objects.create(user=user, tenant=user.tenant, title="Т", message="М", **kw)


def test_rule_queues_email(django_capture_on_commit_callbacks):
    user = UserFactory(role="vet")
    rule = NotificationRule.objects.create(tenant=user.tenant, event_type="system", channel="email",
                                           target_roles=["vet"])
    with mock.patch.object(send_email_task, "delay") as delay, \
            django_capture_on_commit_callbacks(execute=True):
        note = create_notification(user=user, title="Т", message="М")
    delay.assert_called_once_with(str(note.pk))
    assert "→" in str(rule) and "[unread]" in str(note)


class TestSendTask:
    def test_skips(self):
        send_email_task.run(str(uuid.uuid4()))
        sent = notification(email_sent=True)
        no_address = notification(UserFactory(email=""))
        with mock.patch("apps.notifications.tasks.send_mail") as send:
            send_email_task.run(str(sent.pk))
            send_email_task.run(str(no_address.pk))
        send.assert_not_called()

    def test_smtp_failures(self):
        note = notification()
        with mock.patch("apps.notifications.tasks.send_mail", side_effect=smtplib.SMTPConnectError(421, "busy")), \
                mock.patch.object(send_email_task, "retry", side_effect=RuntimeError("retry")), \
                pytest.raises(RuntimeError, match="retry"):
            send_email_task.run(str(note.pk))
        with mock.patch("apps.notifications.tasks.send_mail", side_effect=smtplib.SMTPRecipientsRefused({})):
            send_email_task.run(str(note.pk))
        note.refresh_from_db()
        assert not note.email_sent


def test_web_pages():
    user = UserFactory(role="viewer")
    note = notification(user)
    other = notification(user)
    client = Client()
    client.force_login(user)
    assert client.get("/notifications/").context["unread_count"] == 2
    assert client.post(f"/notifications/{note.pk}/read/").url == "/notifications/"
    client.post("/notifications/read-all/")
    other.refresh_from_db()
    assert other.is_read


def test_api_without_tenant():
    api = APIClient()
    api.force_authenticate(UserFactory(role="admin", tenant=None))
    assert api.get("/api/notifications/").json()["count"] == 0
    assert api.get("/api/notification-rules/").json()["count"] == 0
