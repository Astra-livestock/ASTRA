"""
Обратная совместимость: config.settings_test → config.settings.test.
"""
from .settings.test import *  # noqa: F401,F403
