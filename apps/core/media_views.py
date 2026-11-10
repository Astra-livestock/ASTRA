"""
Защищённая раздача пользовательских файлов (/media/...).

Раньше nginx отдавал каталог media всем без входа: вложения, фото и
PDF-отчёты любого хозяйства скачивались по прямой ссылке (.full-review S-H1).

Теперь каждый запрос /media/<path> проходит через Django:
  * без входа → редирект на страницу входа;
  * файл чужого хозяйства или неизвестный путь → 404 (не раскрываем факт
    существования файла);
  * разрешено → в prod nginx отдаёт байты сам по внутреннему адресу
    /protected-media/<path> (заголовок X-Accel-Redirect, gunicorn не занят);
    без nginx (runserver, тесты) файл отдаёт Django.

Правила владения:
  attachments/...           — запись Attachment того же хозяйства
  animals/photos/...        — Animal.photo того же хозяйства
  pdfs/exports/<tenant>/... — префикс с id хозяйства пользователя
  всё остальное (imports/, старые PDF без префикса) — 404
"""
import mimetypes
import posixpath
from urllib.parse import quote

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.core.files.storage import default_storage
from django.http import FileResponse, Http404, HttpResponse

from .models import Animal, Attachment

PDF_PREFIX = "pdfs/exports/"


def _normalize(path: str) -> str:
    clean = posixpath.normpath(path).lstrip("/")
    if clean.startswith("..") or "/../" in f"/{clean}/" or "\\" in clean or "\x00" in clean:
        raise Http404
    return clean


def user_can_access(user, path: str) -> bool:
    tenant_id = getattr(user, "tenant_id", None)
    if not tenant_id:
        return False
    if path.startswith("attachments/"):
        return Attachment.objects.filter(file=path, tenant_id=tenant_id).exists()
    if path.startswith("animals/photos/"):
        return Animal.objects.filter(photo=path, tenant_id=tenant_id).exists()
    if path.startswith(PDF_PREFIX):
        owner = path[len(PDF_PREFIX):].split("/", 1)[0]
        return owner == str(tenant_id)
    return False


@login_required
def protected_media(request, path):
    path = _normalize(path)
    if not user_can_access(request.user, path) or not default_storage.exists(path):
        raise Http404

    content_type = mimetypes.guess_type(path)[0] or "application/octet-stream"
    filename = posixpath.basename(path)
    disposition = "inline" if content_type in ("application/pdf",) or content_type.startswith("image/") \
        else "attachment"

    from django.core.files.storage import FileSystemStorage

    if not isinstance(default_storage, FileSystemStorage):
        # S3/SeaweedFS: права проверены — отдаём подписанную ссылку на 5 минут
        from django.http import HttpResponseRedirect

        return HttpResponseRedirect(default_storage.url(path))
    if getattr(settings, "MEDIA_ACCEL_REDIRECT", False):
        response = HttpResponse(content_type=content_type)
        response["X-Accel-Redirect"] = "/protected-media/" + quote(path)
    else:
        response = FileResponse(default_storage.open(path, "rb"), content_type=content_type)
    response["Content-Disposition"] = f"{disposition}; filename*=UTF-8''{quote(filename)}"
    response["X-Content-Type-Options"] = "nosniff"
    response["Cache-Control"] = "private, max-age=0, no-store"
    return response
