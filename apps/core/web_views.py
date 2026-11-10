"""
Web views для Bootstrap UI (Phase 1).
Серверный рендеринг — не DRF, а обычные Django views.
"""

import csv
import io
import uuid
from datetime import date

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.cache import cache
from django.db.models import Count, Q
from django.http import HttpResponse, HttpResponseForbidden, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render

from apps.accounts.decorators import permission_required
from apps.accounts.services import get_client_ip, log_action
from apps.events.models import TransferRecord, WeighingRecord

from .forms import AnimalForm, BreedForm, HousingGroupForm
from .models import Animal, Breed, HousingGroup, Location, Species
from .services import EffectiveStateService

# ---------------------------------------------------------------------------
# Dashboard
# ---------------------------------------------------------------------------

@login_required
def dashboard(request):
    """Главная страница. Роли без доступа к поголовью (support) — на свой раздел."""
    from apps.accounts.permissions import user_has_permission

    if not user_has_permission(request.user, "animal:read"):
        if user_has_permission(request.user, "sync:read"):
            return redirect("outbox_list")
        return HttpResponseForbidden("Недостаточно прав для данной операции.")
    tenant = request.user.tenant
    if not tenant:
        return render(request, "dashboard.html", {"stats": {}, "tenant": None})

    animals = Animal.objects.filter(tenant=tenant)
    today = date.today()
    role = request.user.role

    stats = {
        "total_animals": animals.count(),
        "active_animals": animals.filter(status="active").count(),
        "groups_count": HousingGroup.objects.filter(tenant=tenant).count(),
        "events_today": WeighingRecord.objects.filter(
            tenant=tenant, event_date=today, is_effective=True,
        ).count() + TransferRecord.objects.filter(
            tenant=tenant, event_date=today, is_effective=True,
        ).count(),
    }

    species_stats = (
        animals.filter(status="active")
        .values("species__name")
        .annotate(count=Count("id"))
        .order_by("-count")
    )

    context = {
        "tenant": tenant,
        "stats": stats,
        "species_stats": species_stats,
        "recent_events": [],
        "user_role": role,
    }

    # --- Vet-specific data ---
    if role in ("vet", "admin"):
        from apps.veterinary.models import VeterinaryAction, VetSchedule

        context["upcoming_schedules"] = (
            VetSchedule.objects.filter(tenant=tenant, status__in=["planned", "overdue"])
            .select_related("animal__species", "housing_group", "drug")
            .order_by("scheduled_date")[:10]
        )
        context["quarantine_animals"] = animals.filter(
            status__in=["quarantine", "sick"]
        ).select_related("species", "current_group")[:10]
        context["recent_vet_actions"] = (
            VeterinaryAction.objects.filter(tenant=tenant, is_effective=True)
            .select_related("animal__species", "drug", "recorded_by")
            .order_by("-event_date")[:5]
        )

    # --- Zootech-specific data ---
    if role in ("zootech", "admin"):
        context["recent_weighings"] = (
            WeighingRecord.objects.filter(tenant=tenant, is_effective=True)
            .select_related("animal__species", "recorded_by")
            .order_by("-event_date")[:10]
        )
        context["recent_transfers"] = (
            TransferRecord.objects.filter(tenant=tenant, is_effective=True)
            .select_related("animal__species", "from_group", "to_group")
            .order_by("-event_date")[:5]
        )

    # --- Notifications for all ---
    from apps.notifications.models import Notification

    context["unread_notifications"] = (
        Notification.objects.filter(user=request.user, is_read=False, tenant=tenant)
        .order_by("-created_at")[:5]
    )

    return render(request, "dashboard.html", context)


# ---------------------------------------------------------------------------
# PWA — мобильный QR/RFID-сканер
# ---------------------------------------------------------------------------

@permission_required("scan:read")
def pwa_scan(request):
    """
    Мобильный сканер идентификаторов (PWA).
    Использует html5-qrcode + камеру устройства, ищет животное
    через GET /m/lookup/?value=… и редиректит на карточку.
    """
    return render(request, "pwa/scan.html")


