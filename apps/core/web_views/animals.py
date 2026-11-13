"""Животные: список, карточка, создание и правка, вложения, идентификаторы."""

import structlog
from django.contrib import messages
from django.db.models import Q
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.translation import gettext

from apps.accounts.decorators import permission_required
from apps.accounts.services import get_client_ip, log_action
from apps.events.models import TransferRecord, WeighingRecord

from ..forms import AnimalForm
from ..models import Animal, Breed, HousingGroup, Species

logger = structlog.get_logger(__name__)


# ---------------------------------------------------------------------------
# Animal CRUD
# ---------------------------------------------------------------------------

@permission_required("animal:read")
def animal_list(request):
    tenant = request.user.tenant
    if not tenant:
        return render(request, "core/animal_list.html", {"animals": []})

    qs = Animal.objects.filter(tenant=tenant).select_related("species", "breed", "current_group")

    # Filters
    species_id = request.GET.get("species")
    if species_id:
        qs = qs.filter(species_id=species_id)
    status = request.GET.get("status")
    if status:
        qs = qs.filter(status=status)
    group_id = request.GET.get("group")
    if group_id:
        qs = qs.filter(current_group_id=group_id)
    q = request.GET.get("q")
    if q:
        qs = qs.filter(
            Q(inventory_number__icontains=q) |
            Q(name__icontains=q) |
            Q(rfid_tag__icontains=q)
        )

    qs = qs.order_by("-created_at")

    # Simple pagination
    from django.core.paginator import Paginator
    paginator = Paginator(qs, 50)
    page_obj = paginator.get_page(request.GET.get("page"))

    return render(request, "core/animal_list.html", {
        "animals": page_obj,
        "page_obj": page_obj,
        "species_list": Species.objects.all(),
        "groups_list": HousingGroup.objects.filter(tenant=tenant),
    })


@permission_required("animal:read")
def animal_detail(request, pk):
    tenant = request.user.tenant
    animal = get_object_or_404(
        Animal.objects.select_related("species", "breed", "current_group", "mother", "father"),
        pk=pk, tenant=tenant,
    )

    # только действующие записи, как у перемещений (A-23); история — в карточке события
    weighings = WeighingRecord.objects.filter(
        animal=animal, is_effective=True,
    ).select_related("recorded_by").order_by("-event_date")[:20]

    transfers = TransferRecord.objects.filter(
        animal=animal, is_effective=True,
    ).select_related("from_group", "to_group", "recorded_by").order_by("-event_date")[:20]

    # AnimalIdentifier — все идентификаторы (RFID, ушная бирка, УИН Хорриот, QR)
    identifiers = animal.identifiers.all().order_by(
        "-is_primary", "-is_active", "-applied_at",
    )

    # Attachments — файлы, привязанные к животному
    from ..models import Attachment
    attachments = Attachment.objects.filter(animal=animal).select_related(
        "uploaded_by",
    ).order_by("-created_at")

    # VeterinaryAction — последние ветеринарные действия
    from apps.veterinary.models import VeterinaryAction, VetSchedule
    vet_actions = VeterinaryAction.objects.filter(
        animal=animal, is_effective=True,
    ).select_related("drug", "recorded_by").order_by("-event_date")[:20]
    upcoming_schedules = VetSchedule.objects.filter(
        animal=animal, status__in=[VetSchedule.Status.PLANNED, VetSchedule.Status.OVERDUE],
        scheduled_date__gte=timezone.localdate(),
    ).select_related("drug").order_by("scheduled_date")[:10]

    # Group history (timeline перемещений)
    from ..models import AnimalGroupHistory
    group_history = AnimalGroupHistory.objects.filter(animal=animal).select_related(
        "from_group", "to_group", "moved_by",
    ).order_by("-moved_at")[:20]

    # Последняя синхронизация с Хорриот
    from apps.integration.models import SyncLog
    herriot_sync = SyncLog.objects.filter(
        tenant=tenant, system="herriot", entity_id=animal.id,
    ).order_by("-created_at").first()

    return render(request, "core/animal_detail.html", {
        "animal": animal,
        "weighings": weighings,
        "transfers": transfers,
        "identifiers": identifiers,
        "attachments": attachments,
        "vet_actions": vet_actions,
        "upcoming_schedules": upcoming_schedules,
        "group_history": group_history,
        "herriot_sync": herriot_sync,
    })


