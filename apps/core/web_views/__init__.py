"""
Web-интерфейс ядра (Django views), разбит по разделам (.full-review 1A M-16, A-13).
Модули: dashboard, pwa, animals, groups, breeds, weighings, transfers, imports, exports.
Реэкспорт сохраняет прежний путь apps.core.web_views.<view> для URL-конфигурации.
"""
from .animals import (  # noqa: F401
    animal_autocomplete,
    animal_create,
    animal_detail,
    animal_edit,
    animal_list,
    attachment_delete,
    attachment_upload,
    identifier_create,
    identifier_deactivate,
)
from .breeds import breed_create, breed_list  # noqa: F401
from .dashboard import dashboard  # noqa: F401
from .exports import export_animals, export_animals_file, export_seleks  # noqa: F401
from .groups import group_create, group_list  # noqa: F401
from .imports import import_animals, import_seleks, import_status  # noqa: F401
from .pwa import pwa_lookup, pwa_scan, pwa_service_worker  # noqa: F401
from .transfers import transfer_create, transfer_list  # noqa: F401
from .weighings import weighing_create, weighing_list  # noqa: F401
