"""Web views для ветеринарии (Phase 2)."""


from django.contrib import messages
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.translation import gettext

from apps.accounts.decorators import permission_required
from apps.accounts.services import get_client_ip, log_action
from apps.core.models import Animal, HousingGroup

from .forms import VetDrugForm, VeterinaryActionForm, VetScheduleForm
from .models import VetDrug, VeterinaryAction, VetSchedule


@permission_required("vet:read")
def vet_action_list(request):
    tenant = request.user.tenant
    qs = (
        VeterinaryAction.objects.filter(tenant=tenant, is_effective=True)
        .select_related("animal__species", "drug", "recorded_by")
        .order_by("-event_date")
    ) if tenant else VeterinaryAction.objects.none()

    action_type = request.GET.get("action_type")
    if action_type:
        qs = qs.filter(action_type=action_type)

    animal_id = request.GET.get("animal")
    if animal_id:
        qs = qs.filter(animal_id=animal_id)

    from django.core.paginator import Paginator
    paginator = Paginator(qs, 50)
    page_obj = paginator.get_page(request.GET.get("page"))

    return render(request, "veterinary/action_list.html", {
        "actions": page_obj,
        "page_obj": page_obj,
        "action_types": VeterinaryAction.ActionType.choices,
    })


@permission_required("vet:write")
def vet_action_create(request):
    tenant = request.user.tenant

    if request.method == "POST":
        form = VeterinaryActionForm(request.POST, tenant=tenant)
        if form.is_valid():
            action = form.save(commit=False)
            action.tenant = tenant
            action.recorded_by = request.user
            action.save()
            log_action(
                user=request.user, action="vet_action_created",
                object_type="VeterinaryAction", object_id=action.id,
                ip_address=get_client_ip(request),
            )
            messages.success(request, gettext('Ветеринарное действие записано: {action}').format(action=action))
            return redirect("vet_action_list")
    else:
        form = VeterinaryActionForm(tenant=tenant)

    return render(request, "veterinary/action_form.html", {
        "form": form,
        "selected_animal_obj": Animal.objects.filter(tenant=tenant, pk=request.GET.get("animal")).first()
        if tenant and _is_uuid(request.GET.get("animal")) else None,
        "drugs": VetDrug.objects.filter(tenant=tenant, is_active=True) if tenant else [],
        "action_types": VeterinaryAction.ActionType.choices,
        "today": timezone.localdate().isoformat(),
    })


@permission_required("vet:read")
def vet_action_detail(request, pk):
    tenant = request.user.tenant
    action = get_object_or_404(
        VeterinaryAction.objects.select_related(
            "animal", "drug", "recorded_by", "corrected_by",
            "correction_of", "superseded_by",
        ),
        pk=pk, tenant=tenant,
    )
    same_tenant = VeterinaryAction.objects.filter(tenant=tenant)
    corrections = same_tenant.filter(correction_of=action).order_by("created_at")

    # Полная цепочка: исходное → коррекция 1 → коррекция 2 → ...
    # (только записи своего хозяйства, с защитой от циклов).
    root = action
    seen = {root.pk}
    while root.correction_of_id and root.correction_of_id not in seen:
        parent = same_tenant.filter(pk=root.correction_of_id).first()
        if parent is None:
            break
        seen.add(parent.pk)
        root = parent
    chain = [root]
    current = root
    while True:
        nxt = same_tenant.filter(correction_of=current).order_by("created_at").first()
        if nxt is None or nxt.pk in {c.pk for c in chain}:
            break
        chain.append(nxt)
        current = nxt
    if len(chain) == 1:
        chain = []

    return render(request, "veterinary/action_detail.html", {
        "action": action,
        "corrections": corrections,
        "correction_chain": chain,
    })


@permission_required("vet:read")
def drug_list(request):
    tenant = request.user.tenant
    drugs = VetDrug.objects.filter(tenant=tenant) if tenant else VetDrug.objects.none()

    return render(request, "veterinary/drug_list.html", {"drugs": drugs})


@permission_required("vet:write")
def drug_create(request):
    tenant = request.user.tenant

    if request.method == "POST":
        form = VetDrugForm(request.POST)
        # UniqueConstraint(tenant, name): tenant не входит в форму, поэтому
        # validate_unique() его не видит — без явной проверки дубль = IntegrityError (500).
        if form.is_valid() and VetDrug.objects.filter(
            tenant=tenant, name=form.cleaned_data["name"],
        ).exists():
            form.add_error("name", gettext("Препарат с таким названием уже существует."))
        if form.is_valid():
            drug = form.save(commit=False)
            drug.tenant = tenant
            drug.save()
            messages.success(request, gettext('Препарат «{name}» добавлен.').format(name=drug.name))
            return redirect("drug_list")
    else:
        form = VetDrugForm()

    return render(request, "veterinary/drug_form.html", {"form": form})


@permission_required("vet:read")
def schedule_list(request):
    tenant = request.user.tenant
    qs = (
        VetSchedule.objects.filter(tenant=tenant)
        .select_related("animal__species", "housing_group", "drug")
        .order_by("scheduled_date")
    ) if tenant else VetSchedule.objects.none()

    status = request.GET.get("status")
    if status:
        qs = qs.filter(status=status)

    return render(request, "veterinary/schedule_list.html", {
        "schedules": qs,
        "statuses": VetSchedule.Status.choices,
    })


@permission_required("vet:write")
def schedule_create(request):
    tenant = request.user.tenant

    if request.method == "POST":
        form = VetScheduleForm(request.POST, tenant=tenant)
        if form.is_valid():
            sched = form.save(commit=False)
            sched.tenant = tenant
            sched.created_by = request.user
            sched.save()
            messages.success(request, gettext('Плановое мероприятие создано: {sched}').format(sched=sched))
            return redirect("schedule_list")
    else:
        form = VetScheduleForm(tenant=tenant)

    return render(request, "veterinary/schedule_form.html", {
        "form": form,
        "selected_animal_obj": Animal.objects.filter(tenant=tenant, pk=request.GET.get("animal")).first()
        if tenant and _is_uuid(request.GET.get("animal")) else None,
        "groups": HousingGroup.objects.filter(tenant=tenant) if tenant else [],
        "drugs": VetDrug.objects.filter(tenant=tenant, is_active=True) if tenant else [],
        "action_types": VeterinaryAction.ActionType.choices,
        "today": timezone.localdate().isoformat(),
    })


def _is_uuid(value) -> bool:
    import uuid as _uuid

    try:
        _uuid.UUID(str(value))
        return True
    except (TypeError, ValueError):
        return False
