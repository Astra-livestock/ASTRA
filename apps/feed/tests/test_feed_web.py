"""
Web-CRUD тесты apps.feed: поставщики, списки, cross-tenant.

Регрессия (баг этой сессии): feed_supplier_create парсил rating=int(POST) без
try/except → 'abc' давал HTTP 500. Чинено (симметрично feed_supplier_update).
"""
from __future__ import annotations

import pytest
from django.test import Client
from django.urls import reverse

from apps.accounts.tests.factories import TenantFactory, UserFactory
from apps.feed.models import FeedSupplier


def _web(user):
    c = Client()
    c.force_login(user)
    return c


@pytest.mark.django_db
class TestFeedSupplierCreateWeb:
    def test_create_get_renders(self):
        u = UserFactory(role="admin")
        r = _web(u).get(reverse("feed_supplier_create"), secure=True)
        assert r.status_code == 200

    # Все эти значения должны санитизироваться в 0: 'abc'/'9e9'/'3.5' → ValueError→0;
    # '-1' — валидный int, но <0 нарушает CHECK 0–5 → клампится в 0 (раньше был 500).
    # (٤ намеренно НЕ включаем: int('٤')==4 в Python — это валидная цифра, не мусор.)
    @pytest.mark.parametrize("bad_rating", ["abc", "5; DROP TABLE", "9e9", "-1", "3.5"])
    def test_create_bad_rating_no_500(self, bad_rating):
        # РЕГРЕССИЯ: rating-мусор раньше падал 500 (ValueError из int()).
        tenant = TenantFactory()
        u = UserFactory(role="admin", tenant=tenant)
        name = f"Sup-{abs(hash(bad_rating)) % 10000}"
        r = _web(u).post(
            reverse("feed_supplier_create"),
            {"name": name, "rating": bad_rating},
            secure=True,
        )
        assert r.status_code in (302, 200), f"rating={bad_rating!r} → {r.status_code}"
        # поставщик всё равно создаётся, rating санитизируется в 0
        s = FeedSupplier.objects.filter(tenant=tenant, name=name).first()
        assert s is not None, f"поставщик не создан при rating={bad_rating!r}"
        assert s.rating == 0

    def test_create_valid_rating(self):
        tenant = TenantFactory()
        u = UserFactory(role="admin", tenant=tenant)
        r = _web(u).post(
            reverse("feed_supplier_create"),
            {"name": "ООО Добрые Корма", "rating": "4"},
            secure=True,
        )
        assert r.status_code == 302
        s = FeedSupplier.objects.get(tenant=tenant, name="ООО Добрые Корма")
        assert s.rating == 4

    def test_create_huge_rating_clamped_not_500(self):
        # rating=100 — валидный int, но > 5: должен клампиться, а не падать 500.
        tenant = TenantFactory()
        u = UserFactory(role="admin", tenant=tenant)
        r = _web(u).post(
            reverse("feed_supplier_create"),
            {"name": "Большой Рейтинг", "rating": "100"},
            secure=True,
        )
        assert r.status_code in (302, 200), f"rating=100 → {r.status_code}"
        s = FeedSupplier.objects.get(tenant=tenant, name="Большой Рейтинг")
        assert s.rating == 5

    def test_create_empty_name_rejected(self):
        tenant = TenantFactory()
        u = UserFactory(role="admin", tenant=tenant)
        r = _web(u).post(reverse("feed_supplier_create"), {"name": "   "}, secure=True)
        assert r.status_code in (302, 200)
        assert not FeedSupplier.objects.filter(tenant=tenant).exists()

    def test_vet_role_forbidden(self):
        # decorator: admin/zootech/owner/accountant — vet НЕ входит
        u = UserFactory(role="vet")
        r = _web(u).get(reverse("feed_supplier_create"), secure=True)
        assert r.status_code == 403, f"vet got {r.status_code}"

    def test_anonymous_redirected_to_login(self):
        r = Client().get(reverse("feed_supplier_create"), secure=True)
        assert r.status_code in (301, 302)


@pytest.mark.django_db
class TestFeedListPagesRender:
    @pytest.mark.parametrize("name", [
        "feed_dashboard", "feed_item_list", "feed_supplier_list",
        "feed_warehouse_list", "feed_batch_list", "feed_movement_list", "feed_horizon",
    ])
    def test_list_renders_for_admin(self, name):
        u = UserFactory(role="admin")
        r = _web(u).get(reverse(name), secure=True)
        assert r.status_code == 200, f"{name} → {r.status_code}"


@pytest.mark.django_db
class TestFeedSupplierCrossTenant:
    def test_foreign_supplier_detail_not_visible(self):
        tenant_b = TenantFactory()
        sup_b = FeedSupplier.objects.create(tenant=tenant_b, name="ПоставщикB")
        admin_a = UserFactory(role="admin", tenant=TenantFactory())
        r = _web(admin_a).get(reverse("feed_supplier_detail", args=[sup_b.id]), secure=True)
        assert r.status_code == 404, f"cross-tenant supplier detail → {r.status_code} (утечка?)"
