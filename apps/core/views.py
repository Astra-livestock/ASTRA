from django.db.models import Q
from rest_framework import filters, viewsets
from rest_framework.decorators import action
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from apps.accounts.permissions import RBACPermission, TenantPermission
from apps.accounts.services import log_action

from .models import (
    Animal,
    AnimalGroupHistory,
    AnimalIdentifier,
    Attachment,
    Breed,
    HousingGroup,
    Location,
    Species,
)
from .serializers import (
    AnimalCreateSerializer,
    AnimalDetailSerializer,
    AnimalGroupHistorySerializer,
    AnimalIdentifierSerializer,
    AnimalListSerializer,
    AttachmentSerializer,
    BreedSerializer,
    HousingGroupSerializer,
    LocationSerializer,
    SpeciesSerializer,
)


class SpeciesViewSet(viewsets.ReadOnlyModelViewSet):
    """GET /api/species/ — справочник видов."""

    queryset = Species.objects.all()
    serializer_class = SpeciesSerializer
    permission_classes = [IsAuthenticated, TenantPermission, RBACPermission]
    read_permission = "species:read"
    write_permission = "species:write"
    pagination_class = None


class BreedViewSet(viewsets.ModelViewSet):
    """CRUD /api/breeds/ — RBAC: read для всех, write для admin/zootech."""

    serializer_class = BreedSerializer
    permission_classes = [IsAuthenticated, TenantPermission, RBACPermission]
    read_permission = "breed:read"
    write_permission = "breed:write"
    filter_backends = [filters.SearchFilter]
    search_fields = ["name"]

    def get_queryset(self):
        qs = Breed.objects.select_related("species").all()
        species = self.request.query_params.get("species")
        if species:
            qs = qs.filter(species_id=species)
        return qs


class LocationViewSet(viewsets.ModelViewSet):
    """CRUD /api/locations/."""

    serializer_class = LocationSerializer
    permission_classes = [IsAuthenticated, TenantPermission, RBACPermission]
    read_permission = "animal:read"
    write_permission = "animal:write"

    def get_queryset(self):
        if self.request.user.tenant_id:
            return Location.objects.filter(tenant=self.request.user.tenant)
        return Location.objects.none()

    def perform_create(self, serializer):
        serializer.save(tenant=self.request.user.tenant)


class HousingGroupViewSet(viewsets.ModelViewSet):
    """CRUD /api/groups/."""

    serializer_class = HousingGroupSerializer
    permission_classes = [IsAuthenticated, TenantPermission, RBACPermission]
    read_permission = "animal:read"
    write_permission = "animal:write"

    def get_queryset(self):
        if self.request.user.tenant_id:
            qs = HousingGroup.objects.filter(tenant=self.request.user.tenant).select_related(
                "location", "species",
            )
            species = self.request.query_params.get("species")
            if species:
                qs = qs.filter(species_id=species)
            return qs
        return HousingGroup.objects.none()

    def perform_create(self, serializer):
        serializer.save(tenant=self.request.user.tenant)


class AnimalViewSet(viewsets.ModelViewSet):
    """CRUD /api/animals/."""

    permission_classes = [IsAuthenticated, TenantPermission, RBACPermission]
    read_permission = "animal:read"
    write_permission = "animal:write"
    filter_backends = [filters.SearchFilter, filters.OrderingFilter]
    search_fields = ["inventory_number", "name", "rfid_tag"]
    ordering_fields = ["inventory_number", "name", "date_of_birth", "status", "created_at"]
    ordering = ["-created_at"]

    def get_serializer_class(self):
        if self.action == "create":
            return AnimalCreateSerializer
        if self.action == "list":
            return AnimalListSerializer
        return AnimalDetailSerializer

    def get_queryset(self):
        if not self.request.user.tenant_id:
            return Animal.objects.none()
        qs = Animal.objects.filter(tenant=self.request.user.tenant).select_related(
            "species", "breed", "current_group", "mother", "father",
        )
        species = self.request.query_params.get("species")
        if species:
            qs = qs.filter(species_id=species)
        status_filter = self.request.query_params.get("status")
        if status_filter:
            qs = qs.filter(status=status_filter)
        group = self.request.query_params.get("group")
        if group:
            qs = qs.filter(current_group_id=group)
        sex = self.request.query_params.get("sex")
        if sex:
            qs = qs.filter(sex=sex)
        return qs

    def perform_create(self, serializer):
        animal = serializer.save(tenant=self.request.user.tenant)
        log_action(
            user=self.request.user,
            action="animal_created",
            object_type="Animal",
            object_id=animal.id,
            ip_address=self.request.META.get("REMOTE_ADDR"),
        )

    def perform_update(self, serializer):
        animal = serializer.save()
        log_action(
            user=self.request.user,
            action="animal_updated",
            object_type="Animal",
            object_id=animal.id,
            ip_address=self.request.META.get("REMOTE_ADDR"),
        )

    @action(detail=True, methods=["get"])
    def history(self, request, pk=None):
        """GET /api/animals/{id}/history/ — история перемещений."""
        animal = self.get_object()
        history = AnimalGroupHistory.objects.filter(animal=animal).select_related(
            "from_group", "to_group", "moved_by",
        )
        serializer = AnimalGroupHistorySerializer(history, many=True)
        return Response(serializer.data)

    @action(detail=True, methods=["get"])
    def attachments(self, request, pk=None):
        """GET /api/animals/{id}/attachments/."""
        animal = self.get_object()
        attachments = Attachment.objects.filter(animal=animal)
        serializer = AttachmentSerializer(attachments, many=True)
        return Response(serializer.data)


class AnimalIdentifierViewSet(viewsets.ModelViewSet):
    """CRUD /api/identifiers/ — средства маркирования."""

    serializer_class = AnimalIdentifierSerializer
    permission_classes = [IsAuthenticated, TenantPermission, RBACPermission]
    read_permission = "identifier:read"
    write_permission = "identifier:write"

    def get_queryset(self):
        if self.request.user.tenant_id:
            qs = AnimalIdentifier.objects.filter(
                tenant=self.request.user.tenant,
            ).select_related("animal")
            animal = self.request.query_params.get("animal")
            if animal:
                qs = qs.filter(animal_id=animal)
            return qs
        return AnimalIdentifier.objects.none()

    def perform_create(self, serializer):
        serializer.save(tenant=self.request.user.tenant)


class AttachmentViewSet(viewsets.ModelViewSet):
    """CRUD /api/attachments/."""

    serializer_class = AttachmentSerializer
    permission_classes = [IsAuthenticated, TenantPermission, RBACPermission]
    read_permission = "animal:read"
    write_permission = "animal:write"

    def get_queryset(self):
        if self.request.user.tenant_id:
            return Attachment.objects.filter(tenant=self.request.user.tenant)
        return Attachment.objects.none()

    def perform_create(self, serializer):
        serializer.save(
            uploaded_by=self.request.user,
            tenant=self.request.user.tenant,
        )
