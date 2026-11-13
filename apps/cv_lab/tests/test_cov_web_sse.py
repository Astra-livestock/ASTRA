"""
Веб-страницы лаборатории CV (списки с фильтрами, карточки, аннотатор,
изоляция хозяйств) и SSE-поток телеметрии live-сессии.
"""
from types import SimpleNamespace
from unittest import mock

import pytest
from django.core.cache import cache
from django.test import Client
from django.urls import reverse

from apps.accounts.tests.factories import TenantFactory, UserFactory
from apps.cameras.tests.factories import CameraDeviceFactory
from apps.cv.tests.factories import ModelVersionFactory
from apps.cv_lab import views_sse
from apps.cv_lab.models import (
    LabDataset,
    LabDatasetItem,
    LabLiveSession,
    LabMetricSnapshot,
    LabRun,
    LabSession,
    LabTrainingJob,
    LabTrainingMetric,
)

pytestmark = pytest.mark.django_db


@pytest.fixture
def env():
    tenant = TenantFactory()
    admin = UserFactory(tenant=tenant, role="admin")
    client = Client()
    client.force_login(admin)
    sess = LabSession.objects.create(tenant=tenant, name="lab", created_by=admin)
    ds = LabDataset.objects.create(lab_session=sess, name="d1")
    items = [LabDatasetItem.objects.create(dataset=ds, frame_index=i, width=64, height=48) for i in range(3)]
    mv = ModelVersionFactory()
    run = LabRun.objects.create(lab_session=sess, dataset=ds, model_version=mv, kind=LabRun.Kind.OFFLINE_DATASET)
    LabMetricSnapshot.objects.create(run=run, kind="detection", data_json={"map50": 0.5})
    live = LabLiveSession.objects.create(lab_session=sess, camera=CameraDeviceFactory(tenant=tenant), model_version=mv)
    job = LabTrainingJob.objects.create(lab_session=sess, base_model_version=mv, dataset=ds)
    LabTrainingMetric.objects.create(job=job, epoch=1, train_loss=0.5, map_50=0.4)
    return SimpleNamespace(client=client, sess=sess, ds=ds, items=items, run=run, live=live, job=job)


def page(client, name, *args, **query):
    resp = client.get(reverse(f"cv_lab:{name}", args=args), query)
    assert resp.status_code == 200, (name, resp.status_code)
    return resp


class TestPages:
    def test_lists_and_details(self, env):
        c = env.client
        page(c, "home")
        assert env.sess in page(c, "session_list", kind=env.sess.kind, status=env.sess.status).context["sessions"]
        assert list(page(c, "session_list", kind="nope").context["sessions"]) == []
        page(c, "session_detail", env.sess.id)
        assert len(page(c, "dataset_list", session=str(env.sess.id)).context["datasets"]) == 1
        assert page(c, "dataset_detail", env.ds.id).context["items_total"] == 3
        assert len(page(c, "run_list", session=str(env.sess.id)).context["runs"]) == 1
        assert page(c, "run_detail", env.run.id).context["metrics"] == {"detection": {"map50": 0.5}}
        page(c, "live_list")
        page(c, "live_detail", env.live.id)
        page(c, "training_list")
        assert page(c, "training_detail", env.job.id).context["metrics_json"][0]["map_50"] == 0.4

    def test_annotator_navigation(self, env):
        first, middle, last = env.items
        ctx = page(env.client, "dataset_annotator", env.ds.id, middle.id).context
        assert (ctx["prev_id"], ctx["next_id"], ctx["item_index"]) == (first.id, last.id, 2)
        ctx = page(env.client, "dataset_annotator", env.ds.id, first.id).context
        assert ctx["prev_id"] is None
        ctx = page(env.client, "dataset_annotator", env.ds.id, last.id).context
        assert ctx["next_id"] is None

    def test_foreign_objects_404(self, env):
        other = Client()
        other.force_login(UserFactory(tenant=TenantFactory(), role="admin"))
        for name, obj in (("session_detail", env.sess), ("dataset_detail", env.ds), ("run_detail", env.run),
                          ("live_detail", env.live), ("training_detail", env.job)):
            assert other.get(reverse(f"cv_lab:{name}", args=[obj.id])).status_code == 404

    def test_user_without_tenant_sees_nothing(self, env):
        client = Client()
        client.force_login(UserFactory(tenant=None, role="admin"))
        assert page(client, "home").context["recent_sessions"] == []
        assert list(page(client, "session_list").context["sessions"]) == []
        assert page(client, "run_list").context["model_versions_count"] == 0


class TestLiveStream:
    def stream(self, env, live, ticks):
        clock = iter(range(0, 1000, 10))
        fake_time = SimpleNamespace(monotonic=lambda: next(clock), sleep=lambda s: None)
        refreshes = iter(ticks)

        def refresh(self, fields=None):
            self.status = next(refreshes)

        with mock.patch.object(views_sse, "time", fake_time), \
                mock.patch.object(LabLiveSession, "refresh_from_db", refresh):
            resp = env.client.get(reverse("lab-live-stream", args=[live.id]))
            assert resp["Content-Type"] == "text/event-stream"
            return "".join(chunk.decode() for chunk in resp.streaming_content)

    def test_ticks_heartbeat_and_end(self, env):
        cache.set(f"cv_lab:live:{env.live.id}:last", {"in": 2}, 60)
        running = LabLiveSession.Status.RUNNING
        body = self.stream(env, env.live, [running, running, LabLiveSession.Status.STOPPED])
        cache.delete(f"cv_lab:live:{env.live.id}:last")
        assert body.count("event: tick") == 1 and ": heartbeat" in body and body.endswith("event: end\ndata: {}\n\n")

    def test_stopped_session_ends_at_once(self, env):
        LabLiveSession.objects.filter(pk=env.live.pk).update(status=LabLiveSession.Status.STOPPED)
        assert self.stream(env, env.live, []) == "event: end\ndata: {}\n\n"
