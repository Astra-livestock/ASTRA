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


@pytest.mark.django_db
class TestNotificationRBACFixes:
    """C-2: NotificationViewSet под RBACPermission, PUT запрещён, PATCH whitelist."""

    def setup_method(self):
        self.client = APIClient()
        self.tenant = TenantFactory()
        self.other_tenant = TenantFactory()
        self.user = UserFactory(role="vet", tenant=self.tenant)
        self.notification = Notification.objects.create(
            user=self.user, title="N", message="M", tenant=self.tenant,
        )

    def test_put_method_forbidden(self):
        """PUT возвращает 405 — менять можно только через PATCH."""
        self.client.force_authenticate(user=self.user)
        resp = self.client.put(
            f"/api/notifications/{self.notification.id}/",
            {"title": "Hacked", "message": "Hacked"}, format="json",
        )
        assert resp.status_code == 405

    def test_patch_only_is_read_whitelisted(self):
        """PATCH с попыткой изменить title/message — игнорируется."""
        self.client.force_authenticate(user=self.user)
        resp = self.client.patch(
            f"/api/notifications/{self.notification.id}/",
            {"is_read": True, "title": "Hacked", "message": "Hacked"},
            format="json",
        )
        assert resp.status_code == 200
        self.notification.refresh_from_db()
        assert self.notification.is_read is True
        assert self.notification.title == "N"
        assert self.notification.message == "M"

    def test_cross_tenant_notification_invisible(self):
        """Уведомление другого tenant не видно даже своему пользователю."""
        other_user = UserFactory(role="vet", tenant=self.other_tenant)
        Notification.objects.create(
            user=other_user, title="ALIEN", message="ALIEN",
            tenant=self.other_tenant,
        )
        self.client.force_authenticate(user=self.user)
        resp = self.client.get("/api/notifications/")
        titles = [r["title"] for r in resp.json()["results"]]
        assert "ALIEN" not in titles
        assert "N" in titles

    def test_unauthenticated_403(self):
        """Без auth — 401/403."""
        resp = self.client.get("/api/notifications/")
        assert resp.status_code in (401, 403)

    def test_other_user_notification_invisible(self):
        """Уведомление коллеги в том же tenant — не видно."""
        coworker = UserFactory(role="vet", tenant=self.tenant)
        Notification.objects.create(
            user=coworker, title="OTHER", message="OTHER", tenant=self.tenant,
        )
        self.client.force_authenticate(user=self.user)
        resp = self.client.get("/api/notifications/")
        titles = [r["title"] for r in resp.json()["results"]]
        assert "OTHER" not in titles


@pytest.mark.django_db
class TestNotificationRulesRBAC:
    """C-2: NotificationRuleViewSet под RBACPermission (notification_rule:write)."""

    def setup_method(self):
        self.client = APIClient()
        self.tenant = TenantFactory()

    def test_admin_can_create_rule(self):
        admin = UserFactory(role="admin", tenant=self.tenant)
        self.client.force_authenticate(user=admin)
        resp = self.client.post("/api/notification-rules/", {
            "event_type": "vet_overdue",
            "channel": "in_app",
            "target_roles": ["admin"],
        }, format="json")
        assert resp.status_code == 201

    def test_vet_cannot_create_rule(self):
        vet = UserFactory(role="vet", tenant=self.tenant)
        self.client.force_authenticate(user=vet)
        resp = self.client.post("/api/notification-rules/", {
            "event_type": "vet_overdue",
            "channel": "in_app",
            "target_roles": ["admin"],
        }, format="json")
        assert resp.status_code == 403

    def test_zootech_cannot_view_rules(self):
        zoo = UserFactory(role="zootech", tenant=self.tenant)
        self.client.force_authenticate(user=zoo)
        resp = self.client.get("/api/notification-rules/")
        assert resp.status_code == 403