@permission_required("scan:read")
def pwa_lookup(request):
    """
    Web-аналог /api/animals/by-identifier/ для PWA-сканера.
    Работает на сессионной аутентификации (DRF использует JWT,
    что неудобно из browser-PWA — здесь session+CSRF проще).

    GET /m/lookup/?value=XXX[&type=ear_tag] → JSON.
    """
    from .models import AnimalIdentifier

    tenant = request.user.tenant
    if not tenant:
        return JsonResponse(
            {"detail": "Пользователь не привязан к хозяйству."},
            status=403,
        )

    value = (request.GET.get("value") or "").strip()
    if not value:
        return JsonResponse({"detail": "Параметр 'value' обязателен."}, status=400)

    qs = AnimalIdentifier.objects.filter(
        tenant=tenant, value=value, is_active=True,
    ).select_related("animal__species", "animal__breed", "animal__current_group")

    identifier_type = request.GET.get("type")
    if identifier_type:
        qs = qs.filter(identifier_type=identifier_type)

    identifier = qs.order_by("-is_primary", "-applied_at").first()
    if identifier is None:
        # Fallback: legacy rfid_tag на самом Animal.
        animal = Animal.objects.filter(tenant=tenant, rfid_tag=value).first()
        if animal is None:
            return JsonResponse(
                {"detail": "Животное с таким идентификатором не найдено."},
                status=404,
            )
        return JsonResponse({
            "found": True,
            "animal": {
                "id": str(animal.id),
                "inventory_number": animal.inventory_number,
                "name": animal.name or "",
                "species": animal.species.name,
                "breed": animal.breed.name,
                "status": animal.get_status_display(),
                "current_group": animal.current_group.name if animal.current_group else None,
                "url": f"/animals/{animal.id}/",
            },
            "identifier": {"type": "rfid_legacy", "value": value},
        })

    animal = identifier.animal
    return JsonResponse({
        "found": True,
        "animal": {
            "id": str(animal.id),
            "inventory_number": animal.inventory_number,
            "name": animal.name or "",
            "species": animal.species.name,
            "breed": animal.breed.name,
            "status": animal.get_status_display(),
            "current_group": animal.current_group.name if animal.current_group else None,
            "url": f"/animals/{animal.id}/",
        },
        "identifier": {
            "id": str(identifier.id),
            "type": identifier.identifier_type,
            "type_display": identifier.get_identifier_type_display(),
            "value": identifier.value,
            "is_primary": identifier.is_primary,
        },
    })


