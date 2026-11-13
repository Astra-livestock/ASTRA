"""
WS-Security UsernameToken (PasswordDigest) для аутентификации в ВетИС.API.

Алгоритм согласно OASIS WS-Security Username Token Profile 1.1:

    Nonce            = base64(random(16 bytes))
    Created          = ISO-8601 UTC timestamp
    PasswordDigest   = base64(SHA1(Nonce_bytes + Created_utf8 + Password_utf8))

ВетИС требует именно Digest (не PasswordText) — отправлять plain-пароль
по HTTPS на сторонний шлюз небезопасно даже под TLS.

WS-Security XML-фрагмент вкладывается в SOAP Header при каждом запросе;
переиспользовать nonce между запросами нельзя — это защита от replay-атак.
"""
from __future__ import annotations

import base64
import hashlib
import os
from dataclasses import dataclass
from datetime import UTC, datetime

from django.utils.translation import gettext

WSSE_NS = "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-secext-1.0.xsd"
WSU_NS = "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-utility-1.0.xsd"
PASSWORD_DIGEST_TYPE = (
    "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-username-token-profile-1.0#PasswordDigest"
)
NONCE_ENCODING_TYPE = (
    "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-soap-message-security-1.0#Base64Binary"
)


@dataclass(frozen=True)
class UsernameToken:
    """
    Результат подготовки токена. Хранит готовые base64-строки и сырой
    XML-фрагмент для подстановки в <soapenv:Header>.
    """

    username: str
    password_digest_b64: str
    nonce_b64: str
    created_iso: str
    xml: str

    def as_dict(self) -> dict:
        """Удобно для логирования (без password)."""
        return {
            "username": self.username,
            "nonce_b64": self.nonce_b64,
            "created": self.created_iso,
        }


def build_username_token(
    username: str,
    password: str,
    *,
    nonce_bytes: bytes | None = None,
    created: datetime | None = None,
) -> UsernameToken:
    """
    Собрать WS-Security UsernameToken.

    nonce_bytes / created — для детерминированных тестов; в проде передавать None.
    """
    if not username or not password:
        raise ValueError(gettext("WS-Security UsernameToken требует username и password"))

    if nonce_bytes is None:
        nonce_bytes = os.urandom(16)
    if created is None:
        created = datetime.now(tz=UTC)

    # ВетИС/SOAP-стандарт: ISO-8601 UTC с миллисекундной точностью и суффиксом 'Z'
    created_iso = created.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.") + \
        f"{created.microsecond // 1000:03d}Z"

    # PasswordDigest = Base64(SHA1(nonce_bytes + created_utf8 + password_utf8))
    digest_input = nonce_bytes + created_iso.encode("utf-8") + password.encode("utf-8")
    digest = hashlib.sha1(digest_input).digest()
    password_digest_b64 = base64.b64encode(digest).decode("ascii")
    nonce_b64 = base64.b64encode(nonce_bytes).decode("ascii")

    xml = (
        f'<wsse:Security xmlns:wsse="{WSSE_NS}" xmlns:wsu="{WSU_NS}" '
        f'soapenv:mustUnderstand="1">'
        f'<wsse:UsernameToken>'
        f'<wsse:Username>{_escape(username)}</wsse:Username>'
        f'<wsse:Password Type="{PASSWORD_DIGEST_TYPE}">{password_digest_b64}</wsse:Password>'
        f'<wsse:Nonce EncodingType="{NONCE_ENCODING_TYPE}">{nonce_b64}</wsse:Nonce>'
        f'<wsu:Created>{created_iso}</wsu:Created>'
        f'</wsse:UsernameToken>'
        f'</wsse:Security>'
    )

    return UsernameToken(
        username=username,
        password_digest_b64=password_digest_b64,
        nonce_b64=nonce_b64,
        created_iso=created_iso,
        xml=xml,
    )


def _escape(text: str) -> str:
    """Минимальный XML-escape для значений в атрибутах/тексте."""
    return (
        text.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
        .replace("'", "&apos;")
    )
