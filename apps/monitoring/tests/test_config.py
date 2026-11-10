"""
Конфигурация сервера (.full-review OPS-M5, OPS-M10): секреты из файлов
(Docker secrets) и предупреждения о dev-значениях на рабочем сервере.
"""
from config.settings import base


def test_env_secret_reads_file_when_variable_empty(tmp_path, monkeypatch):
    secret = tmp_path / "db_password"
    secret.write_text("from-file\n", encoding="utf-8")
    monkeypatch.delenv("ASTRA_TEST_SECRET", raising=False)
    monkeypatch.setenv("ASTRA_TEST_SECRET_FILE", str(secret))
    assert base.env_secret("ASTRA_TEST_SECRET") == "from-file"

    monkeypatch.setenv("ASTRA_TEST_SECRET", "from-env")  # переменная важнее файла
    assert base.env_secret("ASTRA_TEST_SECRET") == "from-env"


def test_env_secret_default_when_nothing_set(monkeypatch):
    monkeypatch.delenv("ASTRA_TEST_SECRET", raising=False)
    monkeypatch.setenv("ASTRA_TEST_SECRET_FILE", "/nonexistent/file")
    assert base.env_secret("ASTRA_TEST_SECRET", "dflt") == "dflt"


def test_redis_password_from_file(tmp_path, monkeypatch):
    secret = tmp_path / "redis"
    secret.write_text("p@ss/word", encoding="utf-8")
    monkeypatch.delenv("REDIS_PASSWORD", raising=False)
    monkeypatch.setenv("REDIS_PASSWORD_FILE", str(secret))
    assert base.with_redis_password("redis://:old@redis:6379/0") == "redis://:p%40ss%2Fword@redis:6379/0"

    monkeypatch.delenv("REDIS_PASSWORD_FILE")
    assert base.with_redis_password("redis://:old@redis:6379/0") == "redis://:old@redis:6379/0"


def test_dev_settings_in_prod_detected(monkeypatch, settings):
    from apps.monitoring.checks import dev_settings_in_prod

    monkeypatch.setenv("DEBUG", "True")
    monkeypatch.setenv("DEMO_DATA", "true")
    settings.EMAIL_BACKEND = "django.core.mail.backends.console.EmailBackend"
    found = " ".join(dev_settings_in_prod())
    assert "DEBUG" in found and "EMAIL_BACKEND" in found and "DEMO_DATA" in found

    monkeypatch.setenv("DEBUG", "False")
    monkeypatch.setenv("DEMO_DATA", "false")
    settings.EMAIL_BACKEND = "django.core.mail.backends.smtp.EmailBackend"
    assert dev_settings_in_prod() == []
