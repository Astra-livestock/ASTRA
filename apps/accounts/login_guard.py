"""
Защита входа от подбора паролей (.full-review S-H4).

Работает на уровне backend аутентификации, поэтому одинаково защищает
веб-вход, /admin/ и API (/api/auth/login/):

  * не более LOGIN_MAX_FAILURES неудачных попыток для пары «IP + email»
    и LOGIN_MAX_FAILURES_PER_IP — для IP за окно LOGIN_LOCKOUT_SECONDS;
  * при превышении вход блокируется до конца окна, даже с верным паролем
    (иначе подбор продолжался бы — блокировку нельзя отличить от ошибки);
  * каждая неудача пишется в журнал аудита (login_failed) с реальным IP;
  * успешный вход сбрасывает счётчик пары «IP + email».
"""
import hashlib

import structlog
from django.conf import settings
from django.contrib.auth.backends import ModelBackend
from django.contrib.auth.signals import user_logged_in, user_logged_out, user_login_failed
from django.core.cache import cache
from django.dispatch import receiver

logger = structlog.get_logger(__name__)


def _limits():
    return (
        int(getattr(settings, "LOGIN_MAX_FAILURES", 10)),
        int(getattr(settings, "LOGIN_MAX_FAILURES_PER_IP", 50)),
        int(getattr(settings, "LOGIN_LOCKOUT_SECONDS", 900)),
    )


def _ip(request):
    if request is None:
        return "unknown"
    from .services import get_client_ip

    return get_client_ip(request) or "unknown"


def _keys(request, username):
    ident = hashlib.sha256(f"{_ip(request)}|{(username or '').lower()}".encode()).hexdigest()[:32]
    return f"login_fail:pair:{ident}", f"login_fail:ip:{_ip(request)}"


def is_locked(request, username) -> bool:
    per_pair, per_ip, _ = _limits()
    pair_key, ip_key = _keys(request, username)
    try:
        return (cache.get(pair_key, 0) >= per_pair) or (cache.get(ip_key, 0) >= per_ip)
    except Exception:  # кэш недоступен — не блокируем вход полностью
        return False


def _incr(key, ttl):
    try:
        if cache.add(key, 1, ttl):
            return 1
        return cache.incr(key)
    except Exception:
        return 0


class RateLimitedModelBackend(ModelBackend):
    """ModelBackend с блокировкой после серии неудачных попыток."""

    def user_can_authenticate(self, user):
        tenant = getattr(user, "tenant", None) if getattr(user, "tenant_id", None) else None
        if getattr(user, "tenant_id", None) and (tenant is None or not tenant.is_active):
            return False  # хозяйство отключено — вход закрыт
        return super().user_can_authenticate(user)

    def authenticate(self, request, username=None, password=None, **kwargs):
        login = username or kwargs.get("email")
        if is_locked(request, login):
            logger.warning("login_locked", ip=_ip(request), email=(login or "")[:100])
            if request is not None:
                request._login_locked = True
            return None
        return super().authenticate(request, username=username, password=password, **kwargs)


@receiver(user_login_failed)
def on_login_failed(sender, credentials, request=None, **kwargs):
    _, _, ttl = _limits()
    login = credentials.get("username") or credentials.get("email") or ""
    pair_key, ip_key = _keys(request, login)
    failures = _incr(pair_key, ttl)
    _incr(ip_key, ttl)
    logger.warning("login_failed", ip=_ip(request), email=login[:100], failures=failures)
    try:
        from .models import UserActionLog

        UserActionLog.objects.create(
            user=None, action="login_failed", object_type="User",
            ip_address=_ip(request) if request is not None and _ip(request) != "unknown" else None,
            user_agent=(request.META.get("HTTP_USER_AGENT", "") if request is not None else "")[:500],
            metadata={"email": login[:254], "failures": failures},
        )
    except Exception as exc:
        logger.error("login_failed_audit_error", error=str(exc), exc_info=True)


@receiver(user_logged_in)
def on_login_success(sender, request, user, **kwargs):
    pair_key, _ = _keys(request, getattr(user, "email", ""))
    try:
        cache.delete(pair_key)
    except Exception:  # счётчик неудач истечёт сам; вход не должен падать из-за кэша
        logger.warning("login_guard_reset_failed", exc_info=True)
    if request is not None and not request.path.startswith("/api/"):
        # API-вход пишет аудит сам (LoginView); здесь — веб и /admin/ (M-9)
        from .services import log_action

        log_action(user=user, action="login", ip_address=_ip(request) if _ip(request) != "unknown" else None,
                   user_agent=request.META.get("HTTP_USER_AGENT", "")[:500])


@receiver(user_logged_out)
def on_logout(sender, request, user, **kwargs):
    if user is not None and request is not None and not request.path.startswith("/api/"):
        from .services import log_action

        log_action(user=user, action="logout", ip_address=_ip(request) if _ip(request) != "unknown" else None)
