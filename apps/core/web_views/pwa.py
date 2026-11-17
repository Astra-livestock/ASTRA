"""Мобильный сканер меток (PWA): страница, поиск, service worker."""

import structlog
from django.http import JsonResponse
from django.shortcuts import render
from django.utils.translation import gettext

from apps.accounts.decorators import permission_required

logger = structlog.get_logger(__name__)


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
    tenant = request.user.tenant
    if not tenant:
        return JsonResponse(
            {"detail": gettext("Пользователь не привязан к хозяйству.")},
            status=403,
        )

    value = (request.GET.get("value") or "").strip()
    if not value:
        return JsonResponse({"detail": gettext("Параметр 'value' обязателен.")}, status=400)

    from ..services import find_animal_by_identifier, identifier_summary

    animal, identifier = find_animal_by_identifier(tenant, value, identifier_type=request.GET.get("type"))
    if animal is None:
        return JsonResponse({"detail": gettext("Животное с таким идентификатором не найдено.")}, status=404)
    return JsonResponse({
        "found": True,
        "animal": {
            "id": str(animal.id),
            "inventory_number": animal.inventory_number,
            "name": animal.name or "",
            "species": animal.species.label,
            "breed": animal.breed.label,
            "status": animal.get_status_display(),
            "current_group": animal.current_group.name if animal.current_group else None,
            "url": f"/animals/{animal.id}/",
        },
        "identifier": identifier_summary(identifier, value),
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
