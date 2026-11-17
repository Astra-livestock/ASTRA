"""
API endpoints for apps.cameras.

Все viewsets:
    - Применяют RBACPermission (camera-permissions из apps.cameras.permissions).
    - Фильтруют queryset по request.user.tenant.
    - Снимки и облака — read-only (иммутабельны).
"""
from __future__ import annotations

from django.shortcuts import get_object_or_404
from django.utils.translation import gettext, gettext_lazy
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.permissions import TenantPermission

from . import recording_services, services
from .adapters import SdkUnavailableError, list_all_devices
from .models import (
    CameraDevice,
    CameraSession,
    Capture,
    MultiCameraSession,
    PointCloud,
    RecordingSession,
)
from .permissions import (
    AgentTokenPermission,
    CameraAccessPermission,
    CameraAdminPermission,
)
from .serializers import (
    CameraDeviceSerializer,
    CameraDeviceStatusSerializer,
    CameraSessionSerializer,
    CaptureSerializer,
    FinishSessionSerializer,
    MultiCameraSessionSerializer,
    PointCloudSerializer,
    ReconstructPointCloudSerializer,
    RecordingSessionSerializer,
    StartMultiCameraSessionSerializer,
    StartRecordingSerializer,
    StartSessionSerializer,
)


def _tenant(request):
    return getattr(request, "tenant", None) or getattr(request.user, "tenant", None)


class CameraDeviceViewSet(viewsets.ModelViewSet):
    """Каталог камер. CRUD доступен admin; чтение — всем."""

    serializer_class = CameraDeviceSerializer
    permission_classes = [IsAuthenticated, TenantPermission, CameraAccessPermission]

    def get_queryset(self):
        tenant = _tenant(self.request)
        if not tenant:
            return CameraDevice.objects.none()
        return CameraDevice.objects.filter(tenant=tenant).order_by("name")

    def get_permissions(self):
        if self.action in {"create", "destroy", "update", "partial_update"}:
            return [IsAuthenticated(), TenantPermission(), CameraAdminPermission()]
        return super().get_permissions()

    def perform_create(self, serializer):
        serializer.save(tenant=_tenant(self.request))

    @action(detail=False, methods=["get"], url_path="discovery")
    def discovery(self, request):
        """Список физически подключённых камер по данным SDK (выполняется на web-host).

        Для production использования с реальными камерами — запросите camera-agent
        напрямую: GET {camera_agent_url}/discovery (защищён CAMERA_AGENT_TOKEN).
        """
        include_mock = request.query_params.get("include_mock", "1").lower() not in {"0", "false", "no"}
        return Response({"devices": list_all_devices(include_mock=include_mock)})

    @action(detail=True, methods=["get"], url_path="health")
    def health(self, request, pk=None):
        device = self.get_object()
        # Здесь возвращаем последний известный статус. Опрос живой камеры
        # делается camera-agent'ом через heartbeat.
        return Response({
            "id": str(device.id),
            "kind": device.kind,
            "status": device.status,
            "last_heartbeat_at": device.last_heartbeat_at,
            "last_error": device.last_error,
            "sdk_version": device.sdk_version,
        })


