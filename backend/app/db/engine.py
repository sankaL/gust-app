from __future__ import annotations

import os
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
# TCP keepalives stop idle pooled connections from being silently dropped by the network in
# between, and let a dead peer be noticed within about a minute and a half.
POSTGRES_KEEPALIVE_CONNECT_ARGS = {
    "keepalives": 1,
    "keepalives_idle": 60,
    "keepalives_interval": 10,
    "keepalives_count": 3,
}
_engine_registry: dict[str, Engine] = {}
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


def build_engine(database_url: str | None = None) -> Engine:
    url = database_url or get_settings().database_url
    use_null_pool = _resolve_use_null_pool()
    with _engine_registry_lock:
        engine = _engine_registry.get(url)
        if engine is None:
            engine = create_engine(url, **engine_options(url, use_null_pool=use_null_pool))
            if engine.dialect.name == "sqlite":
                event.listen(engine, "connect", _enable_sqlite_foreign_keys)
            _engine_registry[url] = engine
        return engine


def engine_options(database_url: str, *, use_null_pool: bool = False) -> dict[str, object]:
    is_postgres = make_url(database_url).get_backend_name() == "postgresql"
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
        engine = _engine_registry.pop(url, None)
    if engine is None:
        return
    engine.dispose()


def dispose_all_engines() -> None:
    with _engine_registry_lock:
        engines = list(_engine_registry.values())
        _engine_registry.clear()
    for engine in engines:
        engine.dispose()


@contextmanager
def connection_scope(
    database_url: str | None = None,
    *,
    actor: DatabaseActor | None = None,
) -> Iterator[Connection]:
    engine = build_engine(database_url)
    with engine.begin() as connection:
        _apply_database_actor(connection, actor)
        yield connection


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

    if user_setting_value is not None:
        connection.execute(
            text("SELECT set_config(:setting_name, :setting_value, true)"),
            {
                "setting_name": DATABASE_USER_ID_SETTING,
                "setting_value": user_setting_value,
            },
        )

    connection.execute(
        text("SELECT set_config(:setting_name, :setting_value, true)"),
        {
            "setting_name": DATABASE_INTERNAL_JOB_SETTING,
            "setting_value": "true" if actor.is_internal_job else "false",
        },
    )
    if actor.is_mcp_token_lookup:
        # Transaction-local like the settings above, so it never leaks to the next checkout.
        connection.execute(
            text("SELECT set_config(:setting_name, :setting_value, true)"),
            {"setting_name": DATABASE_MCP_TOKEN_LOOKUP_SETTING, "setting_value": "true"},
        )


def _enable_sqlite_foreign_keys(dbapi_connection, connection_record) -> None:  # type: ignore[no-untyped-def]
    del connection_record
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.close()
