"""
Единая модель прав (.full-review A-H5): web и API проверяют одну RBAC-матрицу.
"""
import pytest
from django.test import Client
from django.urls import get_resolver
from rest_framework.test import APIClient

from apps.accounts.permissions import RBAC_MATRIX, RBACPermission
from apps.accounts.tests.factories import UserFactory
from apps.core.tests.factories import AnimalFactory

ALL_PERMISSIONS = set().union(*(p for p in RBAC_MATRIX.values() if p))


def _web_views():
    for pattern in get_resolver().url_patterns:
        yield from _walk(pattern)


def _walk(pattern):
    if hasattr(pattern, "url_patterns"):
        for sub in pattern.url_patterns:
            yield from _walk(sub)
    else:
        yield pattern


def test_every_web_permission_exists_in_matrix():
    used = {
        getattr(p.callback, "required_permission", None)
        for p in _web_views()
    } - {None}
    assert used, "permission_required не используется"
    assert used <= ALL_PERMISSIONS, used - ALL_PERMISSIONS


def test_every_api_view_declares_matrix_permissions():
    for p in _web_views():
        view = getattr(p.callback, "cls", None)
        if view is None or RBACPermission not in getattr(view, "permission_classes", []):
            continue
        for attr in ("read_permission", "write_permission", "delete_permission", "correct_permission"):
            perm = getattr(view, attr, None)
            assert perm is None or perm in ALL_PERMISSIONS, (view.__name__, attr, perm)


@pytest.mark.django_db
class TestSameRulesInWebAndApi:
    def _clients(self, role):
        user = UserFactory(role=role)
        web, api = Client(), APIClient()
        web.force_login(user)
        api.force_authenticate(user=user)
        return user, web, api

    def test_vet_can_add_identifier_in_both(self):
        user, web, api = self._clients("vet")
        animal = AnimalFactory(tenant=user.tenant)
        resp = api.post("/api/identifiers/", {
            "animal": str(animal.id), "identifier_type": "ear_tag", "value": "VET-1",
            "applied_at": "2026-01-01",
        }, format="json")
        assert resp.status_code == 201
        resp = web.post(f"/animals/{animal.id}/identifiers/create/", {
            "identifier_type": "ear_tag", "value": "VET-2",
        })
        assert resp.status_code == 302

    def test_zootech_cannot_delete_animals(self):
        user, _, api = self._clients("zootech")
        animal = AnimalFactory(tenant=user.tenant)
        assert api.delete(f"/api/animals/{animal.id}/").status_code == 403

    def test_admin_can_delete_animals(self):
        user, _, api = self._clients("admin")
        animal = AnimalFactory(tenant=user.tenant)
        assert api.delete(f"/api/animals/{animal.id}/").status_code == 204

    def test_viewer_reads_vet_journal_in_both(self):
        _, web, api = self._clients("viewer")
        assert web.get("/vet/").status_code == 200
        assert api.get("/api/vet-actions/").status_code == 200
        assert web.get("/vet/create/").status_code == 403

    def test_viewer_cannot_correct_events(self):
        from datetime import date

        from apps.events.models import WeighingRecord

        user, _, api = self._clients("viewer")
        event = WeighingRecord.objects.create(
            animal=AnimalFactory(tenant=user.tenant), event_date=date.today(), weight=10,
            tenant=user.tenant, recorded_by=user,
        )
        assert api.post(f"/api/weighings/{event.id}/cancel/", {}, format="json").status_code == 403

    def test_support_is_sent_to_sync_page_and_sees_no_animals(self):
        _, web, api = self._clients("support")
        resp = web.get("/")
        assert resp.status_code == 302 and resp["Location"].endswith("/sync/outbox/")
        assert web.get("/animals/").status_code == 403
        assert api.get("/api/animals/").status_code == 403

    def test_menu_follows_permissions(self):
        _, web, _ = self._clients("viewer")
        html = web.get("/animals/").content.decode()
        assert "/vet/" in html          # vet:read
        assert "/import/" not in html   # нет import:excel
        assert "/admin-panel/users/" not in html