class CameraSessionViewSet(viewsets.ModelViewSet):
    serializer_class = CameraSessionSerializer
    permission_classes = [IsAuthenticated, TenantPermission, CameraAccessPermission]
    http_method_names = ["get", "post", "patch", "head", "options"]

    def get_queryset(self):
        tenant = _tenant(self.request)
        if not tenant:
            return CameraSession.objects.none()
        qs = CameraSession.objects.filter(tenant=tenant).select_related(
            "camera", "species", "animal", "location", "operator",
        )
        camera_id = self.request.query_params.get("camera")
        if camera_id:
            qs = qs.filter(camera_id=camera_id)
        animal_id = self.request.query_params.get("animal")
        if animal_id:
            qs = qs.filter(animal_id=animal_id)
        mode = self.request.query_params.get("mode")
        if mode:
            qs = qs.filter(mode=mode)
        st = self.request.query_params.get("status")
        if st:
            qs = qs.filter(status=st)
        return qs.order_by("-created_at")

    def perform_create(self, serializer):
        serializer.save(tenant=_tenant(self.request), operator=self.request.user)

    # --- session lifecycle ---
    @action(detail=False, methods=["post"], url_path="start")
    def start(self, request):
        ser = StartSessionSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        tenant = _tenant(request)
        camera = get_object_or_404(CameraDevice, pk=ser.validated_data["camera_id"], tenant=tenant)
        species = animal = location = None
        from apps.core.models import Animal, Location, Species

        species_id = ser.validated_data.get("species_id")
        if species_id:
            species = get_object_or_404(Species, pk=species_id)
        animal_id = ser.validated_data.get("animal_id")
        if animal_id:
            animal = get_object_or_404(Animal, pk=animal_id, tenant=tenant)
        location_id = ser.validated_data.get("location_id")
        if location_id:
            location = get_object_or_404(Location, pk=location_id, tenant=tenant)

        session = services.start_session(
            tenant=tenant,
            camera=camera,
            operator=request.user,
            mode=ser.validated_data["mode"],
            species=species,
            animal=animal,
            location=location,
            name=ser.validated_data.get("name", ""),
            comment=ser.validated_data.get("comment", ""),
            params=ser.validated_data.get("params") or {},
        )
        return Response(CameraSessionSerializer(session).data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=["post"], url_path="finish")
    def finish(self, request, pk=None):
        session = self.get_object()
        ser = FinishSessionSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        services.finish_session(session, status=ser.validated_data["status"])
        return Response(CameraSessionSerializer(session).data)

    # --- single captures (synchronous, через web-host адаптер) ---
    @action(detail=True, methods=["post"], url_path="capture-rgb")
    def capture_rgb(self, request, pk=None):
        session = self.get_object()
        try:
            cap = services.capture_rgb_for_session(session=session)
        except SdkUnavailableError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_503_SERVICE_UNAVAILABLE)
        return Response(CaptureSerializer(cap).data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=["post"], url_path="capture-depth")
    def capture_depth(self, request, pk=None):
        session = self.get_object()
        try:
            cap = services.capture_depth_for_session(session=session)
        except SdkUnavailableError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_503_SERVICE_UNAVAILABLE)
        except Exception as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        return Response(CaptureSerializer(cap).data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=["post"], url_path="capture-point-map")
    def capture_point_map(self, request, pk=None):
        session = self.get_object()
        try:
            cap = services.capture_point_map_for_session(session=session)
        except SdkUnavailableError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_503_SERVICE_UNAVAILABLE)
        except Exception as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        return Response(CaptureSerializer(cap).data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=["post"], url_path="capture-point-cloud-raw")
    def capture_point_cloud_raw(self, request, pk=None):
        session = self.get_object()
        try:
            pc = services.capture_raw_point_cloud_for_session(session=session)
        except SdkUnavailableError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_503_SERVICE_UNAVAILABLE)
        except Exception as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        return Response(PointCloudSerializer(pc).data, status=status.HTTP_201_CREATED)


class CaptureViewSet(viewsets.ReadOnlyModelViewSet):
    """Read-only API для снимков. Создание — через CameraSession actions."""

    serializer_class = CaptureSerializer
    permission_classes = [IsAuthenticated, TenantPermission, CameraAccessPermission]

    def get_queryset(self):
        tenant = _tenant(self.request)
        if not tenant:
            return Capture.objects.none()
        qs = Capture.objects.filter(tenant=tenant).select_related("session", "camera", "animal")
        session_id = self.request.query_params.get("session")
        if session_id:
            qs = qs.filter(session_id=session_id)
        kind = self.request.query_params.get("kind")
        if kind:
            qs = qs.filter(kind=kind)
        animal_id = self.request.query_params.get("animal")
        if animal_id:
            qs = qs.filter(animal_id=animal_id)
        return qs.order_by("-captured_at")


class PointCloudViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = PointCloudSerializer
    permission_classes = [IsAuthenticated, TenantPermission, CameraAccessPermission]

    def get_queryset(self):
        tenant = _tenant(self.request)
        if not tenant:
            return PointCloud.objects.none()
        qs = PointCloud.objects.filter(tenant=tenant).select_related("session", "camera", "animal", "parent_cloud")
        session_id = self.request.query_params.get("session")
        if session_id:
            qs = qs.filter(session_id=session_id)
        kind = self.request.query_params.get("kind")
        if kind:
            qs = qs.filter(kind=kind)
        return qs.order_by("-captured_at")

    @action(detail=True, methods=["post"], url_path="reconstruct")
    def reconstruct(self, request, pk=None):
        raw_cloud = self.get_object()
        if raw_cloud.kind != PointCloud.Kind.RAW:
            return Response(
                {"detail": gettext("Реконструкция доступна только для исходного облака точек.")},
                status=status.HTTP_400_BAD_REQUEST,
            )
        ser = ReconstructPointCloudSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        rec = services.reconstruct_point_cloud(
            raw_cloud=raw_cloud,
            voxel_size_m=ser.validated_data["voxel_size_m"],
            statistical_nb=ser.validated_data["statistical_nb"],
            statistical_std_ratio=ser.validated_data["statistical_std_ratio"],
        )
        return Response(PointCloudSerializer(rec).data, status=status.HTTP_201_CREATED)


