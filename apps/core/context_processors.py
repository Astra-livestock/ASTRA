"""Плашка демо-режима ({% if demo_mode %}) и nonce встроенных скриптов ({{ csp_nonce }})."""
from django.conf import settings


def demo_mode(request):
    return {"demo_mode": getattr(settings, "DEMO_MODE", False)}


def csp_nonce(request):
    """nonce для <script nonce="{{ csp_nonce }}"> (см. apps/core/security.py)."""
    return {"csp_nonce": getattr(request, "csp_nonce", "")}
