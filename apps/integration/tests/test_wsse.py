"""
Тесты WS-Security UsernameToken (PasswordDigest).

Проверяем:
    1. Алгоритм PasswordDigest = base64(SHA1(nonce + created + password))
       соответствует OASIS WS-Security spec.
    2. Каждый вызов даёт разный nonce (защита от replay).
    3. XML-фрагмент содержит wsse:Security с mustUnderstand=1.
    4. ValueError при пустых username/password.
"""
import base64
import hashlib
from datetime import UTC

import pytest

from apps.integration.transport.wsse import (
    PASSWORD_DIGEST_TYPE,
    WSSE_NS,
    WSU_NS,
    build_username_token,
)


class TestUsernameToken:
    def test_digest_matches_spec(self):
        """PasswordDigest = base64(SHA1(Nonce_bytes + Created_utf8 + Password_utf8))."""
        nonce = b"x" * 16
        from datetime import datetime
        created = datetime(2026, 4, 16, 12, 0, 0, 123000, tzinfo=UTC)
        password = "secret-pass"

        token = build_username_token(
            "farm-user", password, nonce_bytes=nonce, created=created,
        )

        expected_created_iso = "2026-04-16T12:00:00.123Z"
        assert token.created_iso == expected_created_iso

        manual_digest = base64.b64encode(hashlib.sha1(
            nonce + expected_created_iso.encode("utf-8") + password.encode("utf-8")
        ).digest()).decode("ascii")

        assert token.password_digest_b64 == manual_digest

    def test_nonce_changes_each_call(self):
        """Без явного nonce_bytes должен генерироваться случайный."""
        t1 = build_username_token("u", "p")
        t2 = build_username_token("u", "p")
        assert t1.nonce_b64 != t2.nonce_b64
        assert t1.password_digest_b64 != t2.password_digest_b64

    def test_xml_contains_required_elements(self):
        token = build_username_token("u", "p")
        assert "<wsse:Security" in token.xml
        assert WSSE_NS in token.xml
        assert WSU_NS in token.xml
        assert PASSWORD_DIGEST_TYPE in token.xml
        assert 'soapenv:mustUnderstand="1"' in token.xml
        assert "<wsse:Username>u</wsse:Username>" in token.xml
        assert "<wsu:Created>" in token.xml

    def test_xml_escapes_special_chars(self):
        token = build_username_token("user&admin", "p")
        assert "user&amp;admin" in token.xml
        assert "user&admin" not in token.xml.replace("user&amp;admin", "")

    def test_empty_credentials_rejected(self):
        with pytest.raises(ValueError):
            build_username_token("", "pass")
        with pytest.raises(ValueError):
            build_username_token("user", "")

    def test_as_dict_does_not_leak_password(self):
        token = build_username_token("user", "super-secret")
        d = token.as_dict()
        assert "password" not in str(d).lower() or "super-secret" not in str(d)
