"""OpenAPI-схема и Swagger UI (.full-review D-M2): только после входа, схема актуальна."""
from pathlib import Path

import pytest
from django.conf import settings
from django.core.management import call_command
from django.test import Client

from apps.accounts.tests.factories import UserFactory


@pytest.mark.django_db
def test_schema_requires_login():
    assert Client().get("/api/schema/").status_code in (401, 403)


@pytest.mark.django_db
def test_schema_and_docs_for_logged_in_user():
    client = Client()
    client.force_login(UserFactory(role="viewer"))
    schema = client.get("/api/schema/?format=json")
    assert schema.status_code == 200
    data = schema.json()
    assert data["info"]["title"] == "АСТРА API"
    assert "/api/animals/" in data["paths"] and "/api/weighings/{id}/correct/" in data["paths"]
    assert "jwtAuth" in data["components"]["securitySchemes"]
    docs = client.get("/api/docs/")
    assert docs.status_code == 200 and b"swagger" in docs.content.lower()


def _normalized(path: Path) -> str:
    """core.autocrlf на Windows меняет концы строк при checkout."""
    return "\n".join(path.read_text(encoding="utf-8").splitlines())


def test_committed_schema_is_up_to_date(tmp_path):
    """docs/openapi.yaml пересоздаётся командой из README при изменении API."""
    out = tmp_path / "openapi.yaml"
    call_command("spectacular", "--file", str(out))
    committed = Path(settings.BASE_DIR) / "docs" / "openapi.yaml"
    assert _normalized(out) == _normalized(committed), (
        "Схема API изменилась: python manage.py spectacular --file docs/openapi.yaml"
    )
