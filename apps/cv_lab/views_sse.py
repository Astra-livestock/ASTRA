"""SSE-эндпоинт для live-телеметрии."""
from __future__ import annotations

import json
import logging
import time

from django.http import StreamingHttpResponse
from django.shortcuts import get_object_or_404
from django.utils.decorators import method_decorator
from django.views.generic import View

from apps.accounts.decorators import permission_required

from .models import LabLiveSession

logger = logging.getLogger(__name__)


def _tenant(request):
    return getattr(request, "tenant", None) or getattr(request.user, "tenant", None)


@method_decorator(permission_required("cv_lab:read"), name="dispatch")
class LabLiveStreamView(View):
    """GET /api/cv/lab/live-sessions/{id}/stream/ — SSE-стрим телеметрии."""

    def get(self, request, pk):
        tenant = _tenant(request)
        session = get_object_or_404(LabLiveSession, pk=pk, lab_session__tenant=tenant)

        def event_stream():
            from django.core.cache import cache

            last_payload = None
            heartbeat_t = time.monotonic()
            cache_key = f"cv_lab:live:{session.id}:last"
            while True:
                if session.status == LabLiveSession.Status.STOPPED:
                    yield "event: end\ndata: {}\n\n"
                    return
                payload = cache.get(cache_key)
                if payload and payload != last_payload:
                    yield f"event: tick\ndata: {json.dumps(payload)}\n\n"
                    last_payload = payload
                # heartbeat каждые 15 сек чтобы прокси не закрывал
                now = time.monotonic()
                if now - heartbeat_t >= 15:
                    yield ": heartbeat\n\n"
                    heartbeat_t = now
                time.sleep(0.3)
                # обновляем из БД на случай если статус изменился
                session.refresh_from_db(fields=["status"])

        resp = StreamingHttpResponse(event_stream(), content_type="text/event-stream")
        resp["Cache-Control"] = "no-cache"
        resp["X-Accel-Buffering"] = "no"  # для nginx
        return resp
