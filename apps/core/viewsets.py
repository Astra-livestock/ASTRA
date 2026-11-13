"""
Базовый ViewSet для неизменяемых событий учёта (ARCHITECTURE §3.2, BaseEvent).

Только create + read. Коррекция и отмена — ИСКЛЮЧИТЕЛЬНО через actions
POST /{id}/correct/ и POST /{id}/cancel/: поля correction_of/cancels в
сериализаторах только для чтения. Так у цепочки событий один путь записи
с едиными проверками (хозяйство, «действующее», атомарность, аудит).
"""
from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext
from rest_framework import mixins, status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response

from apps.accounts.services import get_client_ip, log_action


class ImmutableEventViewSet(
    mixins.CreateModelMixin,
    mixins.RetrieveModelMixin,
    mixins.ListModelMixin,
    viewsets.GenericViewSet,
):
    """
    Insert-only ViewSet для событий.
    PUT/PATCH/DELETE → 405 Method Not Allowed.

    Дочерний класс задаёт:
      * ``_post_create(event)`` — пересчёт состояния после нового события;
      * ``_get_cancel_defaults(original)`` — обязательные поля отмены,
        которые копируются из исходного события;
      * ``audit_object_type`` — имя для аудит-лога.
    """

    audit_object_type = ""

    @staticmethod
    def _lock(original):
        """
        Заблокировать исходное событие до конца транзакции: два параллельных
        /correct/ (или /cancel/) иначе оба проходят проверку is_effective и
        ветвят цепочку (.full-review T-M4). Второй запрос ждёт первый и
        получает 400 «уже скорректировано».
        """
        return type(original).objects.select_for_update().get(pk=original.pk)

    @staticmethod
    def _ensure_correctable(original):
        """
        Корректировать/отменять можно только действующее «первичное» событие:
        повторная коррекция уже заменённой записи порождает ветвление цепочки,
        а отмена события-отмены ломает пересчёт состояния.
        """
        if original.cancels_id:
            raise ValidationError({"detail": gettext("Событие-отмену нельзя корректировать или отменять.")})
        if not original.is_effective:
            raise ValidationError({"detail": gettext("Событие уже скорректировано или отменено.")})

    def _audit(self, action_name, event, **metadata):
        log_action(
            user=self.request.user,
            action=action_name,
            object_type=self.audit_object_type or type(event).__name__,
            object_id=event.id,
            ip_address=get_client_ip(self.request),
            user_agent=self.request.META.get("HTTP_USER_AGENT", ""),
            metadata={k: str(v) for k, v in metadata.items()},
        )

    # Поля исходного события, которые НЕ наследуются коррекцией/отменой
    _NOT_INHERITED = frozenset({
        "id", "correction_of", "cancels", "reason_code", "correction_note",
        "superseded_by", "corrected_by", "corrected_at",
    })

    def _chain_payload(self, original, extra_defaults=None):
        """
        Данные нового события цепочки: значения исходного события, поверх —
        то, что прислал клиент. Коррекция = «исходное с изменениями», поэтому
        клиенту достаточно передать изменённые поля и reason_code.
        """
        serializer = self.get_serializer(original)
        data = {
            name: value
            for name, value in serializer.data.items()
            if name in serializer.fields
            and not serializer.fields[name].read_only
            and name not in self._NOT_INHERITED
            and value is not None
        }
        data.update(extra_defaults or {})
        data.update({k: v for k, v in self.request.data.items() if k not in ("correction_of", "cancels")})
        return data

    @action(detail=True, methods=["post"])
    @transaction.atomic
    def correct(self, request, pk=None):
        """Создать корректирующее событие (исправление ошибки в исходном)."""
        # get_object(): queryset ограничен хозяйством → чужой UUID = 404
        original = self._lock(self.get_object())
        self._ensure_correctable(original)

        payload = self._chain_payload(original)
        if str(payload.get("animal")) != str(original.animal_id):
            # коррекция исправляет данные события, а не переносит его на другое
            # животное (иначе состояние исходного животного не пересчитывалось — A-11)
            raise ValidationError({"animal": gettext("Коррекция не может менять животное. Отмените событие и создайте новое.")})
        serializer = self.get_serializer(data=payload)
        serializer.is_valid(raise_exception=True)
        correction = serializer.save(
            correction_of=original,
            recorded_by=request.user,
            tenant=request.user.tenant,
            corrected_by=request.user,
            corrected_at=timezone.now(),
        )

        from apps.core.services import mark_corrected
        mark_corrected(original, correction)
        self._post_create(correction)
        self._audit("event_corrected", correction, original=original.pk)

        return Response(self.get_serializer(correction).data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=["post"])
    @transaction.atomic
    def cancel(self, request, pk=None):
        """Отменить событие. Достаточно reason_code (и, по желанию, correction_note)."""
        original = self._lock(self.get_object())
        self._ensure_correctable(original)

        data = self._chain_payload(original, self._get_cancel_defaults(original))
        data.setdefault("reason_code", "operator_cancel")
        data.setdefault("correction_note", "")

        serializer = self.get_serializer(data=data)
        serializer.is_valid(raise_exception=True)
        # Событие-отмена — служебная запись, а не измерение/факт: она сразу
        # «недействующая», поэтому не попадает ни в аналитику, ни в списки
        # действующих событий, ни в пересчёт состояния (.full-review Q-H1).
        cancel_event = serializer.save(
            is_effective=False,
            cancels=original,
            recorded_by=request.user,
            tenant=request.user.tenant,
            corrected_by=request.user,
            corrected_at=timezone.now(),
        )

        from apps.core.models import AnimalGroupHistory
        from apps.core.services import EffectiveStateService, mark_cancelled

        group_before = original.animal.current_group_id
        mark_cancelled(original, cancel_event)
        EffectiveStateService.recalculate_animal(original.animal)
        if original.animal.current_group_id and original.animal.current_group_id != group_before:
            # отмена перемещения вернула животное в прежнюю группу — фиксируем в истории
            AnimalGroupHistory.objects.create(
                animal=original.animal, from_group_id=group_before,
                to_group_id=original.animal.current_group_id,
                moved_by=request.user, tenant=request.user.tenant,
            )
        self._audit("event_cancelled", cancel_event, original=original.pk)

        return Response(self.get_serializer(cancel_event).data, status=status.HTTP_201_CREATED)

    def _post_create(self, event):
        """Пересчёт актуального состояния животного после нового события."""
        if event.is_effective:
            from apps.core.services import EffectiveStateService
            EffectiveStateService.recalculate_animal(event.animal)

    def _get_cancel_defaults(self, original):
        """Override в дочерних ViewSets для специфичных обязательных полей."""
        return {}
