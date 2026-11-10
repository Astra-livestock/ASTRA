"""
API: граничные случаи (.full-review T-M6) — мусор в фильтрах не даёт 500,
карточка/изменение/история/вложения животного, чужое хозяйство — 404.
"""
import pytest
from rest_framework.test import APIClient

from apps.accounts.tests.factories import UserFactory
from apps.core.tests.factories import AnimalFactory, HousingGroupFactory, LocationFactory


@pytest.fixture
def admin():
    return UserFactory(role="admin")


@pytest.fixture
def api(admin):
    client = APIClient()
    client.force_authenticate(admin)
    return client


@pytest.mark.django_db
@pytest.mark.parametrize("url", [
    "/api/animals/?species=abc",
    "/api/animals/?group=abc",
    "/api/breeds/?species=abc",
    "/api/identifiers/?animal=abc",
    "/api/weighings/?animal=abc",
    "/api/transfers/?animal=abc",
    "/api/cullings/?animal=abc",
    "/api/vet-actions/?animal=abc",
])
def test_garbage_uuid_filter_is_400_not_500(api, url):
    resp = api.get(url)
    assert resp.status_code == 400, (url, resp.status_code)
    assert "UUID" in str(resp.json())


@pytest.mark.django_db
def test_valid_uuid_filter_still_filters(api, admin):
    mine = AnimalFactory(tenant=admin.tenant)
    AnimalFactory(tenant=admin.tenant)
    resp = api.get(f"/api/animals/?species={mine.species_id}")
    assert resp.status_code == 200
    assert str(mine.pk) in {a["id"] for a in resp.json()["results"]}


@pytest.mark.django_db
class TestAnimalDetail:
    def test_retrieve_and_patch(self, api, admin):
        animal = AnimalFactory(tenant=admin.tenant, name="Звёздочка")
        resp = api.get(f"/api/animals/{animal.pk}/")
        assert resp.status_code == 200
        assert (resp.json()["id"], resp.json()["name"]) == (str(animal.pk), "Звёздочка")

        resp = api.patch(f"/api/animals/{animal.pk}/", {"name": "Ромашка"}, format="json")
        assert resp.status_code == 200
        animal.refresh_from_db()
        assert animal.name == "Ромашка"

    def test_foreign_animal_is_404(self, api):
        foreign = AnimalFactory()
        assert api.get(f"/api/animals/{foreign.pk}/").status_code == 404
        assert api.patch(f"/api/animals/{foreign.pk}/", {"name": "x"}, format="json").status_code == 404
        assert api.get(f"/api/animals/{foreign.pk}/history/").status_code == 404
        assert api.get(f"/api/animals/{foreign.pk}/attachments/").status_code == 404

    def test_history_lists_group_moves(self, api, admin):
        location = LocationFactory(tenant=admin.tenant)
        animal = AnimalFactory(tenant=admin.tenant)
        g1 = HousingGroupFactory(tenant=admin.tenant, location=location, species=animal.species)
        g2 = HousingGroupFactory(tenant=admin.tenant, location=location, species=animal.species)
        for group in (g1, g2):
            resp = api.post("/api/transfers/", {"animal": str(animal.pk), "to_group": str(group.pk),
                                                "event_date": "2026-01-10"}, format="json")
            assert resp.status_code == 201, resp.content
        resp = api.get(f"/api/animals/{animal.pk}/history/")
        assert resp.status_code == 200
        rows = resp.json()["results"]
        assert {r["to_group_name"] for r in rows} == {g1.name, g2.name}

    def test_attachments_empty_page(self, api, admin):
        animal = AnimalFactory(tenant=admin.tenant)
        resp = api.get(f"/api/animals/{animal.pk}/attachments/")
        assert resp.status_code == 200
        assert resp.json()["count"] == 0 and resp.json()["results"] == []
