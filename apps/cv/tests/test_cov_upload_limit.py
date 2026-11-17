"""Один предел загрузки видео и архивов датасетов — в nginx, приложении и на страницах.

Раньше nginx пропускал не больше 50 МБ, а приложение и документация обещали
2 ГБ: ролик с камеры получал 413 от nginx, страница показывала «Сетевая ошибка».
"""
import re
from pathlib import Path
from unittest import mock

import pytest
from django.conf import settings
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from django.urls import reverse
from rest_framework.test import APIClient

from apps.accounts.tests.factories import TenantFactory, UserFactory
from apps.cv_lab.models import LabDataset, LabSession

ROOT = Path(settings.BASE_DIR)
NGINX = (ROOT / "nginx" / "nginx.conf").read_text(encoding="utf-8")
COMPOSE = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")


def _upload_location():
    m = re.search(r"location ~ (\S+) \{(.*?)\n    \}", NGINX, re.S)
    assert m, "нет location для больших загрузок"
    return re.compile(m.group(1)), m.group(2)


def test_nginx_upload_location_covers_upload_endpoints():
    pattern, body = _upload_location()
    dataset_id = "0b7c6a5e-1f2d-4c3b-9a8e-7d6c5b4a3f21"
    assert pattern.match(reverse("uploaded-video-list"))
    assert pattern.match(f"/api/cv/lab/datasets/{dataset_id}/import/")
    assert not pattern.match("/api/uploaded-videos/x/start/")
    assert not pattern.match("/api/animals/")
    assert "client_max_body_size ${CV_VIDEO_MAX_SIZE_MB}m;" in body
    assert "proxy_request_buffering off;" in body  # не буферизовать гигабайты в tmpfs nginx


def test_compose_passes_the_same_limit_to_nginx():
    default = re.search(r"CV_VIDEO_MAX_SIZE_MB: \$\{CV_VIDEO_MAX_SIZE_MB:-(\d+)\}", COMPOSE)
    assert default and int(default.group(1)) == settings.CV_VIDEO_MAX_SIZE_MB
    assert 'NGINX_ENVSUBST_FILTER: "^CV_VIDEO_MAX_SIZE_MB$$"' in COMPOSE
    assert "./nginx/nginx.conf:/etc/nginx/templates/default.conf.template:ro" in COMPOSE
    assert "      - /etc/nginx/conf.d\n" in COMPOSE  # read_only: результат шаблона пишется в tmpfs
    # других ${...} в шаблоне нет: envsubst не должен трогать переменные nginx
    assert set(re.findall(r"\$\{(\w+)\}", NGINX)) == {"CV_VIDEO_MAX_SIZE_MB"}


@pytest.mark.django_db
class TestPagesShowLimit:
    @override_settings(CV_VIDEO_MAX_SIZE_MB=300)
    def test_video_upload_page(self, client):
        client.force_login(UserFactory(role="admin"))
        body = client.get(reverse("cv:video_upload")).content.decode()
        assert "Размер — до 300 МБ." in body
        assert "const MAX_UPLOAD_MB = 300;" in body
        assert "r.status === 413" in body

    @override_settings(CV_VIDEO_MAX_SIZE_MB=300)
    def test_dataset_page(self, client):
        tenant = TenantFactory()
        user = UserFactory(role="admin", tenant=tenant)
        client.force_login(user)
        ds = LabDataset.objects.create(lab_session=LabSession.objects.create(tenant=tenant, name="s", created_by=user),
                                       name="d")
        body = client.get(f"/cv/lab/datasets/{ds.id}/").content.decode()
        assert "Размер — до 300 МБ." in body
        assert "const MAX_UPLOAD_MB = 300;" in body


@pytest.mark.django_db
@override_settings(CV_VIDEO_MAX_SIZE_MB=0)
def test_dataset_import_rejects_oversized_archive():
    tenant = TenantFactory()
    user = UserFactory(role="admin", tenant=tenant)
    ds = LabDataset.objects.create(lab_session=LabSession.objects.create(tenant=tenant, name="s", created_by=user),
                                   name="d")
    api = APIClient()
    api.force_authenticate(user)
    with mock.patch("apps.cv_lab.views.lab_import_dataset_task") as task:
        resp = api.post(f"/api/cv/lab/datasets/{ds.id}/import/",
                        {"kind": "csv", "file": SimpleUploadedFile("gt.csv", b"video,in,out\n")}, format="multipart")
    assert resp.status_code == 413
    assert resp.json() == {"file": ["Файл больше 0 МБ — отклонено."]}
    task.delay.assert_not_called()
    ds.refresh_from_db()
    assert not ds.source_file
