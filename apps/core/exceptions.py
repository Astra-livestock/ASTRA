"""
Единый контракт ошибок REST API.

Стандартный обработчик DRF превращает в 500 всё, что не APIException:
нарушение уникальности в БД (гонка двух запросов или пропущенная проверка)
и невалидный UUID в фильтре query string. Для клиента это ошибки запроса,
поэтому возвращаем 400 с понятным текстом и пишем событие в лог.
"""
import structlog
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import IntegrityError
from django.utils.translation import gettext
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import exception_handler as drf_exception_handler

logger = structlog.get_logger(__name__)


def api_exception_handler(exc, context):
    response = drf_exception_handler(exc, context)
    if response is not None:
        return response

    view = context.get("view")
    view_name = type(view).__name__ if view is not None else ""

    if isinstance(exc, IntegrityError):
        logger.warning("api_integrity_error", view=view_name, error=str(exc))
        return Response(
            {"detail": gettext("Запись с такими данными уже существует или нарушает ограничения базы.")},
            status=status.HTTP_400_BAD_REQUEST,
        )

    if isinstance(exc, DjangoValidationError):
        detail = exc.message_dict if hasattr(exc, "message_dict") else {"detail": exc.messages}
        logger.info("api_validation_error", view=view_name, error=str(exc))
        return Response(detail, status=status.HTTP_400_BAD_REQUEST)

    return None
