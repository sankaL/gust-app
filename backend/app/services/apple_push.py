"""Apple Push Notification service for one active iPhone per Gust account."""

from __future__ import annotations

import hashlib
import logging
import threading
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import jwt
import sqlalchemy as sa
from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.engine import Connection

from app.core.errors import InvalidConfigurationError
from app.core.settings import Settings
from app.db.schema import apple_installations
from app.services.push_messages import PushMessage

logger = logging.getLogger("gust.api")
PUSH_PREFERENCES = ("task_alerts", "daily_alerts", "weekly_alerts", "show_task_title")
APNS_HOSTS = {
    "development": "api.sandbox.push.apple.com",
    "production": "api.push.apple.com",
}
_JWT_CACHE_TTL = timedelta(minutes=45)
_jwt_cache_lock = threading.Lock()
_jwt_cache: dict[tuple[str, str, str], tuple[datetime, str]] = {}


class ApplePushError(Exception):
    def __init__(
        self,
        code: str,
        *,
        retryable: bool = False,
        invalid_token: bool = False,
        status_code: int | None = None,
        reason: str | None = None,
    ):
        super().__init__(code)
        self.code = code
        self.retryable = retryable
        self.invalid_token = invalid_token
        self.status_code = status_code
        self.reason = reason


def _clean(value: str | None) -> str | None:
    if value is None:
        return None
    stripped = value.strip()
    return stripped or None