@permission_required("attachment:write")
def attachment_upload(request, animal_pk):
    """Загрузка файла к карточке животного."""
    tenant = request.user.tenant
    animal = get_object_or_404(Animal, pk=animal_pk, tenant=tenant)

    if request.method == "POST":
        from django.core.exceptions import ValidationError as DjangoValidationError

        from ..forms import AttachmentForm
        from ..models import Attachment

        # Связи задаются до проверки: Attachment.clean() требует ровно одну сущность
        form = AttachmentForm(request.POST, request.FILES,
                              instance=Attachment(animal=animal, uploaded_by=request.user, tenant=tenant))
        if not form.is_valid():
            for field, errs in form.errors.items():
                for err in errs:
                    messages.error(request, f"{form.fields[field].label if field in form.fields else field}: {err}")
            return redirect("animal_detail", pk=animal.pk)
        attachment = form.save(commit=False)
        try:
            attachment.full_clean()
            attachment.save()
            log_action(
                user=request.user, action="attachment_uploaded",
                object_type="Attachment", object_id=attachment.id,
                ip_address=get_client_ip(request),
            )
            messages.success(request, gettext("Файл загружен."))
        except DjangoValidationError as exc:
            errors = exc.message_dict if hasattr(exc, "message_dict") else {"file": exc.messages}
            for field, errs in errors.items():
                for err in errs if isinstance(errs, list) else [errs]:
                    messages.error(request, f"{field}: {err}")

    return redirect("animal_detail", pk=animal.pk)


@permission_required("attachment:write")
def attachment_delete(request, pk):
    """Удаление вложения (только владелец tenant)."""
    from ..models import Attachment

    tenant = request.user.tenant
    attachment = get_object_or_404(Attachment, pk=pk, tenant=tenant)
    animal_pk = attachment.animal_id
    if request.method == "POST":
        attachment.delete()
        log_action(
            user=request.user, action="attachment_deleted",
            object_type="Attachment", object_id=pk,
            ip_address=get_client_ip(request),
        )
        messages.success(request, gettext("Файл удалён."))
    if animal_pk:
        return redirect("animal_detail", pk=animal_pk)
    return redirect("animal_list")


@permission_required("identifier:write")
def identifier_create(request, animal_pk):
    """Добавление идентификатора (бирка, RFID, УИН, QR) к животному."""
    from django.core.exceptions import ValidationError as DjangoValidationError

    from ..forms import AnimalIdentifierForm

    tenant = request.user.tenant
    animal = get_object_or_404(Animal, pk=animal_pk, tenant=tenant)

    if request.method == "POST":
        from ..models import AnimalIdentifier

        form = AnimalIdentifierForm(request.POST, instance=AnimalIdentifier(animal=animal, tenant=tenant))
        if not form.is_valid():
            for field, errs in form.errors.items():
                label = form.fields[field].label if field in form.fields else field
                for err in errs:
                    messages.error(request, f"{label}: {err}")
            return redirect("animal_detail", pk=animal.pk)
        identifier = form.save(commit=False)
        identifier.applied_at = form.cleaned_data["applied_at"] or timezone.localdate()
        try:
            identifier.full_clean()
            identifier.save()  # правило «один основной» — в AnimalIdentifier.save()
            log_action(
                user=request.user, action="identifier_created",
                object_type="AnimalIdentifier", object_id=identifier.id,
                ip_address=get_client_ip(request),
            )
            messages.success(request, gettext("Идентификатор добавлен."))
        except DjangoValidationError as exc:
            errors = exc.message_dict if hasattr(exc, "message_dict") else {"_": exc.messages}
            for field, errs in errors.items():
                for err in errs if isinstance(errs, list) else [errs]:
                    messages.error(request, f"{field}: {err}")

    return redirect("animal_detail", pk=animal.pk)


