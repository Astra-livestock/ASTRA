"""
Общие валидаторы платформы.
"""
from django.conf import settings
from django.core.exceptions import ValidationError
from django.utils.deconstruct import deconstructible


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
                f"Файл слишком большой ({size // 1024 // 1024} МБ). "
                f"Максимальный размер: {max_mb} МБ.",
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
            f"Тип файла «{content_type}» не разрешён. "
            f"Допустимы изображения, PDF и офисные документы.",
        )
