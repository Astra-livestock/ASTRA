from .models import UserActionLog


def log_action(
    user,
    action: str,
    object_type: str = "",
    object_id=None,
    ip_address: str = None,
    user_agent: str = "",
    metadata: dict = None,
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