# ---------------------------------------------------------------------------
# Recording sessions (single-camera).
# ---------------------------------------------------------------------------
class RecordingSessionViewSet(viewsets.ReadOnlyModelViewSet):
    """
    Список и детали записей. Создание — через CameraSessionViewSet action
    `start-recording` или через MultiCameraSessionViewSet.
    Остановка — POST /api/recordings/{id}/stop/.
    """

    serializer_class = RecordingSessionSerializer
    permission_classes = [IsAuthenticated, TenantPermission, CameraAccessPermission]

    def get_queryset(self):
        tenant = _tenant(self.request)
        if not tenant:
            return RecordingSession.objects.none()
        qs = RecordingSession.objects.filter(tenant=tenant).select_related(
            "camera", "camera_session", "multi_session",
        )
        camera_id = self.request.query_params.get("camera")
        if camera_id:
            qs = qs.filter(camera_id=camera_id)
        st = self.request.query_params.get("status")
        if st:
            qs = qs.filter(status=st)
        kind = self.request.query_params.get("kind")
        if kind:
            qs = qs.filter(kind=kind)
        return qs.order_by("-created_at")

    @action(detail=True, methods=["post"], url_path="stop")
    def stop(self, request, pk=None):
        rec = self.get_object()
        rec = recording_services.stop_recording_session(rec)
        return Response(RecordingSessionSerializer(rec).data)

    @action(detail=True, methods=["post"], url_path="cancel")
    def cancel(self, request, pk=None):
        rec = self.get_object()
        rec = recording_services.cancel_recording_session(rec)
        return Response(RecordingSessionSerializer(rec).data)


# ---------------------------------------------------------------------------
# Multi-camera sessions (одновременная запись с нескольких камер).
# ---------------------------------------------------------------------------
class MultiCameraSessionViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = MultiCameraSessionSerializer
    permission_classes = [IsAuthenticated, TenantPermission, CameraAccessPermission]

    def get_queryset(self):
        tenant = _tenant(self.request)
        if not tenant:
            return MultiCameraSession.objects.none()
        qs = MultiCameraSession.objects.filter(tenant=tenant).select_related(
            "species", "location", "operator",
        ).prefetch_related("devices__camera", "devices__recording")
        st = self.request.query_params.get("status")
        if st:
            qs = qs.filter(status=st)
        mode = self.request.query_params.get("mode")
        if mode:
            qs = qs.filter(mode=mode)
        return qs.order_by("-created_at")

    @action(detail=False, methods=["post"], url_path="start")
    def start(self, request):
        ser = StartMultiCameraSessionSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        tenant = _tenant(request)
        cameras = list(
            CameraDevice.objects.filter(
                tenant=tenant,
                id__in=ser.validated_data["cameras"],
                is_active=True,
            )
        )
        missing = set(ser.validated_data["cameras"]) - {c.id for c in cameras}
        if missing:
            return Response(
                {"detail": gettext('Камеры не найдены или неактивны: {sorted}').format(sorted=sorted(str(x) for x in missing))},
                status=status.HTTP_400_BAD_REQUEST,
            )

        from apps.core.models import Location, Species

        species = None
        if ser.validated_data.get("species_id"):
            species = get_object_or_404(Species, pk=ser.validated_data["species_id"])
        location = None
        if ser.validated_data.get("location_id"):
            location = get_object_or_404(
                Location, pk=ser.validated_data["location_id"], tenant=tenant,
            )

        try:
            multi = recording_services.start_multi_camera_session(
                tenant=tenant,
                cameras=cameras,
                operator=request.user,
                mode=ser.validated_data["mode"],
                sync_mode=ser.validated_data["sync_mode"],
                kind=ser.validated_data["kind"],
                fps=ser.validated_data["fps"],
                duration_max_sec=ser.validated_data.get("duration_max_sec"),
                frames_max=ser.validated_data.get("frames_max"),
                species=species,
                location=location,
                name=ser.validated_data.get("name", ""),
                comment=ser.validated_data.get("comment", ""),
                params=ser.validated_data.get("params") or {},
            )
        except ValueError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        return Response(
            MultiCameraSessionSerializer(multi).data,
            status=status.HTTP_201_CREATED,
        )

    @action(detail=True, methods=["post"], url_path="stop")
    def stop(self, request, pk=None):
        multi = self.get_object()
        multi = recording_services.stop_multi_camera_session(multi)
        return Response(MultiCameraSessionSerializer(multi).data)


