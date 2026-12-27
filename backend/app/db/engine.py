from __future__ import annotations

import os
import threading
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from threading import Lock

from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import Connection, Engine, make_url
from sqlalchemy.pool import NullPool

from app.core.settings import get_settings

DATABASE_USER_ID_SETTING = "app.current_user_id"
DATABASE_INTERNAL_JOB_SETTING = "app.internal_job"
DATABASE_MCP_TOKEN_LOOKUP_SETTING = "app.mcp_token_lookup"
INTERNAL_JOB_SENTINEL_USER_ID = "00000000-0000-0000-0000-000000000000"
# Opening a connection to the database pooler takes several cross-region round trips, so keep
# connections for 30 minutes rather than 5; pool_pre_ping still replaces any that died meanwhile.
POOL_RECYCLE_SECONDS = 30 * 60
# Sleep-safe short-TTL pool for Railway sleepApplication=true: reuse Postgres connections across
# back-to-back requests (avoiding ~170ms TCP+TLS handshakes), disable TCP keepalives so idle
# sockets never reset Railway's sleep timer, and dispose all connections after 45s of inactivity.
DEFAULT_SLEEP_SAFE_IDLE_DISPOSE_SECONDS = 45.0
SLEEP_SAFE_CONNECT_ARGS = {
    "keepalives": 0,
}
# TCP keepalives stop idle pooled connections from being silently dropped by the network in
# between, and let a dead peer be noticed within about a minute and a half.
POSTGRES_KEEPALIVE_CONNECT_ARGS = {
    "keepalives": 1,
    "keepalives_idle": 60,
    "keepalives_interval": 10,
    "keepalives_count": 3,
}
_engine_registry: dict[str, Engine] = {}
_engine_idle_timers: dict[str, threading.Timer] = {}
_engine_last_activity: dict[str, float] = {}
_engine_registry_lock = Lock()


@dataclass(frozen=True)
class DatabaseActor:
    user_id: str | None = None
    is_internal_job: bool = False
    # Resolves an MCP bearer token before its owner is known. RLS lets this actor read
    # mcp_access_tokens rows and nothing else.
    is_mcp_token_lookup: bool = False

    def __post_init__(self) -> None:
        if self.is_mcp_token_lookup and (self.user_id is not None or self.is_internal_job):
            raise ValueError("The MCP token-lookup actor cannot act as a user or internal job.")


def _resolve_use_null_pool() -> bool:
    return os.getenv("DB_NULL_POOL", "").strip().lower() in {"1", "true", "yes"}


def _resolve_idle_dispose_seconds(*, use_null_pool: bool) -> float | None:
    raw = os.getenv("DB_IDLE_DISPOSE_SECONDS", "").strip()
    if raw:
        seconds = float(raw)
        return seconds if seconds > 0 else None
    if use_null_pool:
        return DEFAULT_SLEEP_SAFE_IDLE_DISPOSE_SECONDS
    return None


def _schedule_idle_dispose(url: str, engine: Engine, idle_seconds: float) -> None:
    now = time.monotonic()
    with _engine_registry_lock:
        _engine_last_activity[url] = now
        existing = _engine_idle_timers.pop(url, None)
        if existing is not None:
            existing.cancel()

        def _reap_if_idle() -> None:
            should_dispose = False
            with _engine_registry_lock:
                if _engine_registry.get(url) is not engine:
                    return
                last = _engine_last_activity.get(url, 0.0)
                if (time.monotonic() - last) >= (idle_seconds - 0.05):
                    _engine_idle_timers.pop(url, None)
                    should_dispose = True
            if should_dispose:
                engine.dispose()

        timer = threading.Timer(idle_seconds, _reap_if_idle)
        timer.daemon = True
        _engine_idle_timers[url] = timer
        timer.start()


def build_engine(database_url: str | None = None) -> Engine:
    url = database_url or get_settings().database_url
    use_null_pool = _resolve_use_null_pool()
    idle_dispose_seconds = _resolve_idle_dispose_seconds(use_null_pool=use_null_pool)
    with _engine_registry_lock:
        engine = _engine_registry.get(url)
        if engine is None:
            engine = create_engine(
                url,
                **engine_options(
                    url,
                    use_null_pool=use_null_pool,
                    idle_dispose_seconds=idle_dispose_seconds,
                ),
            )
            if engine.dialect.name == "sqlite":
                event.listen(engine, "connect", _enable_sqlite_foreign_keys)
            _engine_registry[url] = engine
        return engine