def pwa_service_worker(request):
    """
    Отдаёт service-worker.js с правильным Content-Type и Service-Worker-Allowed.
    Регистрация под /sw.js нужна, чтобы scope=/m/ работал
    (иначе SW из /static/ имеет scope только /static/).
    """
    from django.conf import settings as dj_settings
    from django.http import FileResponse

    sw_path = dj_settings.BASE_DIR / "static" / "pwa" / "service-worker.js"
    response = FileResponse(open(sw_path, "rb"), content_type="application/javascript")
    response["Service-Worker-Allowed"] = "/"
    response["Cache-Control"] = "no-cache"
    return response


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

    weighings = WeighingRecord.objects.filter(
        animal=animal,
    ).select_related("recorded_by").order_by("-event_date")[:20]

    transfers = TransferRecord.objects.filter(
        animal=animal, is_effective=True,
    ).select_related("from_group", "to_group", "recorded_by").order_by("-event_date")[:20]

    # AnimalIdentifier — все идентификаторы (RFID, ушная бирка, УИН Хорриот, QR)
    identifiers = animal.identifiers.all().order_by(
        "-is_primary", "-is_active", "-applied_at",
    )

    # Attachments — файлы, привязанные к животному
    from .models import Attachment
    attachments = Attachment.objects.filter(animal=animal).select_related(
        "uploaded_by",
    ).order_by("-created_at")

    # VeterinaryAction — последние ветеринарные действия
    vet_actions = []
    upcoming_schedules = []
    try:
        from datetime import date

        from apps.veterinary.models import VeterinaryAction, VetSchedule
        vet_actions = VeterinaryAction.objects.filter(
            animal=animal, is_effective=True,
        ).select_related("drug", "recorded_by").order_by("-event_date")[:20]
        upcoming_schedules = VetSchedule.objects.filter(
            animal=animal, status__in=["planned", "overdue"],
            scheduled_date__gte=date.today(),
        ).select_related("drug").order_by("scheduled_date")[:10]
    except Exception:
        pass

    # Group history (timeline перемещений)
    from .models import AnimalGroupHistory
    group_history = AnimalGroupHistory.objects.filter(animal=animal).select_related(
        "from_group", "to_group", "moved_by",
    ).order_by("-moved_at")[:20]

    # Последняя синхронизация с Хорриот
    herriot_sync = None
    try:
        from apps.integration.models import SyncLog
        herriot_sync = SyncLog.objects.filter(
            tenant=tenant, system="herriot", entity_id=animal.id,
        ).order_by("-created_at").first()
    except Exception:
        pass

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

    if request.method == "POST" and request.FILES.get("file"):
        from django.core.exceptions import ValidationError as DjangoValidationError

        from .models import Attachment

        attachment = Attachment(
            animal=animal,
            file=request.FILES["file"],
            description=request.POST.get("description", "")[:255],
            uploaded_by=request.user,
            tenant=tenant,
        )
        try:
            attachment.full_clean()
            attachment.save()
            log_action(
                user=request.user, action="attachment_uploaded",
                object_type="Attachment", object_id=attachment.id,
                ip_address=get_client_ip(request),
            )
            messages.success(request, "Файл загружен.")
        except DjangoValidationError as exc:
            errors = exc.message_dict if hasattr(exc, "message_dict") else {"file": exc.messages}
            for field, errs in errors.items():
                for err in errs if isinstance(errs, list) else [errs]:
                    messages.error(request, f"{field}: {err}")

    return redirect("animal_detail", pk=animal.pk)


@permission_required("attachment:write")
def attachment_delete(request, pk):
    """Удаление вложения (только владелец tenant)."""
    from .models import Attachment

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
        messages.success(request, "Файл удалён.")
    if animal_pk:
        return redirect("animal_detail", pk=animal_pk)
    return redirect("animal_list")


@permission_required("identifier:write")
def identifier_create(request, animal_pk):
    """Добавление идентификатора (бирка, RFID, УИН, QR) к животному."""
    from datetime import date as _date

    from django.core.exceptions import ValidationError as DjangoValidationError

    from .models import AnimalIdentifier

    tenant = request.user.tenant
    animal = get_object_or_404(Animal, pk=animal_pk, tenant=tenant)

    if request.method == "POST":
        identifier_type = request.POST.get("identifier_type", "").strip()
        value = request.POST.get("value", "").strip()
        location_on_body = request.POST.get("location_on_body", "")[:50]
        is_primary = request.POST.get("is_primary") == "on"
        applied_at_raw = request.POST.get("applied_at", "")

        if not identifier_type or not value:
            messages.error(request, "Тип и значение идентификатора обязательны.")
            return redirect("animal_detail", pk=animal.pk)

        try:
            applied_at = _date.fromisoformat(applied_at_raw) if applied_at_raw else _date.today()
        except ValueError:
            messages.error(request, "Некорректная дата установки.")
            return redirect("animal_detail", pk=animal.pk)

        identifier = AnimalIdentifier(
            animal=animal,
            identifier_type=identifier_type,
            value=value,
            is_primary=is_primary,
            applied_at=applied_at,
            location_on_body=location_on_body,
            tenant=tenant,
        )
        try:
            identifier.full_clean()
            # Если новый primary — снимаем флаг с остальных
            if is_primary:
                AnimalIdentifier.objects.filter(
                    animal=animal, is_primary=True,
                ).update(is_primary=False)
            identifier.save()
            log_action(
                user=request.user, action="identifier_created",
                object_type="AnimalIdentifier", object_id=identifier.id,
                ip_address=get_client_ip(request),
            )
            messages.success(request, "Идентификатор добавлен.")
        except DjangoValidationError as exc:
            errors = exc.message_dict if hasattr(exc, "message_dict") else {"_": exc.messages}
            for field, errs in errors.items():
                for err in errs if isinstance(errs, list) else [errs]:
                    messages.error(request, f"{field}: {err}")

    return redirect("animal_detail", pk=animal.pk)


