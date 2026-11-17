"""
Web UI для apps.cis: дашборд страновых настроек, журнал GovExportJob,
скачивание файлов выгрузок.
"""
import os
from datetime import date

from django.conf import settings
from django.contrib import messages
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.translation import gettext

from apps.accounts.decorators import permission_required
from apps.accounts.services import get_client_ip, log_action
from apps.cis.adapters import list_adapters
from apps.cis.locale_helpers import country_name
from apps.cis.models import CountryProfile, GovExportJob
from apps.cis.services import run_export_job


@permission_required("cis:read")
def cis_dashboard(request):
    """Сводка локализации и доступных адаптеров СНГ."""
    tenant = request.user.tenant
    profile = None
    if tenant:
        profile = CountryProfile.objects.filter(code=tenant.country_code).first()

    adapters_info = []
    for adapter in list_adapters():
        adapters_info.append({
            "country_code": adapter.country_code,
            "country_name": country_name(adapter.country_code),
            "gov_system": dict(CountryProfile.GovSystem.choices).get(adapter.gov_system, adapter.gov_system),
            "realtime_api": adapter.capabilities.realtime_api,
            "requires_manual_submission": adapter.capabilities.requires_manual_submission,
        })

    recent_jobs = []
    if tenant:
        recent_jobs = list(
            GovExportJob.objects.filter(tenant=tenant)
            .order_by("-created_at")[:10]
        )

    return render(request, "cis/dashboard.html", {
        "tenant": tenant,
        "profile": profile,
        "country_name": country_name(profile.code) if profile else "",
        "adapters_info": adapters_info,
        "recent_jobs": recent_jobs,
    })


@permission_required("cis:write")
def export_create(request):
    """
    Создать GovExportJob. Поля: country_code (по умолчанию tenant.country_code),
    job_type, file_format, period_from, period_to.
    """
    tenant = request.user.tenant
    if not tenant:
        messages.error(request, gettext("Нет привязки к хозяйству."))
        return redirect("cis_dashboard")

    if request.method != "POST":
        return redirect("cis_dashboard")

    country_code = request.POST.get("country_code", tenant.country_code)
    job_type = request.POST.get("job_type", GovExportJob.JobType.ANIMAL_REGISTRY)
    file_format = request.POST.get("file_format", GovExportJob.Format.CSV)
    period_from_raw = request.POST.get("period_from", "")
    period_to_raw = request.POST.get("period_to", "")

    period_from = _parse_date(period_from_raw)
    period_to = _parse_date(period_to_raw)

    profile = CountryProfile.objects.filter(code=country_code).first()
    gov_system = profile.gov_system if profile else CountryProfile.GovSystem.VETIS

    job = GovExportJob.objects.create(
        country_code=country_code,
        gov_system=gov_system,
        job_type=job_type,
        file_format=file_format,
        period_from=period_from,
        period_to=period_to,
        status=GovExportJob.Status.QUEUED,
        tenant=tenant,
        requested_by=request.user,
    )

    run_export_job(job)
    job.refresh_from_db()

    log_action(
        user=request.user,
        action="cis_export_created",
        object_type="GovExportJob",
        object_id=job.id,
        ip_address=get_client_ip(request),
        metadata={"country_code": country_code, "job_type": job_type, "status": job.status},
    )

    if job.status == GovExportJob.Status.READY:
        messages.success(
            request,
            gettext('Подготовлено {record_count} записей. Скачайте файл и подайте его в гос-систему страны.').format(record_count=job.record_count),
        )
    else:  # run_export_job всегда завершает новую задачу как READY или ERROR
        messages.error(request, gettext('Ошибка подготовки выгрузки: {error}').format(error=job.error))

    return redirect("cis_export_list")


@permission_required("cis:read")
def export_list(request):
    tenant = request.user.tenant
    if not tenant:
        return render(request, "cis/export_list.html", {"jobs": []})
    jobs = (
        GovExportJob.objects.filter(tenant=tenant)
        .order_by("-created_at")[:100]
    )
    return render(request, "cis/export_list.html", {"jobs": jobs, "tenant": tenant})


@permission_required("cis:read")
def export_download(request, pk):
    tenant = request.user.tenant
    job = get_object_or_404(GovExportJob, pk=pk, tenant=tenant)
    if not job.file_path:
        raise Http404(gettext("Файл выгрузки ещё не готов."))
    abs_path = os.path.join(settings.MEDIA_ROOT, job.file_path)
    if not os.path.isfile(abs_path):
        raise Http404(gettext("Файл не найден на диске."))
    log_action(
        user=request.user,
        action="cis_export_downloaded",
        object_type="GovExportJob",
        object_id=job.id,
        ip_address=get_client_ip(request),
    )
    return FileResponse(
        open(abs_path, "rb"),
        as_attachment=True,
        filename=os.path.basename(job.file_path),
    )


@permission_required("cis:write")
def export_mark_submitted(request, pk):
    tenant = request.user.tenant
    job = get_object_or_404(GovExportJob, pk=pk, tenant=tenant)
    if request.method != "POST":
        return redirect("cis_export_list")
    note = request.POST.get("note", "")[:500]
    job.mark_submitted(note=note)
    log_action(
        user=request.user,
        action="cis_export_submitted",
        object_type="GovExportJob",
        object_id=job.id,
        ip_address=get_client_ip(request),
        metadata={"note": note},
    )
    messages.success(request, gettext("Отмечено как поданное в гос-систему."))
    return redirect("cis_export_list")


def _parse_date(raw: str):
    if not raw:
        return None
    try:
        return date.fromisoformat(raw)
    except ValueError:
        return None
