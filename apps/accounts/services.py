from .models import UserActionLog


def get_client_ip(request) -> str | None:
    """
    IP клиента для аудита. За nginx REMOTE_ADDR — адрес прокси, а реальный
    адрес nginx кладёт в X-Real-IP ($remote_addr, перезаписывается всегда).
    Заголовку доверяем только при TRUST_X_REAL_IP=True (prod за nginx),
    иначе клиент мог бы подставить любой адрес.
    """
    from django.conf import settings

    if getattr(settings, "TRUST_X_REAL_IP", False):
        real_ip = request.META.get("HTTP_X_REAL_IP", "").strip()
        if real_ip:
            return real_ip
    return request.META.get("REMOTE_ADDR")


def log_action(
    user,
    action: str,
    object_type: str = "",
    object_id=None,
    ip_address: str | None = None,
    user_agent: str = "",
    metadata: dict | None = None,
):
    """Создаёт immutable запись в аудит-лог."""
    UserActionLog.objects.create(
        user=user,
        action=action,
        object_type=object_type,
        object_id=object_id,
        ip_address=ip_address,
        user_agent=user_agent,
        is_support=user.role == "support" if user else False,
        metadata=metadata or {},
        tenant=user.tenant if user else None,
    )