@permission_required("identifier:write")
def identifier_deactivate(request, pk):
    """Снять идентификатор (is_active=False, removed_at=сегодня)."""
    from datetime import date as _date

    from .models import AnimalIdentifier

    tenant = request.user.tenant
    identifier = get_object_or_404(AnimalIdentifier, pk=pk, tenant=tenant)
    if request.method == "POST":
        identifier.is_active = False
        identifier.is_primary = False
        identifier.removed_at = _date.today()
        identifier.save(update_fields=["is_active", "is_primary", "removed_at"])
        log_action(
            user=request.user, action="identifier_deactivated",
            object_type="AnimalIdentifier", object_id=identifier.id,
            ip_address=get_client_ip(request),
        )
        messages.success(request, "Идентификатор снят.")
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
            messages.success(request, f"Животное {animal} создано.")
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
            messages.success(request, f"Животное {animal} обновлено.")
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


# ---------------------------------------------------------------------------
# Groups
# ---------------------------------------------------------------------------

@permission_required("animal:read")
def group_list(request):
    tenant = request.user.tenant
    groups = (
        HousingGroup.objects.filter(tenant=tenant)
        .select_related("location", "species")
        .annotate(animal_count=Count("animals"))
    ) if tenant else []

    return render(request, "core/group_list.html", {"groups": groups})


@permission_required("animal:write")
def group_create(request):
    tenant = request.user.tenant
    if request.method == "POST":
        form = HousingGroupForm(request.POST, tenant=tenant)
        if form.is_valid():
            group = form.save(commit=False)
            group.tenant = tenant
            group.save()
            messages.success(request, f"Группа «{group.name}» создана.")
            return redirect("group_list")
    else:
        form = HousingGroupForm(tenant=tenant)

    return render(request, "core/group_form.html", {
        "form": form,
        "locations": Location.objects.filter(tenant=tenant) if tenant else [],
        "species_list": Species.objects.all(),
    })


# ---------------------------------------------------------------------------
# Breeds
# ---------------------------------------------------------------------------

@permission_required("breed:read")
def breed_list(request):
    breeds = Breed.objects.select_related("species").annotate(
        animal_count=Count("animals"),
    ).order_by("species__name", "name")

    return render(request, "core/breed_list.html", {"breeds": breeds})


@permission_required("breed:write")
def breed_create(request):
    if request.method == "POST":
        form = BreedForm(request.POST)
        if form.is_valid():
            form.save()
            messages.success(request, f"Порода «{form.instance.name}» добавлена.")
            return redirect("breed_list")
    else:
        form = BreedForm()

    return render(request, "core/breed_form.html", {
        "form": form,
        "species_list": Species.objects.all(),
    })


# ---------------------------------------------------------------------------
# Weighings (web)
# ---------------------------------------------------------------------------

@permission_required("weighing:read")
def weighing_list(request):
    tenant = request.user.tenant
    weighings = (
        WeighingRecord.objects.filter(tenant=tenant)
        .select_related("animal__species", "recorded_by")
        .order_by("-event_date")[:100]
    ) if tenant else []

    return render(request, "events/weighing_list.html", {"weighings": weighings})


@permission_required("weighing:write")
def weighing_create(request):
    tenant = request.user.tenant

    if request.method == "POST":
        from apps.events.forms import WeighingForm
        form = WeighingForm(request.POST, tenant=tenant)
        if form.is_valid():
            w = form.save(commit=False)
            w.tenant = tenant
            w.recorded_by = request.user
            w.save()
            EffectiveStateService.recalculate_animal(w.animal)
            messages.success(request, f"Взвешивание записано: {w.animal} — {w.weight} кг")
            return redirect("weighing_list")
    else:
        from apps.events.forms import WeighingForm
        form = WeighingForm(tenant=tenant)

    return render(request, "events/weighing_form.html", {
        "form": form,
        "animals": Animal.objects.filter(tenant=tenant, status="active").select_related("species") if tenant else [],
        "selected_animal": request.GET.get("animal", ""),
        "today": date.today().isoformat(),
    })


