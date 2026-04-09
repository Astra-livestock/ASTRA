import os

# Override settings module BEFORE pytest-django loads Django
os.environ["DJANGO_SETTINGS_MODULE"] = "config.settings_test"
