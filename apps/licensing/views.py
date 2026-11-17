from django.utils.translation import gettext_lazy
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema
from rest_framework import generics
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.permissions import RBACPermission, TenantPermission

from .models import License
from .serializers import LicenseSerializer
from .services import get_enabled_features


class LicenseDetailView(generics.RetrieveAPIView):
    """GET /api/license/ — только admin."""

    serializer_class = LicenseSerializer
    permission_classes = [IsAuthenticated, TenantPermission, RBACPermission]
    read_permission = "tenant:settings"
    write_permission = "tenant:settings"

    def get_object(self):
        from django.shortcuts import get_object_or_404

        return get_object_or_404(License, tenant=self.request.user.tenant)


@extend_schema(responses=OpenApiTypes.OBJECT, summary=gettext_lazy("Включённые функции лицензии хозяйства"))
class EnabledFeaturesView(APIView):
    """GET /api/license/features/ — список активных модулей."""

    permission_classes = [IsAuthenticated]

    def get(self, request):
        if not request.user.tenant:
            return Response({"features": []})
        features = get_enabled_features(request.user.tenant)
        return Response({"features": features})
