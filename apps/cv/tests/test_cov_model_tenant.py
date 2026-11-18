"""Дообученные модели принадлежат хозяйству (T-12, F-009 аудита).

Базовые модели (tenant пуст) общие для всех хозяйств. Модель, дообученная на
кадрах хозяйства A, не видна хозяйству B: ни в реестре, ни в выборе модели для
подсчёта, ни в задачах лаборатории.
"""
from types import SimpleNamespace

import pytest
from django.apps import apps as django_apps
from rest_framework import serializers
from rest_framework.test import APIClient

from apps.accounts.tests.factories import TenantFactory, UserFactory
from apps.cameras.tests.factories import CameraDeviceFactory
from apps.core.mixins import TenantFilteredSerializerMixin
from apps.core.tests.factories import SpeciesFactory
from apps.cv.models import InferenceRun, ModelVersion
from apps.cv.tests.factories import ModelVersionFactory
from apps.cv_lab.models import LabDataset, LabSession, LabTrainingJob

pytestmark = pytest.mark.django_db


@pytest.fixture
def farms():
    a, b = TenantFactory(), TenantFactory()
    return SimpleNamespace(
        a=a, b=b,
        admin_a=UserFactory(tenant=a, role="admin"),
        admin_b=UserFactory(tenant=b, role="admin"),
        shared=ModelVersionFactory(name="base"),
        own_a=ModelVersionFactory(name="ft-a", tenant=a, is_baseline=False),
    )


def _api(user):
    c = APIClient()
    c.force_authenticate(user)
    return c


def test_visible_to():
    t = TenantFactory()
    shared = ModelVersionFactory()
    own = ModelVersionFactory(tenant=t)
    other = ModelVersionFactory(tenant=TenantFactory())
    assert set(ModelVersion.objects.visible_to(t)) == {shared, own}
    assert set(ModelVersion.objects.visible_to(None)) == {shared}
    assert other not in ModelVersion.objects.visible_to(t)


def test_registry_api_hides_other_farm_models(farms):
    ids_b = {m["id"] for m in _api(farms.admin_b).get("/api/models/").json()["results"]}
    assert str(farms.shared.id) in ids_b
    assert str(farms.own_a.id) not in ids_b
    assert _api(farms.admin_b).get(f"/api/models/{farms.own_a.id}/").status_code == 404
    assert _api(farms.admin_a).get(f"/api/models/{farms.own_a.id}/").json()["tenant"] == str(farms.a.id)


def test_registry_api_create_belongs_to_author_farm(farms):
    r = _api(farms.admin_a).post("/api/models/", {
        "name": "custom", "task": "detection", "version": "1", "tenant": str(farms.b.id),
    }, format="json")
    assert r.status_code == 201, r.content
    assert ModelVersion.objects.get(pk=r.json()["id"]).tenant == farms.a  # поле tenant только для чтения


def test_shared_model_changes_only_by_superuser(farms):
    """Общую модель не может изменить или удалить администратор хозяйства (F-014)."""
    c = _api(farms.admin_b)
    r = c.patch(f"/api/models/{farms.shared.id}/", {"status": "deprecated"}, format="json")
    assert r.status_code == 403
    farms.shared.refresh_from_db()
    assert farms.shared.status != "deprecated"
    assert c.put(f"/api/models/{farms.shared.id}/", {"name": "x", "task": "detection"}, format="json").status_code == 403
    assert c.delete(f"/api/models/{farms.shared.id}/").status_code == 403
    assert ModelVersion.objects.filter(pk=farms.shared.pk).exists()
    # свою модель хозяйство меняет как раньше
    own = _api(farms.admin_a)
    assert own.patch(f"/api/models/{farms.own_a.id}/", {"status": "deprecated"}, format="json").status_code == 200
    root = UserFactory(tenant=None, role="admin", is_superuser=True)
    assert _api(root).patch(f"/api/models/{farms.shared.id}/", {"status": "deprecated"}, format="json").status_code == 200


def test_counting_run_rejects_other_farm_model(farms):
    cam = CameraDeviceFactory(tenant=farms.b)
    c = _api(farms.admin_b)
    sid = c.post("/api/counting-sessions/", {
        "camera": str(cam.id), "species": str(SpeciesFactory().id), "direction": "into_pen",
        "zone_config": {"line": [[100, 0], [100, 480]]},
    }, format="json").json()["id"]
    r = c.post(f"/api/counting-sessions/{sid}/run/", {"model_version_id": str(farms.own_a.id)}, format="json")
    assert r.status_code == 404


def test_lab_training_job_accepts_only_visible_models(farms):
    sess = LabSession.objects.create(tenant=farms.b, name="s", created_by=farms.admin_b)
    ds = LabDataset.objects.create(lab_session=sess, name="d")
    c = _api(farms.admin_b)
    payload = {"lab_session": str(sess.id), "dataset": str(ds.id)}
    r = c.post("/api/cv/lab/training-jobs/", {**payload, "base_model_version": str(farms.own_a.id)}, format="json")
    assert r.status_code == 400
    assert "base_model_version" in r.json()
    r = c.post("/api/cv/lab/training-jobs/", {**payload, "base_model_version": str(farms.shared.id)}, format="json")
    assert r.status_code == 201, r.content


class _RunSerializer(TenantFilteredSerializerMixin, serializers.ModelSerializer):
    class Meta:
        model = InferenceRun
        fields = ["model_version"]


def test_tenant_filtered_mixin_keeps_shared_models(farms):
    def choices(user):
        req = SimpleNamespace(user=user)
        return set(_RunSerializer(context={"request": req}).fields["model_version"].queryset)

    assert choices(farms.admin_a) == {farms.shared, farms.own_a}
    assert choices(farms.admin_b) == {farms.shared}
    assert choices(UserFactory(tenant=None, role="admin")) == {farms.shared}


@pytest.mark.parametrize("url", ["/cameras/models/", "/video-upload/"])
def test_web_pages_hide_other_farm_models(client, farms, url):
    client.force_login(farms.admin_b)
    resp = client.get(url)
    assert resp.status_code == 200
    assert "ft-a" not in resp.content.decode()
    client.force_login(farms.admin_a)
    assert "ft-a" in client.get(url).content.decode()


def test_migration_assigns_fine_tuned_models(farms):
    from importlib import import_module

    migration = import_module("apps.cv.migrations.0004_model_version_tenant")
    ft = ModelVersionFactory(name="ft-old", is_baseline=False)
    sess = LabSession.objects.create(tenant=farms.b, name="s", created_by=farms.admin_b)
    LabTrainingJob.objects.create(lab_session=sess, base_model_version=farms.shared,
                                  dataset=LabDataset.objects.create(lab_session=sess, name="d"),
                                  output_model_version=ft)
    migration.assign_fine_tuned(django_apps, None)
    ft.refresh_from_db()
    farms.shared.refresh_from_db()
    assert ft.tenant == farms.b
    assert farms.shared.tenant is None
