"""
DRF API для apps.cis: список профилей стран и экспортных заданий.
"""
from rest_framework import serializers, viewsets
from rest_framework.authentication import SessionAuthentication
from rest_framework.decorators import action
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from apps.accounts.authentication import BlacklistAwareJWTAuthentication
from apps.accounts.permissions import RBACPermission, TenantPermission
from apps.cis.models import CountryProfile, GovExportJob
from apps.cis.services import run_export_job


class CountryProfileSerializer(serializers.ModelSerializer):
    class Meta:
        model = CountryProfile
        fields = [
            "code", "name_ru", "currency_code", "currency_symbol",
            "currency_decimals", "locale", "weight_unit", "distance_unit",
            "gov_system", "identifier_length", "timezone", "is_active",
        ]


class CountryProfileViewSet(viewsets.ReadOnlyModelViewSet):
    """
    Только чтение: справочник стран загружается миграцией.
    Для редактирования есть Django admin.
    """

    authentication_classes = [SessionAuthentication, BlacklistAwareJWTAuthentication]
    permission_classes = [IsAuthenticated, TenantPermission]
    serializer_class = CountryProfileSerializer
    queryset = CountryProfile.objects.filter(is_active=True)
    lookup_field = "code"


class GovExportJobSerializer(serializers.ModelSerializer):
    class Meta:
        model = GovExportJob
        fields = [
            "id", "country_code", "gov_system", "job_type", "file_format",
            "status", "period_from", "period_to", "record_count",
            "file_path", "operator_note", "error",
            "created_at", "updated_at", "submitted_at",
        ]
        read_only_fields = [
            "id", "status", "record_count", "file_path", "error",
            "created_at", "updated_at", "submitted_at",
        ]


class GovExportJobViewSet(viewsets.ModelViewSet):
    authentication_classes = [SessionAuthentication, BlacklistAwareJWTAuthentication]
    permission_classes = [IsAuthenticated, TenantPermission, RBACPermission]
    serializer_class = GovExportJobSerializer
    queryset = GovExportJob.objects.none()  # модель для OpenAPI; данные — get_queryset()
    read_permission = "cis:read"
    write_permission = "cis:export"
    http_method_names = ["get", "post", "patch", "head", "options"]

    def get_queryset(self):
        tenant = self.request.user.tenant
        return GovExportJob.objects.filter(tenant=tenant)

    def perform_create(self, serializer):
        tenant = self.request.user.tenant
        instance = serializer.save(
            tenant=tenant,
            requested_by=self.request.user,
            gov_system=serializer.validated_data.get("gov_system"),
        )
        # Если client пометил draft — оставляем как есть; если queued — запускаем сразу.
        if instance.status == GovExportJob.Status.QUEUED:
            run_export_job(instance)

    @action(detail=True, methods=["post"])
    def run(self, request, pk=None):
        """POST /api/cis-export-jobs/{id}/run/ — запустить подготовку файла."""
        job = self.get_object()
        run_export_job(job)
        job.refresh_from_db()
        return Response(GovExportJobSerializer(job).data)

    @action(detail=True, methods=["post"])
    def mark_submitted(self, request, pk=None):
        """Оператор отметил, что подал файл вручную."""
        job = self.get_object()
        note = request.data.get("note", "")[:500]
        job.mark_submitted(note=note)
        return Response(GovExportJobSerializer(job).data)