# ---------------------------------------------------------------------------
# Transfers (web)
# ---------------------------------------------------------------------------

@permission_required("transfer:read")
def transfer_list(request):
    tenant = request.user.tenant
    transfers = (
        TransferRecord.objects.filter(tenant=tenant, is_effective=True)
        .select_related("animal__species", "from_group", "to_group", "recorded_by")
        .order_by("-event_date")[:100]
    ) if tenant else []

    return render(request, "events/transfer_list.html", {"transfers": transfers})


@permission_required("transfer:write")
def transfer_create(request):
    tenant = request.user.tenant

    if request.method == "POST":
        from apps.events.forms import TransferForm
        form = TransferForm(request.POST, tenant=tenant)
        if form.is_valid():
            t = form.save(commit=False)
            t.tenant = tenant
            t.recorded_by = request.user
            t.from_group = t.animal.current_group
            t.save()
            EffectiveStateService.recalculate_animal(t.animal)
            EffectiveStateService.ensure_group_history(t)
            messages.success(request, f"Перемещение записано: {t.animal} → {t.to_group}")
            return redirect("transfer_list")
    else:
        from apps.events.forms import TransferForm
        form = TransferForm(tenant=tenant)

    return render(request, "events/transfer_form.html", {
        "form": form,
        "animals": Animal.objects.filter(tenant=tenant, status="active").select_related("species") if tenant else [],
        "groups": HousingGroup.objects.filter(tenant=tenant) if tenant else [],
        "selected_animal": request.GET.get("animal", ""),
        "today": date.today().isoformat(),
    })


# ---------------------------------------------------------------------------
# Import Excel
# ---------------------------------------------------------------------------

@permission_required("import:excel")
def import_animals(request):
    """Загрузка Excel → Celery task → уведомление по готовности."""
    result = None
    task_key = None

    if request.method == "POST" and request.FILES.get("file"):
        import os

        from django.core.files.storage import default_storage

        uploaded = request.FILES["file"]
        suffix = os.path.splitext(uploaded.name)[1].lower()
        if suffix not in (".xlsx", ".xlsm"):
            messages.error(request, "Поддерживаются только файлы Excel (.xlsx).")
            return render(request, "core/import.html", {"result": None, "task_key": None})

        # Файл кладём в default_storage (MEDIA_ROOT или S3), а не в /tmp:
        # web и Celery worker в Docker — разные контейнеры, локальный /tmp
        # web-контейнера воркеру не виден. MEDIA — общий том / общее хранилище.
        storage_path = default_storage.save(f"imports/import_{uuid.uuid4().hex}{suffix}", uploaded)

        task_key = f"import_{uuid.uuid4().hex}"
        cache.set(task_key, {"status": "processing", "message": "Задача поставлена в очередь..."}, 3600)

        from .tasks import import_animals_task
        import_animals_task.delay(
            file_path=storage_path,
            user_id=str(request.user.id),
            tenant_id=str(request.user.tenant_id),
            task_key=task_key,
        )

    return render(request, "core/import.html", {"result": result, "task_key": task_key})


@permission_required("import:excel")
def import_status(request, task_key):
    """AJAX-эндпоинт для проверки статуса импорта."""
    data = cache.get(task_key)
    if data is None:
        return JsonResponse({"status": "unknown", "message": "Задача не найдена."})
    return JsonResponse(data)


# ---------------------------------------------------------------------------
# Export
# ---------------------------------------------------------------------------

@permission_required("report:export")
def export_animals(request):
    return render(request, "core/export.html", {
        "species_list": Species.objects.all(),
    })


