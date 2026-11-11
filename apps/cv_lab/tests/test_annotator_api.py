"""Тесты CRUD API аннотатора: создание / чтение / удаление bbox."""
from __future__ import annotations

import pytest
from rest_framework.test import APIClient

from apps.accounts.tests.factories import TenantFactory, UserFactory
from apps.accounts.tests.tokens import bearer_token
from apps.cv_lab.models import (
    LabAnnotation,
    LabDataset,
    LabDatasetItem,
    LabSession,
)

pytestmark = pytest.mark.django_db


def _api(user):
    c = APIClient()
    c.credentials(HTTP_AUTHORIZATION=f"Bearer {bearer_token(user)}")
    return c


@pytest.fixture
def lab_setup():
    t = TenantFactory()
    u = UserFactory(tenant=t, role="admin")
    sess = LabSession.objects.create(tenant=t, name="ann-test", created_by=u)
    ds = LabDataset.objects.create(
        lab_session=sess,
        name="ds",
        kind=LabDataset.Kind.BBOX_DETECTION,
        classes_json=[{"id": 0, "name": "sheep"}],
        num_classes=1,
    )
    item = LabDatasetItem.objects.create(dataset=ds, frame_index=0, width=200, height=100)
    return {"tenant": t, "user": u, "session": sess, "dataset": ds, "item": item}


class TestAnnotationCrud:
    def test_create_bbox(self, lab_setup):
        c = _api(lab_setup["user"])
        payload = {
            "item": str(lab_setup["item"].id),
            "class_id": 0,
            "class_name": "sheep",
            "bbox_json": {"abs": [10, 20, 50, 80], "norm": [0.05, 0.2, 0.25, 0.8]},
        }
        r = c.post("/api/cv/lab/annotations/", payload, format="json")
        assert r.status_code == 201, r.content
        assert r.json()["class_name"] == "sheep"
        assert r.json()["source"] == "manual"
        assert LabAnnotation.objects.filter(item=lab_setup["item"]).count() == 1

    def test_list_filtered_by_item(self, lab_setup):
        LabAnnotation.objects.create(
            item=lab_setup["item"],
            class_id=0,
            class_name="sheep",
            bbox_json={"abs": [0, 0, 10, 10]},
        )
        c = _api(lab_setup["user"])
        r = c.get(f"/api/cv/lab/annotations/?item={lab_setup['item'].id}")
        assert r.status_code == 200
        assert r.json()["count"] == 1

    def test_delete_bbox(self, lab_setup):
        ann = LabAnnotation.objects.create(
            item=lab_setup["item"],
            class_id=0,
            class_name="sheep",
            bbox_json={"abs": [0, 0, 10, 10]},
        )
        c = _api(lab_setup["user"])
        r = c.delete(f"/api/cv/lab/annotations/{ann.id}/")
        assert r.status_code == 204
        assert LabAnnotation.objects.filter(pk=ann.id).count() == 0

    def test_bbox_validation_rejects_invalid(self, lab_setup):
        c = _api(lab_setup["user"])
        bad_payloads = [
            {"item": str(lab_setup["item"].id), "class_id": 0, "class_name": "x",
             "bbox_json": {"abs": [10, 20, 5, 80]}},  # x2 < x1
            {"item": str(lab_setup["item"].id), "class_id": 0, "class_name": "x",
             "bbox_json": {"norm": [0, 0, 1, 1]}},  # нет abs
            {"item": str(lab_setup["item"].id), "class_id": 0, "class_name": "x",
             "bbox_json": "not a dict"},
        ]
        for p in bad_payloads:
            r = c.post("/api/cv/lab/annotations/", p, format="json")
            assert r.status_code == 400, f"payload={p} got {r.status_code}: {r.content}"

    def test_other_tenant_cannot_create(self, lab_setup):
        # пользователь чужого tenant'а пытается создать аннотацию
        t2 = TenantFactory()
        u2 = UserFactory(tenant=t2, role="admin")
        c = _api(u2)
        payload = {
            "item": str(lab_setup["item"].id),
            "class_id": 0,
            "class_name": "sheep",
            "bbox_json": {"abs": [10, 20, 50, 80]},
        }
        r = c.post("/api/cv/lab/annotations/", payload, format="json")
        # item не находится в queryset чужого tenant'а → 400 (invalid FK)
        # или 403 (PermissionDenied), оба корректны
        assert r.status_code in (400, 403, 404), r.content
        assert LabAnnotation.objects.filter(item=lab_setup["item"]).count() == 0


class TestDatasetApi:
    def test_admin_can_create_dataset(self, lab_setup):
        c = _api(lab_setup["user"])
        payload = {
            "lab_session": str(lab_setup["session"].id),
            "name": "fresh",
            "kind": "bbox_detection",
            "source_kind": "manual_annotator",
        }
        r = c.post("/api/cv/lab/datasets/", payload, format="json")
        assert r.status_code == 201, r.content
        assert r.json()["name"] == "fresh"

    def test_dataset_cross_tenant_fails(self, lab_setup):
        t2 = TenantFactory()
        u2 = UserFactory(tenant=t2, role="admin")
        c = _api(u2)
        payload = {
            "lab_session": str(lab_setup["session"].id),  # чужой tenant
            "name": "stolen",
            "kind": "bbox_detection",
            "source_kind": "manual_annotator",
        }
        r = c.post("/api/cv/lab/datasets/", payload, format="json")
        assert r.status_code in (400, 403)
