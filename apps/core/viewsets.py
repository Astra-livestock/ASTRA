"""
Базовый ViewSet для immutable event моделей (§4.2).
Только create + read. Коррекция и отмена — через actions.
"""
from django.db import transaction
from django.utils import timezone
from rest_framework import mixins, status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response


class ImmutableEventViewSet(
    mixins.CreateModelMixin,
    mixins.RetrieveModelMixin,
    mixins.ListModelMixin,
    viewsets.GenericViewSet,
):
    """
    Insert-only ViewSet для событий.
    PUT/PATCH/DELETE → 405 Method Not Allowed.
    Коррекция и отмена — через POST /correct/ и POST /cancel/.
    """

    @staticmethod
    def _ensure_correctable(original):
        """
        Корректировать/отменять можно только действующее «первичное» событие:
        повторная коррекция уже заменённой записи порождает ветвление цепочки,
        а отмена события-отмены ломает пересчёт состояния.
        """
        if not original.is_effective:
            raise ValidationError({"detail": "Событие уже скорректировано или отменено."})
        if original.cancels_id:
            raise ValidationError({"detail": "Событие-отмену нельзя корректировать или отменять."})

    @action(detail=True, methods=["post"])
    @transaction.atomic
    def correct(self, request, pk=None):
        """Создать корректирующее событие."""
        original = self.get_object()
        self._ensure_correctable(original)
        data = request.data.copy()
        data["correction_of"] = str(original.pk)
        data.setdefault("animal", str(original.animal_id))
        data.setdefault("event_date", str(original.event_date))

        serializer = self.get_serializer(data=data)
        serializer.is_valid(raise_exception=True)
        correction = serializer.save(
            recorded_by=request.user,
            tenant=request.user.tenant,
            corrected_by=request.user,
            corrected_at=timezone.now(),
        )

        from apps.core.services import EffectiveStateService, mark_corrected
        mark_corrected(original, correction)
        EffectiveStateService.recalculate_animal(original.animal)

        return Response(
            self.get_serializer(correction).data,
            status=status.HTTP_201_CREATED,
        )

    @action(detail=True, methods=["post"])
    @transaction.atomic
    def cancel(self, request, pk=None):
        """Отменить событие."""
        original = self.get_object()
        self._ensure_correctable(original)
        data = request.data.copy()
        data["cancels"] = str(original.pk)
        data.setdefault("animal", str(original.animal_id))
        data.setdefault("event_date", str(original.event_date))
        data.setdefault("reason_code", request.data.get("reason_code", "operator_cancel"))
        data.setdefault("correction_note", request.data.get("correction_note", ""))

        # Копируем обязательные поля из оригинала
        for field_name, value in self._get_cancel_defaults(original).items():
            data.setdefault(field_name, value)

        serializer = self.get_serializer(data=data)
        serializer.is_valid(raise_exception=True)
        cancel_event = serializer.save(
            recorded_by=request.user,
            tenant=request.user.tenant,
            corrected_by=request.user,
            corrected_at=timezone.now(),
        )

        from apps.core.services import EffectiveStateService, mark_cancelled
        mark_cancelled(original, cancel_event)
        EffectiveStateService.recalculate_animal(original.animal)

        return Response(
            self.get_serializer(cancel_event).data,
            status=status.HTTP_201_CREATED,
        )

    def _get_cancel_defaults(self, original):
        """Override в дочерних ViewSets для специфичных полей."""
        return {}