def engine_options(
    database_url: str,
    *,
    use_null_pool: bool = False,
    idle_dispose_seconds: float | None = None,
) -> dict[str, object]:
    is_postgres = make_url(database_url).get_backend_name() == "postgresql"
    if use_null_pool and is_postgres and idle_dispose_seconds is not None:
        # Sleep-safe short-TTL pool: reuses warm TCP+TLS Postgres connections during active
        # request bursts, sends zero keepalive packets, and disposes all sockets after idle TTL.
        return {
            "pool_size": 3,
            "max_overflow": 5,
            "pool_pre_ping": True,
            "pool_recycle": max(int(idle_dispose_seconds), 1),
            "connect_args": dict(SLEEP_SAFE_CONNECT_ARGS),
            "hide_parameters": True,
        }
    if use_null_pool and is_postgres:
        # Close each Postgres connection when its transaction finishes so idle TCP
        # keepalives never keep serverless/sleeping containers awake on Railway.
        return {
            "poolclass": NullPool,
            "hide_parameters": True,
        }
    options: dict[str, object] = {
        "pool_pre_ping": True,
        "pool_recycle": POOL_RECYCLE_SECONDS,
        # Keep bound values (task titles, descriptions, token hashes) out of error messages,
        # which logger.exception would otherwise write to the logs.
        "hide_parameters": True,
    }
    if is_postgres:
        options["connect_args"] = dict(POSTGRES_KEEPALIVE_CONNECT_ARGS)
    return options


def dispose_engine(database_url: str | None = None) -> None:
    url = database_url or get_settings().database_url
    with _engine_registry_lock:
        timer = _engine_idle_timers.pop(url, None)
        _engine_last_activity.pop(url, None)
        engine = _engine_registry.pop(url, None)
    if timer is not None:
        timer.cancel()
    if engine is None:
        return
    engine.dispose()


def dispose_all_engines() -> None:
    with _engine_registry_lock:
        timers = list(_engine_idle_timers.values())
        _engine_idle_timers.clear()
        _engine_last_activity.clear()
        engines = list(_engine_registry.values())
        _engine_registry.clear()
    for timer in timers:
        timer.cancel()
    for engine in engines:
        engine.dispose()


@contextmanager
def connection_scope(
    database_url: str | None = None,
    *,
    actor: DatabaseActor | None = None,
) -> Iterator[Connection]:
    url = database_url or get_settings().database_url
    engine = build_engine(url)
    use_null_pool = _resolve_use_null_pool()
    idle_dispose_seconds = _resolve_idle_dispose_seconds(use_null_pool=use_null_pool)
    try:
        with engine.begin() as connection:
            _apply_database_actor(connection, actor)
            yield connection
    finally:
        if idle_dispose_seconds is not None and engine.dialect.name == "postgresql":
            _schedule_idle_dispose(url, engine, idle_dispose_seconds)


def user_connection_scope(database_url: str | None = None, *, user_id: str):
    return connection_scope(database_url, actor=DatabaseActor(user_id=user_id))


def internal_job_connection_scope(database_url: str | None = None):
    return connection_scope(database_url, actor=DatabaseActor(is_internal_job=True))


def mcp_token_lookup_connection_scope(database_url: str | None = None):
    return connection_scope(database_url, actor=DatabaseActor(is_mcp_token_lookup=True))


def _apply_database_actor(connection: Connection, actor: DatabaseActor | None) -> None:
    if actor is None or connection.dialect.name != "postgresql":
        return

    user_setting_value: str | None = None
    if actor.user_id is not None:
        normalized_user_id = actor.user_id.strip()
        if not normalized_user_id:
            raise ValueError("Database actor user_id must be a non-empty UUID.")
        try:
            uuid.UUID(normalized_user_id)
        except ValueError as exc:
            raise ValueError("Database actor user_id must be a valid UUID.") from exc
        user_setting_value = normalized_user_id
    elif actor.is_internal_job:
        user_setting_value = INTERNAL_JOB_SENTINEL_USER_ID

    settings: list[tuple[str, str]] = []
    if user_setting_value is not None:
        settings.append((DATABASE_USER_ID_SETTING, user_setting_value))
    settings.append((DATABASE_INTERNAL_JOB_SETTING, "true" if actor.is_internal_job else "false"))
    if actor.is_mcp_token_lookup:
        # Transaction-local like the settings above, so it never leaks to the next checkout.
        settings.append((DATABASE_MCP_TOKEN_LOOKUP_SETTING, "true"))

    # Batch all transaction-local GUC settings into one round trip to Postgres.
    expressions: list[str] = []
    params: dict[str, str] = {}
    for index, (setting_name, setting_value) in enumerate(settings):
        expressions.append(f"set_config(:setting_name_{index}, :setting_value_{index}, true)")
        params[f"setting_name_{index}"] = setting_name
        params[f"setting_value_{index}"] = setting_value

    connection.execute(text(f"SELECT {', '.join(expressions)}"), params)


def _enable_sqlite_foreign_keys(dbapi_connection, connection_record) -> None:  # type: ignore[no-untyped-def]
    del connection_record
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.close()
