from rest_framework import generics
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.permissions import IsAdmin

from .models import License
from .serializers import LicenseSerializer
from .services import get_enabled_features


class LicenseDetailView(generics.RetrieveAPIView):
    """GET /api/license/ — только admin (§5.2)."""

    serializer_class = LicenseSerializer
    permission_classes = [IsAuthenticated, IsAdmin]

    def get_object(self):
        return License.objects.get(tenant=self.request.user.tenant)


class EnabledFeaturesView(APIView):
    """GET /api/license/features/ — список активных модулей."""

    permission_classes = [IsAuthenticated]

    def get(self, request):
        if not request.user.tenant:
            return Response({"features": []})
        features = get_enabled_features(request.user.tenant)
        return Response({"features": features})
