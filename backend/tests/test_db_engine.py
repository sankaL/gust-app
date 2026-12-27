from __future__ import annotations

from pathlib import Path

import pytest
from psycopg.conninfo import make_conninfo

from app.db.engine import (
    DATABASE_INTERNAL_JOB_SETTING,
    DATABASE_MCP_TOKEN_LOOKUP_SETTING,
    DATABASE_USER_ID_SETTING,
    INTERNAL_JOB_SENTINEL_USER_ID,
    POSTGRES_KEEPALIVE_CONNECT_ARGS,
    DatabaseActor,
    _apply_database_actor,
    engine_options,
)


class _Dialect:
    def __init__(self, name: str) -> None:
        self.name = name


class _ConnectionStub:
    def __init__(self, dialect_name: str) -> None:
        self.dialect = _Dialect(dialect_name)
        self.statements: list[str] = []
        self.calls: list[dict[str, str]] = []

    def execute(self, statement, params):  # type: ignore[no-untyped-def]
        self.statements.append(str(statement))
        self.calls.append(params)
        return None


def _applied_settings(connection: _ConnectionStub) -> list[tuple[str, str]]:
    assert len(connection.calls) == 1
    params = connection.calls[0]
    pairs: list[tuple[str, str]] = []
    index = 0
    while f"setting_name_{index}" in params:
        pairs.append((params[f"setting_name_{index}"], params[f"setting_value_{index}"]))
        index += 1
    return pairs


def test_apply_database_actor_ignores_non_postgres_connections() -> None:
    connection = _ConnectionStub("sqlite")

    _apply_database_actor(connection, DatabaseActor(user_id="11111111-1111-1111-1111-111111111111"))

    assert connection.calls == []


def test_apply_database_actor_sets_sentinel_user_for_internal_jobs() -> None:
    connection = _ConnectionStub("postgresql")

    _apply_database_actor(connection, DatabaseActor(is_internal_job=True))

    assert _applied_settings(connection) == [
        (DATABASE_USER_ID_SETTING, INTERNAL_JOB_SENTINEL_USER_ID),
        (DATABASE_INTERNAL_JOB_SETTING, "true"),
    ]


def test_apply_database_actor_sets_explicit_user_id_for_user_scoped_transactions() -> None:
    connection = _ConnectionStub("postgresql")

    _apply_database_actor(connection, DatabaseActor(user_id="11111111-1111-1111-1111-111111111111"))

    assert _applied_settings(connection) == [
        (DATABASE_USER_ID_SETTING, "11111111-1111-1111-1111-111111111111"),
        (DATABASE_INTERNAL_JOB_SETTING, "false"),
    ]


def test_apply_database_actor_sets_mcp_token_lookup_without_a_user() -> None:
    connection = _ConnectionStub("postgresql")

    _apply_database_actor(connection, DatabaseActor(is_mcp_token_lookup=True))

    # The 0020 token-lookup policy must read the same setting name; no user ID is set.
    migration = Path(__file__).resolve().parents[1] / "alembic/versions/0020_mcp_agent_access.py"
    assert f"current_setting('{DATABASE_MCP_TOKEN_LOOKUP_SETTING}', true)" in migration.read_text()
    assert _applied_settings(connection) == [
        (DATABASE_INTERNAL_JOB_SETTING, "false"),
        (DATABASE_MCP_TOKEN_LOOKUP_SETTING, "true"),
    ]


def test_apply_database_actor_leaves_mcp_token_lookup_unset_for_users() -> None:
    connection = _ConnectionStub("postgresql")

    _apply_database_actor(connection, DatabaseActor(user_id="11111111-1111-1111-1111-111111111111"))

    assert all(
        name != DATABASE_MCP_TOKEN_LOOKUP_SETTING for name, _ in _applied_settings(connection)
    )


@pytest.mark.parametrize(
    "extra",
    [
        {"user_id": "11111111-1111-1111-1111-111111111111"},
        {"is_internal_job": True},
    ],
)
def test_mcp_token_lookup_actor_cannot_also_be_a_user_or_job(extra: dict[str, object]) -> None:
    with pytest.raises(ValueError, match="token-lookup actor"):
        DatabaseActor(is_mcp_token_lookup=True, **extra)  # type: ignore[arg-type]


def test_apply_database_actor_rejects_blank_user_id() -> None:
    connection = _ConnectionStub("postgresql")

    with pytest.raises(ValueError, match="non-empty UUID"):
        _apply_database_actor(connection, DatabaseActor(user_id="   "))


def test_apply_database_actor_rejects_invalid_user_id() -> None:
    connection = _ConnectionStub("postgresql")

    with pytest.raises(ValueError, match="valid UUID"):
        _apply_database_actor(connection, DatabaseActor(user_id="not-a-uuid"))


def test_postgres_engines_keep_pooled_connections_warm() -> None:
    options = engine_options("postgresql+psycopg://gust:secret@db.example.test:5432/postgres")

    assert options["pool_pre_ping"] is True
    assert options["pool_recycle"] == 30 * 60
    assert options["connect_args"] == POSTGRES_KEEPALIVE_CONNECT_ARGS
    assert options["hide_parameters"] is True


def test_postgres_keepalive_settings_are_valid_libpq_parameters() -> None:
    conninfo = make_conninfo("host=db.example.test", **POSTGRES_KEEPALIVE_CONNECT_ARGS)

    assert "keepalives_idle=60" in conninfo


def test_sqlite_engines_do_not_receive_postgres_keepalives() -> None:
    options = engine_options("sqlite+pysqlite:///:memory:")

    assert "connect_args" not in options
    assert options["pool_recycle"] == 30 * 60


def test_postgres_null_pool_disables_pooling_and_keepalives() -> None:
    from sqlalchemy.pool import NullPool

    options = engine_options(
        "postgresql+psycopg://gust:secret@db.example.test:5432/postgres",
        use_null_pool=True,
    )

    assert options == {
        "poolclass": NullPool,
        "hide_parameters": True,
    }


def test_postgres_sleep_safe_pool_reuses_connections_without_keepalives() -> None:
    options = engine_options(
        "postgresql+psycopg://gust:secret@db.example.test:5432/postgres",
        use_null_pool=True,
        idle_dispose_seconds=45.0,
    )

    assert options == {
        "pool_size": 3,
        "max_overflow": 5,
        "pool_pre_ping": True,
        "pool_recycle": 45,
        "connect_args": {"keepalives": 0},
        "hide_parameters": True,
    }


def test_idle_dispose_timer_disposes_engine_after_inactivity() -> None:
    import time

    from app.db.engine import _engine_registry, _schedule_idle_dispose, dispose_all_engines

    class _FakeEngine:
        def __init__(self) -> None:
            self.disposed = 0

        def dispose(self) -> None:
            self.disposed += 1

    url = "postgresql+psycopg://gust:secret@idle-test.example:5432/postgres"
    fake = _FakeEngine()
    _engine_registry[url] = fake  # type: ignore[assignment]
    try:
        _schedule_idle_dispose(url, fake, 0.08)  # type: ignore[arg-type]
        time.sleep(0.18)
        assert fake.disposed == 1
    finally:
        dispose_all_engines()