# ---------------------------------------------------------------------------
# Patch CameraSessionViewSet: start/stop recording в контексте сессии.
# ---------------------------------------------------------------------------
def _attach_recording_actions():
    """
    Динамически добавляет actions start-recording / stop-recording в
    CameraSessionViewSet. Сделано через replace, чтобы не дублировать класс.
    """
    from rest_framework.decorators import action as drf_action

    @drf_action(detail=True, methods=["post"], url_path="start-recording")
    def start_recording(self, request, pk=None):
        session = self.get_object()
        ser = StartRecordingSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        # camera_id может приходить, но обычно — фиксированная камера сессии.
        camera = session.camera
        camera_id = ser.validated_data.get("camera_id")
        if camera_id and camera_id != camera.id:
            return Response(
                {"detail": gettext("camera_id не совпадает с камерой сессии.")},
                status=status.HTTP_400_BAD_REQUEST,
            )
        try:
            rec = recording_services.start_recording_session(
                tenant=session.tenant,
                camera=camera,
                operator=request.user,
                kind=ser.validated_data["kind"],
                fps=ser.validated_data["fps"],
                camera_session=session,
                duration_max_sec=ser.validated_data.get("duration_max_sec"),
                frames_max=ser.validated_data.get("frames_max"),
                params=ser.validated_data.get("params") or {},
            )
        except SdkUnavailableError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_503_SERVICE_UNAVAILABLE)
        except ValueError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        return Response(
            RecordingSessionSerializer(rec).data,
            status=status.HTTP_201_CREATED,
        )

    @drf_action(detail=True, methods=["get"], url_path="recordings")
    def list_recordings(self, request, pk=None):
        session = self.get_object()
        qs = session.recordings.order_by("-created_at")
        return Response(RecordingSessionSerializer(qs, many=True).data)

    CameraSessionViewSet.start_recording = start_recording
    CameraSessionViewSet.list_recordings = list_recordings


_attach_recording_actions()


# ---------------------------------------------------------------------------
# camera-agent integration: heartbeat + capture upload.
# ---------------------------------------------------------------------------
@extend_schema(request=OpenApiTypes.OBJECT, responses=OpenApiTypes.OBJECT, summary=gettext_lazy("Пульс локального агента камер (токен агента)"), auth=[])
class AgentHeartbeatView(APIView):
    """
    POST /api/agent/cameras/{device_id}/heartbeat/

    Camera-agent шлёт сюда статус каждые ~10 секунд. Защищено X-Agent-Token.
    """

    permission_classes = [AgentTokenPermission]
    authentication_classes: list = []  # static token, не JWT

    def post(self, request, device_id):
        device = get_object_or_404(CameraDevice, pk=device_id)
        ser = CameraDeviceStatusSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        services.sync_camera_status_from_agent(
            device=device,
            status=ser.validated_data["status"],
            last_error=ser.validated_data.get("last_error", ""),
            sdk_version=ser.validated_data.get("sdk_version", ""),
            extra=ser.validated_data.get("extra") or {},
        )
        return Response({"ok": True, "tenant_id": str(device.tenant_id)})


@extend_schema(request=OpenApiTypes.OBJECT, responses=OpenApiTypes.OBJECT, summary=gettext_lazy("Камеры, обнаруженные локальным агентом"), auth=[])
class AgentDiscoveryView(APIView):
    """
    GET /api/agent/discovery/

    Camera-agent периодически шлёт сюда snapshot обнаруженных камер,
    чтобы web-интерфейс мог показать «вот что физически подключено».
    """

    permission_classes = [AgentTokenPermission]
    authentication_classes: list = []

    def post(self, request):
        agent_id = request.data.get("agent_id", "")
        devices = request.data.get("devices", [])
        if not isinstance(devices, list):
            return Response({"detail": "devices must be a list"}, status=400)
        # Опционально логируем; не пишем в БД, т.к. CameraDevice создаётся
        # явно администратором. Эта ручка — для подсказки UI.
        return Response({"ok": True, "agent_id": agent_id, "count": len(devices)})
