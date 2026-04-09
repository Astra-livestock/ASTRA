import pytest
from rest_framework.test import APIClient

from apps.accounts.tests.factories import TenantFactory, UserFactory
from apps.notifications.models import Notification, NotificationRule
from apps.notifications.services import create_notification, notify_by_event


@pytest.mark.django_db
class TestNotificationService:
    def setup_method(self):
        self.tenant = TenantFactory()
        self.admin = UserFactory(role="admin", tenant=self.tenant)

    def test_create_notification(self):
        n = create_notification(
            user=self.admin,
            title="Тестовое уведомление",
            message="Текст уведомления",
            notification_type="system",
        )
        assert n.is_read is False
        assert n.email_sent is False
        assert n.tenant == self.tenant

    def test_notify_by_event_with_rule(self):
        NotificationRule.objects.create(
            event_type="vet_overdue",
            channel="in_app",
            target_roles=["admin", "vet"],
            tenant=self.tenant,
        )
        count = notify_by_event(
            tenant=self.tenant,
            event_type="vet_overdue",
            title="Просрочена вакцинация",
            message="Животное INV-001",
        )
        assert count == 1  # admin matched
        assert Notification.objects.filter(user=self.admin).count() == 1

    def test_notify_by_event_no_rule(self):
        count = notify_by_event(
            tenant=self.tenant,
            event_type="nonexistent",
            title="Test",
            message="Test",
        )
        assert count == 0


@pytest.mark.django_db
class TestNotificationAPI:
    def setup_method(self):
        self.client = APIClient()
        self.tenant = TenantFactory()
        self.user = UserFactory(role="admin", tenant=self.tenant)
        self.client.force_authenticate(user=self.user)

    def test_list_notifications(self):
        Notification.objects.create(
            user=self.user, title="Test", message="Msg",
            tenant=self.tenant,
        )
        resp = self.client.get("/api/notifications/")
        assert resp.status_code == 200
        assert resp.json()["count"] == 1

    def test_mark_all_read(self):
        Notification.objects.create(
            user=self.user, title="N1", message="M1", tenant=self.tenant,
        )
        Notification.objects.create(
            user=self.user, title="N2", message="M2", tenant=self.tenant,
        )
        resp = self.client.post("/api/notifications/mark_all_read/")
        assert resp.status_code == 200
        assert resp.json()["marked"] == 2
        assert Notification.objects.filter(user=self.user, is_read=False).count() == 0

    def test_unread_count(self):
        Notification.objects.create(
            user=self.user, title="N1", message="M1", tenant=self.tenant,
        )
        Notification.objects.create(
            user=self.user, title="N2", message="M2",
            tenant=self.tenant, is_read=True,
        )
        resp = self.client.get("/api/notifications/unread_count/")
        assert resp.json()["count"] == 1

    def test_notification_rules_admin_only(self):
        viewer = UserFactory(role="viewer", tenant=self.tenant)
        self.client.force_authenticate(user=viewer)
        resp = self.client.get("/api/notification-rules/")
        assert resp.status_code == 403