class ApplePush:
    def __init__(self, settings: Settings, *, transport: httpx.AsyncBaseTransport | None = None):
        self.settings = settings
        self.transport = transport

    def _private_key_pem(self) -> str | None:
        if self.settings.apns_private_key is None:
            return None
        raw = self.settings.apns_private_key.get_secret_value().strip()
        if not raw:
            return None
        return raw.replace("\\n", "\n")

    @property
    def available(self) -> bool:
        if self.settings.gust_dev_mode:
            return False
        team_id = _clean(self.settings.apns_team_id)
        key_id = _clean(self.settings.apns_key_id)
        topic = _clean(self.settings.apns_topic)
        pem = self._private_key_pem()
        enc_key = (
            _clean(self.settings.apns_token_encryption_key.get_secret_value())
            if self.settings.apns_token_encryption_key is not None
            else None
        )
        if not (team_id and key_id and topic and pem and enc_key):
            return False
        try:
            Fernet(enc_key.encode())
            loaded = serialization.load_pem_private_key(pem.encode(), password=None)
            return isinstance(loaded, ec.EllipticCurvePrivateKey)
        except (ValueError, TypeError):
            return False

    def _cipher(self) -> Fernet:
        key = self.settings.apns_token_encryption_key
        if not self.available or key is None:
            raise InvalidConfigurationError("Apple notifications are unavailable.")
        try:
            return Fernet(key.get_secret_value().strip().encode())
        except ValueError as exc:
            raise InvalidConfigurationError("Apple notifications are unavailable.") from exc

    def _jwt_cache_key(self) -> tuple[str, str, str] | None:
        team_id = _clean(self.settings.apns_team_id)
        key_id = _clean(self.settings.apns_key_id)
        pem = self._private_key_pem()
        if not (team_id and key_id and pem):
            return None
        pem_digest = hashlib.sha256(pem.encode()).hexdigest()
        return (team_id, key_id, pem_digest)

    def _evict_cached_jwt(self) -> None:
        cache_key = self._jwt_cache_key()
        if cache_key is not None:
            with _jwt_cache_lock:
                _jwt_cache.pop(cache_key, None)

    def _bearer_token(self) -> str:
        team_id = _clean(self.settings.apns_team_id)
        key_id = _clean(self.settings.apns_key_id)
        pem = self._private_key_pem()
        cache_key = self._jwt_cache_key()
        if not (team_id and key_id and pem and cache_key):
            raise InvalidConfigurationError("Apple notifications are unavailable.")
        now = datetime.now(UTC)
        with _jwt_cache_lock:
            cached = _jwt_cache.get(cache_key)
            if cached is not None and now - cached[0] < _JWT_CACHE_TTL:
                return cached[1]
            token = jwt.encode(
                {"iss": team_id, "iat": now},
                pem,
                algorithm="ES256",
                headers={"kid": key_id},
            )
            _jwt_cache[cache_key] = (now, token)
            return token

    def encrypt_token(self, token: str) -> str:
        return self._cipher().encrypt(token.encode()).decode()

    async def send(
        self,
        *,
        installation: Any,
        message: PushMessage,
        collapse_id: str,
        expires_at: datetime,
        task_id: str | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> str | None:
        if not self.available or expires_at <= datetime.now(UTC) - timedelta(seconds=5):
            raise ApplePushError("apple_push_unavailable")
        environment = getattr(installation, "environment", None)
        host = APNS_HOSTS.get(environment)
        topic = _clean(self.settings.apns_topic)
        if host is None or topic is None:
            logger.warning(
                "apple_push_invalid_config",
                extra={
                    "event": "apple_push_invalid_config",
                    "environment": environment,
                    "has_topic": topic is not None,
                },
            )
            raise ApplePushError("apple_push_invalid_config")
        try:
            token = self._cipher().decrypt(installation.token.encode()).decode()
            bearer = self._bearer_token()
        except (ValueError, InvalidToken, InvalidConfigurationError, jwt.PyJWTError) as exc:
            logger.warning(
                "apple_push_credential_error",
                extra={
                    "event": "apple_push_credential_error",
                    "environment": environment,
                    "error_type": type(exc).__name__,
                },
            )
            raise ApplePushError("apple_push_invalid_config") from None
        payload: dict[str, object] = {"aps": {"alert": message.alert(), "sound": "default"}}
        if task_id is not None:
            payload["task_id"] = task_id
        headers = {
            "authorization": f"bearer {bearer}",
            "apns-topic": topic,
            "apns-push-type": "alert",
            "apns-priority": "10",
            "apns-expiration": str(int(expires_at.timestamp())),
            "apns-collapse-id": collapse_id,
        }
        try:
            if client is not None:
                result = await client.post(
                    f"https://{host}/3/device/{token}", headers=headers, json=payload
                )
            else:
                async with httpx.AsyncClient(
                    http2=True,
                    timeout=8,
                    transport=self.transport,
                    follow_redirects=False,
                ) as owned_client:
                    result = await owned_client.post(
                        f"https://{host}/3/device/{token}", headers=headers, json=payload
                    )
        except httpx.HTTPError as exc:
            logger.warning(
                "apple_push_network_error",
                extra={
                    "event": "apple_push_network_error",
                    "environment": environment,
                    "error_type": type(exc).__name__,
                },
            )
            raise ApplePushError("apple_push_network", retryable=True) from None
        if result.status_code == 200:
            return result.headers.get("apns-id")
        try:
            raw_reason = result.json().get("reason")
            reason = raw_reason if isinstance(raw_reason, str) else None
        except (ValueError, AttributeError):
            reason = None
        if reason == "ExpiredProviderToken":
            self._evict_cached_jwt()
        retryable = (
            result.status_code == 429
            or result.status_code >= 500
            or reason == "ExpiredProviderToken"
        )
        invalid_token = result.status_code == 410 or reason in {
            "BadDeviceToken",
            "DeviceTokenNotForTopic",
        }
        logger.warning(
            "apple_push_rejected",
            extra={
                "event": "apple_push_rejected",
                "environment": environment,
                "status_code": result.status_code,
                "apns_reason": reason,
                "invalid_token": invalid_token,
                "retryable": retryable,
            },
        )
        raise ApplePushError(
            "apple_push_rejected",
            retryable=retryable,
            invalid_token=invalid_token,
            status_code=result.status_code,
            reason=reason,
        )


def get_installation(connection: Connection, user_id: str) -> Any:
    return connection.execute(
        sa.select(apple_installations).where(apple_installations.c.user_id == user_id)
    ).first()


def save_installation(
    connection: Connection,
    user_id: str,
    *,
    values: dict[str, object],
) -> None:
    dialect = sqlite if connection.dialect.name == "sqlite" else postgresql
    insert = dialect.insert(apple_installations).values(user_id=user_id, **values)
    connection.execute(
        insert.on_conflict_do_update(
            index_elements=[apple_installations.c.user_id],
            set_=values,
        )
    )


def remove_installation(connection: Connection, user_id: str, *, token: str | None = None) -> None:
    statement = apple_installations.delete().where(apple_installations.c.user_id == user_id)
    if token is not None:
        statement = statement.where(apple_installations.c.token == token)
    connection.execute(statement)
