"""
Общие валидаторы платформы.
"""
from django.conf import settings
from django.core.exceptions import ValidationError
from django.utils.deconstruct import deconstructible
from django.utils.translation import gettext

# Дефолтный лимит — 25 МБ. Переопределяется через settings.ATTACHMENT_MAX_SIZE_MB.
DEFAULT_ATTACHMENT_MAX_SIZE_MB = 25

# Разрешённые расширения для вложений.
ATTACHMENT_ALLOWED_EXTENSIONS = [
    "jpg", "jpeg", "png", "webp", "gif",
    "pdf",
    "doc", "docx", "xls", "xlsx", "ods", "odt",
    "txt", "csv",
    "heic", "heif",
]

# Whitelist MIME-типов (заголовок Content-Type / python-magic).
ATTACHMENT_ALLOWED_MIME_PREFIXES = (
    "image/",
    "application/pdf",
    "application/msword",
    "application/vnd.openxmlformats-officedocument",
    "application/vnd.oasis.opendocument",
    "application/vnd.ms-excel",
    "text/plain",
    "text/csv",
)


@deconstructible
class AttachmentSizeValidator:
    """Валидатор размера файла. Лимит из settings или дефолт."""

    def __init__(self, max_mb: int | None = None):
        self.max_mb = max_mb

    def __call__(self, value):
        max_mb = self.max_mb or getattr(
            settings, "ATTACHMENT_MAX_SIZE_MB", DEFAULT_ATTACHMENT_MAX_SIZE_MB,
        )
        max_bytes = max_mb * 1024 * 1024
        size = getattr(value, "size", None)
        if size is None:
            return
        if size > max_bytes:
            raise ValidationError(
                gettext('Файл слишком большой ({size_1024_1024} МБ). Максимальный размер: {max_mb} МБ.').format(size_1024_1024=size // 1024 // 1024, max_mb=max_mb),
            )

    def __eq__(self, other):
        return isinstance(other, AttachmentSizeValidator) and self.max_mb == other.max_mb


validate_attachment_size = AttachmentSizeValidator()


def validate_attachment_content_type(value):
    """
    Проверяет MIME-тип загруженного файла по whitelist.
    Использует content_type из UploadedFile (заголовок multipart).
    """
    content_type = getattr(value, "content_type", None)
    if not content_type:
        return
    if not any(content_type.startswith(prefix) for prefix in ATTACHMENT_ALLOWED_MIME_PREFIXES):
        raise ValidationError(
            gettext('Тип файла «{content_type}» не разрешён. Допустимы изображения, PDF и офисные документы.').format(content_type=content_type),
        )


# Сигнатуры (magic bytes) по расширению: заголовок Content-Type задаёт клиент,
# поэтому тип проверяется по содержимому файла (.full-review L-6, CWE-434).
_ZIP = (b"PK\x03\x04",)
_OLE = (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1",)
ATTACHMENT_SIGNATURES = {
    "pdf": (b"%PDF",),
    "png": (b"\x89PNG\r\n\x1a\n",),
    "jpg": (b"\xff\xd8\xff",), "jpeg": (b"\xff\xd8\xff",),
    "gif": (b"GIF87a", b"GIF89a"),
    "webp": (b"RIFF",),
    "docx": _ZIP, "xlsx": _ZIP, "ods": _ZIP, "odt": _ZIP,
    "doc": _OLE, "xls": _OLE,
}


def validate_attachment_signature(value):
    """Содержимое файла должно соответствовать расширению."""
    name = getattr(value, "name", "") or ""
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    try:
        pos = value.tell() if hasattr(value, "tell") else 0
        value.seek(0)
        head = value.read(2048)
        value.seek(pos)
    except (OSError, ValueError, AttributeError):
        return  # уже сохранённый файл без доступа к содержимому
    if isinstance(head, str):
        head = head.encode("utf-8", errors="replace")

    if ext in ("txt", "csv"):
        if b"\x00" in head:
            raise ValidationError(gettext("Текстовый файл содержит двоичные данные."))
        return
    if ext in ("heic", "heif"):
        if head[4:8] != b"ftyp":
            raise ValidationError(gettext("Содержимое файла не похоже на изображение HEIC."))
        return
    if ext == "webp" and not (head.startswith(b"RIFF") and head[8:12] == b"WEBP"):
        raise ValidationError(gettext("Содержимое файла не похоже на изображение WEBP."))
    signatures = ATTACHMENT_SIGNATURES.get(ext)
    if signatures and not head.startswith(signatures):
        raise ValidationError(gettext('Содержимое файла не соответствует расширению .{ext}.').format(ext=ext))