@permission_required("report:export")
def export_animals_file(request):
    """Экспорт в CSV или XLSX."""
    tenant = request.user.tenant
    if not tenant:
        return HttpResponse("Нет хозяйства", status=400)

    fmt = request.GET.get("format", "xlsx")
    qs = Animal.objects.filter(tenant=tenant).select_related("species", "breed", "current_group")

    species_code = request.GET.get("species")
    if species_code:
        qs = qs.filter(species__code=species_code)
    status_filter = request.GET.get("status")
    if status_filter:
        qs = qs.filter(status=status_filter)

    headers = [
        "inventory_number", "name", "species", "breed", "sex",
        "date_of_birth", "status", "group", "last_weight", "rfid_tag",
    ]

    rows = []
    for a in qs:
        rows.append([
            a.inventory_number, a.name, a.species.name, a.breed.name,
            a.sex, str(a.date_of_birth), a.status,
            a.current_group.name if a.current_group else "",
            str(a.last_weight or ""), a.rfid_tag,
        ])

    if fmt == "csv":
        response = HttpResponse(content_type="text/csv; charset=utf-8")
        response["Content-Disposition"] = 'attachment; filename="animals.csv"'
        response.write("\ufeff")  # BOM for Excel
        writer = csv.writer(response)
        writer.writerow(headers)
        writer.writerows(rows)
        return response

    # XLSX
    try:
        import openpyxl
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Животные"
        ws.append(headers)
        for row in rows:
            ws.append(row)
        # Style header
        from openpyxl.styles import Font
        for cell in ws[1]:
            cell.font = Font(bold=True)

        response = HttpResponse(
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
        response["Content-Disposition"] = 'attachment; filename="animals.xlsx"'
        wb.save(response)
        return response
    except ImportError:
        # Fallback to CSV
        return redirect(f"{request.path}?format=csv&{request.GET.urlencode()}")


# ---------------------------------------------------------------------------
# СЕЛЭКС — обмен данными с системой племенного учёта (§D.8)
# Формат: CSV, кодировка Windows-1251, разделитель «;»
# ---------------------------------------------------------------------------

SELEKS_HEADERS = [
    "ИНВНОМЕР", "КЛИЧКА", "ВИД", "ПОРОДА", "ПОЛ",
    "ДАТА_РОЖДЕНИЯ", "СТАТУС", "ГРУППА", "МАССА_КГ",
    "RFID", "МАТЬ_ИНВНОМЕР", "ОТЕЦ_ИНВНОМЕР",
]

SELEKS_SEX_MAP = {"male": "БЫК", "female": "КОР"}
SELEKS_SEX_REVERSE = {"БЫК": "male", "КОР": "female", "ТЁЛКА": "female", "БЫЧОК": "male"}

SELEKS_STATUS_MAP = {
    "active": "АКТИВ", "quarantine": "КАРАНТИН", "sick": "БОЛЕН",
    "culled": "ВЫБР", "deceased": "ПОГИБ", "archived": "АРХИВ",
}
SELEKS_STATUS_REVERSE = {v: k for k, v in SELEKS_STATUS_MAP.items()}


@permission_required("report:export")
def export_seleks(request):
    """Экспорт в формат СЕЛЭКС (CSV, Windows-1251, ';')."""
    tenant = request.user.tenant
    if not tenant:
        return HttpResponse("Нет хозяйства", status=400)

    qs = Animal.objects.filter(tenant=tenant).select_related(
        "species", "breed", "current_group", "mother", "father",
    )
    species_code = request.GET.get("species")
    if species_code:
        qs = qs.filter(species__code=species_code)

    output = io.StringIO()
    writer = csv.writer(output, delimiter=";")
    writer.writerow(SELEKS_HEADERS)

    for a in qs:
        writer.writerow([
            a.inventory_number,
            a.name,
            a.species.name,
            a.breed.name,
            SELEKS_SEX_MAP.get(a.sex, a.sex),
            a.date_of_birth.strftime("%d.%m.%Y"),
            SELEKS_STATUS_MAP.get(a.status, a.status),
            a.current_group.name if a.current_group else "",
            str(a.last_weight or ""),
            a.rfid_tag,
            a.mother.inventory_number if a.mother else "",
            a.father.inventory_number if a.father else "",
        ])

    content = output.getvalue().encode("cp1251", errors="replace")
    response = HttpResponse(content, content_type="text/csv; charset=windows-1251")
    response["Content-Disposition"] = 'attachment; filename="seleks_export.csv"'
    return response


@permission_required("import:excel")
def import_seleks(request):
    """Импорт из формата СЕЛЭКС (CSV, Windows-1251, ';')."""
    result = None

    if request.method == "POST" and request.FILES.get("file"):
        result = _process_seleks_import(request.FILES["file"], request.user)

    return render(request, "core/import_seleks.html", {"result": result})


def _process_seleks_import(file, user):
    """Парсинг СЕЛЭКС CSV и создание записей Animal."""
    tenant = user.tenant
    if not tenant:
        return {"status": "danger", "message": "Нет привязки к хозяйству.", "errors": []}

    try:
        raw = file.read()
        # Пробуем Windows-1251, затем UTF-8
        try:
            text = raw.decode("cp1251")
        except UnicodeDecodeError:
            text = raw.decode("utf-8")
    except Exception as e:
        return {"status": "danger", "message": f"Ошибка чтения файла: {e}", "errors": []}

    reader = csv.reader(io.StringIO(text), delimiter=";")
    rows = list(reader)

    if len(rows) < 2:
        return {"status": "warning", "message": "Файл пуст или содержит только заголовок.", "errors": []}

    # Пропускаем заголовок
    data_rows = rows[1:]

    species_map = {s.name: s for s in Species.objects.all()}
    species_code_map = {s.code: s for s in Species.objects.all()}
    breed_cache = {}

    created = 0
    errors = []

    for i, row in enumerate(data_rows, start=2):
        if len(row) < 6:
            errors.append({"row": i, "error": "Недостаточно колонок (мин. 6)"})
            continue

        inv_num = row[0].strip()
        name = row[1].strip() if len(row) > 1 else ""
        species_name = row[2].strip() if len(row) > 2 else ""
        breed_name = row[3].strip() if len(row) > 3 else ""
        sex_raw = row[4].strip() if len(row) > 4 else ""
        dob_raw = row[5].strip() if len(row) > 5 else ""
        rfid_tag = row[9].strip() if len(row) > 9 else ""

        if not inv_num or not species_name or not sex_raw or not dob_raw:
            errors.append({"row": i, "error": "Пустые обязательные поля"})
            continue

        # Вид: по имени или коду
        species = species_map.get(species_name) or species_code_map.get(species_name)
        if not species:
            errors.append({"row": i, "error": f"Вид «{species_name}» не найден"})
            continue

        # Пол
        sex = SELEKS_SEX_REVERSE.get(sex_raw.upper())
        if not sex and sex_raw.lower() in ("male", "female"):
            sex = sex_raw.lower()
        if not sex:
            errors.append({"row": i, "error": f"Пол «{sex_raw}» не распознан"})
            continue

        # Порода
        if breed_name:
            breed_key = (species.id, breed_name)
            if breed_key not in breed_cache:
                breed, _ = Breed.objects.get_or_create(species=species, name=breed_name)
                breed_cache[breed_key] = breed
            breed = breed_cache[breed_key]
        else:
            errors.append({"row": i, "error": "Порода не указана"})
            continue

        # Дата (ДД.ММ.ГГГГ или YYYY-MM-DD)
        from datetime import datetime as dt
        dob = None
        for fmt in ("%d.%m.%Y", "%Y-%m-%d"):
            try:
                dob = dt.strptime(dob_raw, fmt).date()
                break
            except ValueError:
                continue
        if not dob:
            errors.append({"row": i, "error": f"Дата «{dob_raw}» — ожидается ДД.ММ.ГГГГ"})
            continue

        if Animal.objects.filter(tenant=tenant, inventory_number=inv_num).exists():
            errors.append({"row": i, "error": f"Номер «{inv_num}» уже существует"})
            continue

        Animal.objects.create(
            inventory_number=inv_num,
            name=name,
            species=species,
            breed=breed,
            sex=sex,
            date_of_birth=dob,
            rfid_tag=rfid_tag,
            tenant=tenant,
        )
        created += 1

    status = "success" if not errors else ("warning" if created else "danger")
    return {
        "status": status,
        "message": f"Импортировано: {created}. Ошибок: {len(errors)}.",
        "errors": errors[:20],
    }
