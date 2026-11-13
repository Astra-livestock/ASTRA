from django.utils.translation import gettext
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
    queryset = Breed.objects.none()  # модель для OpenAPI; данные — get_queryset()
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
            self.permission_denied(request, message=gettext("Изменять общий справочник пород может только суперпользователь."))

    def get_queryset(self):
        qs = Breed.objects.select_related("species").order_by("species__name", "name")
        species = self.request.query_params.get("species")
        if species:
            qs = qs.filter(species_id=species)
        return qs


class LocationViewSet(viewsets.ModelViewSet):
    """CRUD /api/locations/."""

    serializer_class = LocationSerializer
    queryset = Location.objects.none()  # модель для OpenAPI; данные — get_queryset()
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
    queryset = HousingGroup.objects.none()  # модель для OpenAPI; данные — get_queryset()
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

    queryset = Animal.objects.none()  # модель для OpenAPI; данные — get_queryset()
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
        ).order_by("-moved_at")
        return self._paginated(history, AnimalGroupHistorySerializer)

    @action(detail=True, methods=["get"])
    def attachments(self, request, pk=None):
        """GET /api/animals/{id}/attachments/."""
        animal = self.get_object()
        attachments = Attachment.objects.filter(animal=animal).select_related("uploaded_by").order_by("-created_at")
        return self._paginated(attachments, AttachmentSerializer)

    def _paginated(self, queryset, serializer_class):
        """Вложенные списки пагинируются так же, как основные (A-23)."""
        page = self.paginate_queryset(queryset)
        context = self.get_serializer_context()
        if page is not None:
            return self.get_paginated_response(serializer_class(page, many=True, context=context).data)
        return Response(serializer_class(queryset, many=True, context=context).data)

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
                {"detail": gettext("Параметр 'value' обязателен.")},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if not request.user.tenant_id:
            return Response(
                {"detail": gettext("Пользователь не привязан к хозяйству.")},
                status=status.HTTP_403_FORBIDDEN,
            )

        from .services import find_animal_by_identifier, identifier_summary

        animal, identifier = find_animal_by_identifier(
            request.user.tenant, value,
            identifier_type=request.query_params.get("type"),
            include_inactive=request.query_params.get("include_inactive", "").lower() == "true",
        )
        if animal is None:
            return Response(
                {"detail": gettext("Животное с таким идентификатором не найдено.")},
                status=status.HTTP_404_NOT_FOUND,
            )

        animal_data = AnimalDetailSerializer(
            animal, context={"request": request},
        ).data

        return Response({"animal": animal_data, "identifier": identifier_summary(identifier, value)})


class AnimalIdentifierViewSet(viewsets.ModelViewSet):
    """CRUD /api/identifiers/ — средства маркирования."""

    serializer_class = AnimalIdentifierSerializer
    queryset = AnimalIdentifier.objects.none()  # модель для OpenAPI; данные — get_queryset()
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
    queryset = Attachment.objects.none()  # модель для OpenAPI; данные — get_queryset()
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
