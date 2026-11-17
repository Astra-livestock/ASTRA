"""
Язык интерфейса.

Веб-интерфейс по умолчанию русский; английский — только по явному выбору
пользователя (переключатель в меню и на странице входа, cookie
`django_language`). Язык браузера здесь не учитывается: у сотрудников
хозяйства браузер может быть английским, а интерфейс нужен русский.

REST API (`/api/`) следует заголовку `Accept-Language` клиента — так
интеграции получают сообщения об ошибках на своём языке.
"""
from django.conf import settings
from django.contrib.auth import get_user_model
from django.utils import formats, timezone, translation
from django.utils.cache import patch_vary_headers

SUPPORTED = {code for code, _name in settings.LANGUAGES}


def language_for_request(request) -> str:
    cookie = request.COOKIES.get(settings.LANGUAGE_COOKIE_NAME)
    if cookie in SUPPORTED:
        return cookie
    if request.path.startswith("/api/"):
        return translation.get_language_from_request(request)
    return settings.LANGUAGE_CODE


class LanguageMiddleware:
    """Активирует язык запроса и отдаёт Content-Language."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        language = language_for_request(request)
        translation.activate(language)
        request.LANGUAGE_CODE = translation.get_language()
        response = self.get_response(request)
        patch_vary_headers(response, ("Accept-Language", "Cookie"))
        response.headers.setdefault("Content-Language", request.LANGUAGE_CODE)
        return response


class UserLanguageMiddleware:
    """Запоминает язык пользователя в профиле и возвращает его на новом устройстве.

    Выбор в переключателе (cookie) сохраняется в `User.language` — на этом
    языке приходят письма. После входа с устройства без cookie интерфейс
    открывается на сохранённом языке. Ставится после AuthenticationMiddleware.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = getattr(request, "user", None)
        restore = None
        if user is not None and user.is_authenticated and not request.path.startswith("/api/"):
            cookie = request.COOKIES.get(settings.LANGUAGE_COOKIE_NAME)
            if cookie in SUPPORTED:
                if cookie != user.language:
                    get_user_model().objects.filter(pk=user.pk).update(language=cookie)
                    user.language = cookie
            elif user.language in SUPPORTED:
                restore = user.language
                translation.activate(restore)
                request.LANGUAGE_CODE = restore
        response = self.get_response(request)
        if restore:
            response.set_cookie(
                settings.LANGUAGE_COOKIE_NAME, restore,
                max_age=settings.LANGUAGE_COOKIE_AGE, secure=settings.LANGUAGE_COOKIE_SECURE,
                samesite=settings.LANGUAGE_COOKIE_SAMESITE, httponly=settings.LANGUAGE_COOKIE_HTTPONLY,
                path=settings.LANGUAGE_COOKIE_PATH, domain=settings.LANGUAGE_COOKIE_DOMAIN,
            )
            response.headers["Content-Language"] = restore
        return response


def bilingual(text) -> tuple[str, str]:
    """Текст на русском и английском.

    `text` — строка (сохраняется как есть) или функция без аргументов, которая
    строит текст через gettext: она вызывается под каждым языком.
    """
    if not callable(text):
        return str(text), ""
    with translation.override("ru"):
        ru = str(text())
    with translation.override("en"):
        en = str(text())
    return ru, en


# ---------------------------------------------------------------------------
# Фоновые задачи Celery выполняются на языке пользователя, который их запустил:
# язык уходит в заголовок сообщения и активируется в воркере перед задачей
# (PDF-отчёты, прогресс импорта, тексты уведомлений).

LANGUAGE_HEADER = "astra_language"


def add_language_header(headers=None, **_kwargs):
    if headers is not None and LANGUAGE_HEADER not in headers:
        headers[LANGUAGE_HEADER] = translation.get_language() or settings.LANGUAGE_CODE


def activate_task_language(task=None, **_kwargs):
    """Активирует язык из заголовка; без заголовка (eager-режим) язык не трогаем."""
    request = getattr(task, "request", None)
    if request is None:
        return
    language = getattr(request, LANGUAGE_HEADER, None) or (getattr(request, "headers", None) or {}).get(
        LANGUAGE_HEADER)
    if language not in SUPPORTED:
        return
    request._astra_previous_language = translation.get_language()
    translation.activate(language)


def deactivate_task_language(task=None, **_kwargs):
    request = getattr(task, "request", None)
    if request is None or not hasattr(request, "_astra_previous_language"):
        return
    previous = request._astra_previous_language
    del request._astra_previous_language
    if previous:
        translation.activate(previous)
    else:
        translation.deactivate()


def connect_celery_signals():
    from celery.signals import before_task_publish, task_postrun, task_prerun

    before_task_publish.connect(add_language_header, weak=False, dispatch_uid="astra_lang_publish")
    task_prerun.connect(activate_task_language, weak=False, dispatch_uid="astra_lang_prerun")
    task_postrun.connect(deactivate_task_language, weak=False, dispatch_uid="astra_lang_postrun")


def short_datetime(value) -> str:
    """Дата и время в коротком формате языка интерфейса; «—», если значения нет."""
    if not value:
        return "—"
    return formats.date_format(timezone.localtime(value) if timezone.is_aware(value) else value,
                               "SHORT_DATETIME_FORMAT")


def short_date(value) -> str:
    """Дата в коротком формате языка интерфейса; «—», если даты нет."""
    if not value:
        return "—"
    return formats.date_format(value, "SHORT_DATE_FORMAT")
