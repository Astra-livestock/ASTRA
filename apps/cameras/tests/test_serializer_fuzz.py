"""
Fuzz-тесты StartRecordingSerializer на адверсариальных JSON-нагрузках.

Цель — поймать KeyError/AttributeError/TypeError, которые превращаются в
HTTP 500 и протекают информацию о структуре stack frame'а в ответе.

Все эти тесты должны давать строго < 500 статус.
"""
from __future__ import annotations

import pytest
from rest_framework.test import APIClient

from apps.accounts.tests.factories import UserFactory
from apps.cameras.models import CameraDevice, RecordingSession
from apps.cameras.tests.factories import CameraDeviceFactory, CameraSessionFactory


def _api(user):
    c = APIClient()
    c.force_authenticate(user=user)
    return c


def _setup():
    cam = CameraDeviceFactory(kind=CameraDevice.Kind.MOCK)
    user = UserFactory(tenant=cam.tenant, role="admin")
    sess = CameraSessionFactory(camera=cam, tenant=cam.tenant)
    return user, sess


@pytest.mark.django_db
class TestSerializerFuzzInputs:
    def test_empty_body_returns_4xx(self):
        user, sess = _setup()
        resp = _api(user).post(
            f"/api/camera-sessions/{sess.id}/start-recording/",
            data={},
            format="json",
        )
        # Должно быть 400 или 201 (defaults применились). Не 500.
        assert resp.status_code < 500, resp.content

    def test_only_kind_returns_201_or_4xx(self, tmp_path, settings):
        """Только kind, остальное по дефолту → должно сработать или 4xx."""
        settings.MEDIA_ROOT = str(tmp_path)
        user, sess = _setup()
        resp = _api(user).post(
            f"/api/camera-sessions/{sess.id}/start-recording/",
            data={"kind": "rgb_video"},
            format="json",
        )
        assert resp.status_code < 500, resp.content

    @pytest.mark.parametrize("payload", [
        {"kind": "rgb_video", "fps": [1, 2, 3]},          # list вместо int
        {"kind": "rgb_video", "fps": {"value": 5}},       # dict вместо int
        {"kind": ["rgb_video"]},                            # list вместо str
        {"kind": "rgb_video", "duration_max_sec": "1.5"},  # float-as-str
        {"kind": "rgb_video", "params": "string-not-dict"},  # str вместо dict
        {"kind": "rgb_video", "params": [1, 2, 3]},        # list для params
        {"unknown_field": "x", "kind": "rgb_video"},       # лишнее поле
    ])
    def test_malformed_payload_no_5xx(self, payload, tmp_path, settings):
        settings.MEDIA_ROOT = str(tmp_path)
        user, sess = _setup()
        resp = _api(user).post(
            f"/api/camera-sessions/{sess.id}/start-recording/",
            data=payload,
            format="json",
        )
        assert resp.status_code < 500, f"payload={payload}: {resp.status_code} {resp.content}"

    def test_bom_in_string_param(self, tmp_path, settings):
        """BOM (U+FEFF) в строке params — JSONField сохраняет literally."""
        settings.MEDIA_ROOT = str(tmp_path)
        user, sess = _setup()
        bom_label = "﻿label"
        resp = _api(user).post(
            f"/api/camera-sessions/{sess.id}/start-recording/",
            data={
                "kind": "rgb_video", "fps": 5, "duration_max_sec": 1,
                "params": {bom_label: "x"},
            },
            format="json",
        )
        assert resp.status_code == 201, resp.content
        rec = RecordingSession.objects.get(pk=resp.json()["id"])
        # BOM-ключ сохранён как есть
        assert bom_label in rec.metadata_json["params_input"]

    def test_unicode_emoji_in_params(self, tmp_path, settings):
        settings.MEDIA_ROOT = str(tmp_path)
        user, sess = _setup()
        resp = _api(user).post(
            f"/api/camera-sessions/{sess.id}/start-recording/",
            data={
                "kind": "rgb_video", "fps": 5, "duration_max_sec": 1,
                "params": {"emoji": "\U0001f411\U0001f404\U0001f69c", "ru": "Тест"},
            },
            format="json",
        )
        assert resp.status_code == 201, resp.content

    def test_huge_params_payload_handled(self, tmp_path, settings):
        """100 KB params — JSONField должен принять, не разбираться по бэктрейсу."""
        settings.MEDIA_ROOT = str(tmp_path)
        user, sess = _setup()
        big_str = "x" * 100_000
        resp = _api(user).post(
            f"/api/camera-sessions/{sess.id}/start-recording/",
            data={
                "kind": "rgb_video", "fps": 5, "duration_max_sec": 1,
                "params": {"big": big_str},
            },
            format="json",
        )
        assert resp.status_code in (201, 400, 413), resp.content

    def test_null_byte_in_params_value(self, tmp_path, settings):
        """NUL-byte в значении/ключах — серилизатор strip'ает \\x00, ожидаем 201."""
        settings.MEDIA_ROOT = str(tmp_path)
        user, sess = _setup()
        # NUL через chr(0) — иначе source-парсер pytest падает на literal NUL.
        nul = chr(0)
        resp = _api(user).post(
            f"/api/camera-sessions/{sess.id}/start-recording/",
            data={
                "kind": "rgb_video", "fps": 5, "duration_max_sec": 1,
                "params": {
                    "x" + nul + "key": "before" + nul + "after",
                    "list": [nul + "y"],
                },
            },
            format="json",
        )
        assert resp.status_code == 201, resp.content
        rec = RecordingSession.objects.get(pk=resp.json()["id"])
        saved = rec.metadata_json["params_input"]
        assert "xkey" in saved
        assert saved["xkey"] == "beforeafter"
        assert saved["list"] == ["y"]