@permission_required("identifier:write")
def identifier_deactivate(request, pk):
    """Снять идентификатор (is_active=False, removed_at=сегодня)."""

    from ..models import AnimalIdentifier

    tenant = request.user.tenant
    identifier = get_object_or_404(AnimalIdentifier, pk=pk, tenant=tenant)
    if request.method == "POST":
        identifier.is_active = False
        identifier.is_primary = False
        identifier.removed_at = timezone.localdate()
        identifier.save(update_fields=["is_active", "is_primary", "removed_at"])
        log_action(
            user=request.user, action="identifier_deactivated",
            object_type="AnimalIdentifier", object_id=identifier.id,
            ip_address=get_client_ip(request),
        )
        messages.success(request, gettext("Идентификатор снят."))
    return redirect("animal_detail", pk=identifier.animal_id)


@permission_required("animal:write")
def animal_create(request):
    tenant = request.user.tenant
    if request.method == "POST":
        form = AnimalForm(request.POST, request.FILES, tenant=tenant)
        if form.is_valid():
            animal = form.save(commit=False)
            animal.tenant = tenant
            animal.save()
            log_action(
                user=request.user, action="animal_created",
                object_type="Animal", object_id=animal.id,
                ip_address=get_client_ip(request),
            )
            messages.success(request, gettext('Животное {animal} создано.').format(animal=animal))
            return redirect("animal_detail", pk=animal.pk)
    else:
        form = AnimalForm(tenant=tenant)

    return render(request, "core/animal_form.html", {
        "form": form,
        "species_list": Species.objects.all(),
        "breeds_list": Breed.objects.select_related("species").all(),
        "groups_list": HousingGroup.objects.filter(tenant=tenant) if tenant else [],
    })


@permission_required("animal:write")
def animal_edit(request, pk):
    tenant = request.user.tenant
    animal = get_object_or_404(Animal, pk=pk, tenant=tenant)

    if request.method == "POST":
        form = AnimalForm(request.POST, request.FILES, instance=animal, tenant=tenant)
        if form.is_valid():
            form.save()
            log_action(
                user=request.user, action="animal_updated",
                object_type="Animal", object_id=animal.id,
                ip_address=get_client_ip(request),
            )
            messages.success(request, gettext('Животное {animal} обновлено.').format(animal=animal))
            return redirect("animal_detail", pk=animal.pk)
    else:
        form = AnimalForm(instance=animal, tenant=tenant)

    return render(request, "core/animal_form.html", {
        "form": form,
        "is_edit": True,
        "animal": animal,
        "species_list": Species.objects.all(),
        "breeds_list": Breed.objects.select_related("species").all(),
        "groups_list": HousingGroup.objects.filter(tenant=tenant) if tenant else [],
    })


@permission_required("animal:read")
def animal_autocomplete(request):
    """
    Подсказки для выбора животного в формах: до 20 активных животных
    хозяйства по инв. номеру, кличке или RFID (P-M11). Индексы — pg_trgm.
    """
    q = (request.GET.get("q") or "").strip()
    tenant = request.user.tenant
    if len(q) < 2 or tenant is None:
        return JsonResponse({"results": []})
    animals = (
        Animal.objects.filter(tenant=tenant, status=Animal.Status.ACTIVE)
        .filter(Q(inventory_number__icontains=q) | Q(name__icontains=q) | Q(rfid_tag__icontains=q))
        .select_related("species").order_by("inventory_number")[:20]
    )
    return JsonResponse({"results": [
        {"id": str(a.id), "label": f"{a.inventory_number} — {a.name or a.species.name}"} for a in animals
    ]})
