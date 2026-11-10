from rest_framework import filters, viewsets
from rest_framework.decorators import action
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from apps.accounts.permissions import RBACPermission, TenantPermission
from apps.accounts.services import get_client_ip, log_action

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

    def check_permissions(self, request):
        super().check_permissions(request)
        # Справочник пород общий для всех хозяйств: переименование/удаление
        # затронуло бы чужие хозяйства (.full-review S-M2) — только суперпользователь.
        if request.method in ("PUT", "PATCH", "DELETE") and not request.user.is_superuser:
            self.permission_denied(request, message="Изменять общий справочник пород может только суперпользователь.")

    def get_queryset(self):
        qs = Breed.objects.select_related("species").order_by("species__name", "name")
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
            from django.db.models import Count

            qs = (
                HousingGroup.objects.filter(tenant=self.request.user.tenant)
                .select_related("location", "species")
                .annotate(animals_total=Count("animals"))
                .order_by("name")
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
    delete_permission = "animal:delete"  # удаление — только администратор (§5.2)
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
            ip_address=get_client_ip(self.request),
        )

    def perform_update(self, serializer):
        animal = serializer.save()
        log_action(
            user=self.request.user,
            action="animal_updated",
            object_type="Animal",
            object_id=animal.id,
            ip_address=get_client_ip(self.request),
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

    @action(detail=False, methods=["get"], url_path="by-identifier")
    def by_identifier(self, request):
        """
        GET /api/animals/by-identifier/?value=XXX[&type=qr_code]

        Поиск животного по идентификатору (QR, RFID, ушная бирка, УИН).
        Основа мобильного сценария: камера → сканер → карточка.

        Параметры:
            value (обязательный) — точное значение
            type (опциональный) — фильтр по типу идентификатора
                                  (ear_tag/rfid/qr_code/uin/...)
            include_inactive (опциональный) — учитывать снятые идентификаторы

        Возвращает: AnimalDetailSerializer + identifier_meta
        """
        from rest_framework import status

        value = (request.query_params.get("value") or "").strip()
        if not value:
            return Response(
                {"detail": "Параметр 'value' обязателен."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if not request.user.tenant_id:
            return Response(
                {"detail": "Пользователь не привязан к хозяйству."},
                status=status.HTTP_403_FORBIDDEN,
            )

        identifier_qs = AnimalIdentifier.objects.filter(
            tenant=request.user.tenant,
            value=value,
        ).select_related("animal__species", "animal__breed", "animal__current_group")

        identifier_type = request.query_params.get("type")
        if identifier_type:
            identifier_qs = identifier_qs.filter(identifier_type=identifier_type)

        include_inactive = request.query_params.get("include_inactive", "").lower() == "true"
        if not include_inactive:
            identifier_qs = identifier_qs.filter(is_active=True)

        # Берём primary, если есть; иначе самый свежий по applied_at.
        identifier = identifier_qs.order_by("-is_primary", "-applied_at").first()

        if identifier is None:
            return Response(
                {"detail": "Животное с таким идентификатором не найдено."},
                status=status.HTTP_404_NOT_FOUND,
            )

        animal = identifier.animal
        animal_data = AnimalDetailSerializer(
            animal, context={"request": request},
        ).data

        return Response({
            "animal": animal_data,
            "identifier": {
                "id": str(identifier.id),
                "type": identifier.identifier_type,
                "type_display": identifier.get_identifier_type_display(),
                "value": identifier.value,
                "is_primary": identifier.is_primary,
                "is_active": identifier.is_active,
                "applied_at": identifier.applied_at.isoformat() if identifier.applied_at else None,
            },
        })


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
            ).select_related("animal__species")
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
