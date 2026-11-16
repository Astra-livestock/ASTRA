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
  pdfs/exports/<tenant>/..., cv_uploaded_videos/<tenant>/..., cv_reports/<tenant>/...,
  cv_difficult_frames/<tenant>/..., cv_lab/datasets/<tenant>/...
                            — префикс с id хозяйства пользователя
  cv_live/<видео>/..., recordings/<запись>/..., cv_lab/reports/<прогон>/...
                            — хозяйство того объекта, чей id в пути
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
# Каталоги вида <префикс><id хозяйства>/... — владелец виден из самого пути
TENANT_PREFIXES = (
    PDF_PREFIX,
    "cv_uploaded_videos/",
    "cv_reports/",
    "cv_difficult_frames/",
    "cv_lab/datasets/",
)


def _owner_of_object(path: str):
    """id хозяйства для каталогов вида <префикс><id объекта>/..., иначе None."""
    from django.core.exceptions import ValidationError

    from apps.cameras.models import RecordingSession
    from apps.cv.models import UploadedVideo
    from apps.cv_lab.models import LabRun

    lookups = {
        "cv_live/": lambda pk: UploadedVideo.objects.filter(pk=pk).values_list("tenant_id", flat=True),
        "recordings/": lambda pk: RecordingSession.objects.filter(pk=pk).values_list("tenant_id", flat=True),
        "cv_lab/reports/": lambda pk: LabRun.objects.filter(pk=pk).values_list(
            "lab_session__tenant_id", flat=True),
    }
    for prefix, query in lookups.items():
        if path.startswith(prefix):
            try:
                return query(path[len(prefix):].split("/", 1)[0]).first()
            except (ValueError, ValidationError):
                return None
    return None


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
    for prefix in TENANT_PREFIXES:
        if path.startswith(prefix):
            return path[len(prefix):].split("/", 1)[0] == str(tenant_id)
    owner = _owner_of_object(path)
    return owner is not None and str(owner) == str(tenant_id)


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
