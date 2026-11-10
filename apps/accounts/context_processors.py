"""Права текущего пользователя в шаблонах: {% if 'vet:read' in rbac %}."""
from .permissions import permissions_for


def rbac(request):
    return {"rbac": permissions_for(getattr(request, "user", None))}
