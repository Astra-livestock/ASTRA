"""Тест build_gt_from_corrections — proxy GT из существующих CountingCorrection.

Логика: берём последнюю корректировку оператора как «истинный» счёт.
"""
from __future__ import annotations

import pytest

from apps.accounts.tests.factories import TenantFactory, UserFactory
from apps.cv.models import CountingCorrection, CountingSession
from apps.cv_lab.models import LabCountingGT, LabDataset, LabSession
from apps.cv_lab.services.proxy_gt import build_gt_from_corrections

pytestmark = pytest.mark.django_db


def _make_session_with_correction(tenant, user, count_in_before, count_in_after, count_out_after):
    """Создать CountingSession и одну CountingCorrection для неё."""
    from apps.cameras.tests.factories import CameraDeviceFactory
    from apps.core.tests.factories import SpeciesFactory

    sp = SpeciesFactory()
    cam = CameraDeviceFactory(tenant=tenant)
    sess = CountingSession.objects.create(
        tenant=tenant,
        camera=cam,
        species=sp,
        direction=CountingSession.Direction.INTO_PEN,
        raw_count_in=count_in_before,
        raw_count_out=0,
    )
    CountingCorrection.objects.create(
        tenant=tenant,
        session=sess,
        before_count_in=count_in_before,
        before_count_out=0,
        after_count_in=count_in_after,
        after_count_out=count_out_after,
        reason=CountingCorrection.Reason.MISSED,
        corrected_by=user,
    )
    return sess


class TestProxyGT:
    def test_builds_gt_from_corrections(self):
        t = TenantFactory()
        u = UserFactory(tenant=t, role="admin")
        sess = LabSession.objects.create(tenant=t, name="proxy", created_by=u)
        ds = LabDataset.objects.create(lab_session=sess, name="proxy-gt", kind=LabDataset.Kind.COUNTING_GT)

        cs1 = _make_session_with_correction(t, u, 10, 12, 0)
        cs2 = _make_session_with_correction(t, u, 5, 7, 1)

        result = build_gt_from_corrections(dataset=ds)
        assert result["created"] == 2
        gts = LabCountingGT.objects.filter(dataset=ds)
        assert gts.count() == 2
        gt_for_cs1 = gts.get(counting_session=cs1)
        assert gt_for_cs1.gt_count_in == 12
        assert gt_for_cs1.gt_count_out == 0
        gt_for_cs2 = gts.get(counting_session=cs2)
        assert gt_for_cs2.gt_count_in == 7
        assert gt_for_cs2.gt_count_out == 1

    def test_updates_existing_gt_on_second_run(self):
        t = TenantFactory()
        u = UserFactory(tenant=t, role="admin")
        sess = LabSession.objects.create(tenant=t, name="proxy", created_by=u)
        ds = LabDataset.objects.create(lab_session=sess, name="proxy-gt", kind=LabDataset.Kind.COUNTING_GT)

        cs = _make_session_with_correction(t, u, 10, 11, 0)
        result1 = build_gt_from_corrections(dataset=ds)
        assert result1["created"] == 1

        # Добавим ещё одну корректировку — она «более свежая»
        CountingCorrection.objects.create(
            tenant=t,
            session=cs,
            before_count_in=11,
            before_count_out=0,
            after_count_in=15,
            after_count_out=2,
            reason=CountingCorrection.Reason.MISSED,
            corrected_by=u,
        )
        result2 = build_gt_from_corrections(dataset=ds)
        # GT уже есть — update, а не create
        assert result2["created"] == 0
        gt = LabCountingGT.objects.get(dataset=ds, counting_session=cs)
        assert gt.gt_count_in == 15
        assert gt.gt_count_out == 2

    def test_isolates_by_tenant(self):
        t1 = TenantFactory()
        u1 = UserFactory(tenant=t1, role="admin")
        t2 = TenantFactory()
        u2 = UserFactory(tenant=t2, role="admin")

        # Сессия с корректировкой в t2 — не должна попасть в t1.GT
        _make_session_with_correction(t2, u2, 5, 7, 0)

        sess1 = LabSession.objects.create(tenant=t1, name="t1", created_by=u1)
        ds1 = LabDataset.objects.create(lab_session=sess1, name="t1-ds")
        result = build_gt_from_corrections(dataset=ds1)
        assert result["created"] == 0
