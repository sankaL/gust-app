import importlib.util
import json
from pathlib import Path

import pytest
from sqlalchemy import create_engine, inspect, text

from app.db.migrations import check_required_revision, get_current_revision
from app.db.schema import metadata, tasks


def test_railway_commands_use_the_bundled_virtual_environment() -> None:
    config_path = Path(__file__).resolve().parents[1] / "railway.json"
    deploy = json.loads(config_path.read_text())["deploy"]

    assert "sh -lc" not in deploy["preDeployCommand"]
    assert "/app/.venv/bin/alembic upgrade head" in deploy["preDeployCommand"]
    assert "sh -lc" not in deploy["startCommand"]
    assert "/app/.venv/bin/uvicorn" in deploy["startCommand"]


def test_get_current_revision_returns_none_when_alembic_table_is_missing() -> None:
    engine = create_engine("sqlite+pysqlite:///:memory:")

    with engine.begin() as connection:
        assert get_current_revision(connection) is None


def test_check_required_revision_accepts_matching_revision(tmp_path: Path) -> None:
    database_path = tmp_path / "gust.db"
    database_url = f"sqlite+pysqlite:///{database_path}"
    engine = create_engine(database_url)

    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL)"))
        connection.execute(
            text("INSERT INTO alembic_version (version_num) VALUES ('0010_enable_postgres_rls')")
        )

    check_required_revision(database_url, "0010_enable_postgres_rls")


def test_check_required_revision_accepts_newer_revision_than_required(tmp_path: Path) -> None:
    database_path = tmp_path / "gust-newer.db"
    database_url = f"sqlite+pysqlite:///{database_path}"
    engine = create_engine(database_url)

    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL)"))
        connection.execute(
            text("INSERT INTO alembic_version (version_num) VALUES ('0010_enable_postgres_rls')")
        )

    check_required_revision(database_url, "0007_add_tasks_pagination_index")


def test_schema_metadata_contains_required_tables_and_phase4_capture_retention_contract(
    tmp_path: Path,
) -> None:
    database_path = tmp_path / "schema.db"
    database_url = f"sqlite+pysqlite:///{database_path}"
    engine = create_engine(database_url)

    metadata.create_all(engine)

    with engine.begin() as connection:
        inspector = inspect(connection)
        table_names = set(inspector.get_table_names())
        foreign_keys = inspector.get_foreign_keys("tasks")

    assert {
        "allowed_users",
        "users",
        "groups",
        "tasks",
        "subtasks",
        "captures",
        "reminders",
        "digest_dispatches",
    } <= table_names
    assert "reminder_at" in tasks.c
    assert "description" in tasks.c
    assert "description" in metadata.tables["extracted_tasks"].c
    capture_fk = next(
        foreign_key
        for foreign_key in foreign_keys
        if foreign_key["constrained_columns"] == ["capture_id"]
    )
    assert capture_fk["options"].get("ondelete") == "SET NULL"


def test_phase1_migration_creates_captures_before_tasks(monkeypatch: pytest.MonkeyPatch) -> None:
    migration_path = (
        Path(__file__).resolve().parents[1] / "alembic" / "versions" / "0002_phase1_core_backend.py"
    )
    spec = importlib.util.spec_from_file_location("phase1_core_backend_migration", migration_path)
    assert spec is not None
    assert spec.loader is not None

    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    create_order: list[str] = []
    monkeypatch.setattr(
        module.op,
        "create_table",
        lambda name, *args, **kwargs: create_order.append(name),
    )
    monkeypatch.setattr(module.op, "create_index", lambda *args, **kwargs: None)

    module.upgrade()

    assert create_order.index("captures") < create_order.index("tasks")


def test_phase4_migration_targets_capture_fk_change() -> None:
    migration_path = (
        Path(__file__).resolve().parents[1]
        / "alembic"
        / "versions"
        / "0004_phase4_reminders_retention.py"
    )
    spec = importlib.util.spec_from_file_location(
        "phase4_reminders_retention_migration", migration_path
    )
    assert spec is not None
    assert spec.loader is not None

    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    assert module.revision == "0004_phase4_reminders_retention"
    assert module.down_revision == "0003_phase2_capture_extraction"


def test_phase8_migration_adds_digest_dispatch_table_and_cancels_legacy_reminders() -> None:
    migration_path = (
        Path(__file__).resolve().parents[1] / "alembic" / "versions" / "0008_digest_dispatches.py"
    )
    spec = importlib.util.spec_from_file_location("digest_dispatches_migration", migration_path)
    assert spec is not None
    assert spec.loader is not None

    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    created_tables: list[str] = []
    created_indexes: list[str] = []
    executed_sql: list[str] = []

    module.op.create_table = lambda name, *args, **kwargs: created_tables.append(name)
    module.op.create_index = lambda name, *args, **kwargs: created_indexes.append(name)
    module.op.execute = lambda statement: executed_sql.append(statement)

    module.upgrade()

    assert module.revision == "0008_digest_dispatches"
    assert module.down_revision == "0007_add_tasks_pagination_index"
    assert "digest_dispatches" in created_tables
    assert "uq_digest_dispatches_user_period" in created_indexes
    assert "ix_digest_dispatches_type_period" in created_indexes
    assert "ix_digest_dispatches_idempotency_key" in created_indexes
    assert any(
        "UPDATE reminders" in statement and "status IN ('pending', 'claimed')" in statement
        for statement in executed_sql
    )


def test_phase9_migration_adds_task_description_columns() -> None:
    migration_path = (
        Path(__file__).resolve().parents[1] / "alembic" / "versions" / "0009_task_descriptions.py"
    )
    spec = importlib.util.spec_from_file_location("task_descriptions_migration", migration_path)
    assert spec is not None
    assert spec.loader is not None

    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    added_columns: list[tuple[str, str]] = []
    dropped_columns: list[tuple[str, str]] = []

    module.op.add_column = lambda table_name, column: added_columns.append(
        (table_name, column.name)
    )
    module.op.drop_column = lambda table_name, column_name: dropped_columns.append(
        (table_name, column_name)
    )

    module.upgrade()
    module.downgrade()

    assert module.revision == "0009_task_descriptions"
    assert module.down_revision == "0008_digest_dispatches"
    assert ("tasks", "description") in added_columns
    assert ("extracted_tasks", "description") in added_columns
    assert ("tasks", "description") in dropped_columns
    assert ("extracted_tasks", "description") in dropped_columns


def test_phase10_migration_enables_postgres_rls_policies() -> None:
    migration_path = (
        Path(__file__).resolve().parents[1] / "alembic" / "versions" / "0010_enable_postgres_rls.py"
    )
    spec = importlib.util.spec_from_file_location("enable_postgres_rls_migration", migration_path)
    assert spec is not None
    assert spec.loader is not None

    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    class _Dialect:
        name = "postgresql"

    class _Bind:
        dialect = _Dialect()

    executed_sql: list[str] = []
    module.op.get_bind = lambda: _Bind()
    module.op.execute = lambda statement: executed_sql.append(statement)

    module.upgrade()

    assert module.revision == "0010_enable_postgres_rls"
    assert module.down_revision == "0009_task_descriptions"
    assert "ALTER TABLE public.users ENABLE ROW LEVEL SECURITY" in executed_sql
    assert "ALTER TABLE public.users FORCE ROW LEVEL SECURITY" in executed_sql
    assert any(
        "CREATE POLICY users_actor_rls ON public.users" in statement
        and "current_setting('app.current_user_id', true)::uuid = id" in statement
        for statement in executed_sql
    )
    assert any(
        "CREATE POLICY digest_dispatches_actor_rls ON public.digest_dispatches" in statement
        and "current_setting('app.internal_job', true) = 'true'" in statement
        for statement in executed_sql
    )


def test_phase12_migration_revokes_public_access_to_rate_limit_counters() -> None:
    migration_path = (
        Path(__file__).resolve().parents[1]
        / "alembic"
        / "versions"
        / "0012_harden_backend_table_grants.py"
    )
    spec = importlib.util.spec_from_file_location(
        "harden_backend_table_grants_migration",
        migration_path,
    )
    assert spec is not None
    assert spec.loader is not None

    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    class _Dialect:
        name = "postgresql"

    class _Bind:
        dialect = _Dialect()

    executed_sql: list[str] = []
    module.op.get_bind = lambda: _Bind()
    module.op.execute = lambda statement: executed_sql.append(statement)

    module.upgrade()

    assert module.revision == "0012_harden_backend_table_grants"
    assert module.down_revision == "0011_rate_limit_counters"
    assert any(
        "REVOKE ALL PRIVILEGES ON TABLE public.rate_limit_counters" in statement
        and "anon" in statement
        and "authenticated" in statement
        for statement in executed_sql
    )
    assert any(
        "GRANT SELECT, INSERT, UPDATE, DELETE" in statement
        and "public.rate_limit_counters" in statement
        and "gust_app_runtime" in statement
        for statement in executed_sql
    )


def test_phase16_migration_hardens_rls_parent_ownership_and_counter_constraints() -> None:
    migration_path = (
        Path(__file__).resolve().parents[1]
        / "alembic"
        / "versions"
        / "0016_harden_rls_relationships.py"
    )
    spec = importlib.util.spec_from_file_location("harden_rls_relationships", migration_path)
    assert spec is not None
    assert spec.loader is not None

    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    class _Dialect:
        name = "postgresql"

    class _Bind:
        dialect = _Dialect()

    executed_sql: list[str] = []
    module.op.get_bind = lambda: _Bind()
    module.op.execute = lambda statement: executed_sql.append(statement)

    module.upgrade()

    assert module.revision == "0016_harden_rls_relationships"
    assert module.down_revision == "0015_completed_tasks_index"
    task_policy = next(
        statement for statement in executed_sql if "CREATE POLICY tasks_actor_rls" in statement
    )
    assert "owner_group.id = group_id" in task_policy
    assert "owner_capture.id = capture_id" in task_policy
    subtask_policy = next(
        statement for statement in executed_sql if "CREATE POLICY subtasks_actor_rls" in statement
    )
    assert "owner_task.id = task_id" in subtask_policy
    extracted_policy = next(
        statement
        for statement in executed_sql
        if "CREATE POLICY extracted_tasks_actor_rls" in statement
    )
    assert "owner_capture.id = capture_id" in extracted_policy
    assert "owner_group.id = group_id" in extracted_policy
    assert any("ck_rate_limit_counters_valid_window" in sql for sql in executed_sql)
    assert any("scope LIKE 'action_lock:%'" in sql for sql in executed_sql)
    assert any("ck_rate_limit_counters_nonnegative_count" in sql for sql in executed_sql)
    assert any("SET LOCAL lock_timeout = '5s'" in sql for sql in executed_sql)
    assert any("IN SHARE ROW EXCLUSIVE MODE" in sql for sql in executed_sql)
    assert any(
        "RLS preflight failed: tasks reference cross-owner groups" in sql for sql in executed_sql
    )
    assert sum("NOT VALID" in sql for sql in executed_sql) == 4
    assert sum("VALIDATE CONSTRAINT" in sql for sql in executed_sql) == 4


def test_phase17_migration_hardens_alembic_version_access() -> None:
    migration_path = (
        Path(__file__).resolve().parents[1]
        / "alembic"
        / "versions"
        / "0017_harden_alembic_metadata.py"
    )
    spec = importlib.util.spec_from_file_location("harden_alembic_metadata", migration_path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    class _Dialect:
        name = "postgresql"

    class _Bind:
        dialect = _Dialect()

    executed_sql: list[str] = []
    module.op.get_bind = lambda: _Bind()
    module.op.execute = lambda statement: executed_sql.append(statement)

    module.upgrade()

    all_sql = "\n".join(executed_sql).lower()
    assert module.revision == "0017_harden_alembic_metadata"
    assert len(module.revision) <= 32
    assert module.down_revision == "0016_harden_rls_relationships"
    assert "enable row level security" in all_sql
    assert "from anon" in all_sql
    assert "from authenticated" in all_sql
    assert "from service_role" in all_sql
    assert "grant select on table public.alembic_version to gust_app_runtime" in all_sql
    assert "create policy alembic_version_runtime_read" in all_sql


def test_phase18_migration_creates_and_hardens_allowed_users(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    migration_path = (
        Path(__file__).resolve().parents[1]
        / "alembic"
        / "versions"
        / "0018_ensure_allowed_users.py"
    )
    spec = importlib.util.spec_from_file_location("ensure_allowed_users", migration_path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    class _Dialect:
        name = "postgresql"

    class _Bind:
        dialect = _Dialect()

    class _Inspector:
        def has_table(self, table_name: str, *, schema: str | None = None) -> bool:
            assert table_name == "allowed_users"
            assert schema == "public"
            return False

    created_tables: list[str] = []
    executed_sql: list[str] = []
    monkeypatch.setattr(module.op, "get_bind", lambda: _Bind())
    monkeypatch.setattr(module.sa, "inspect", lambda _bind: _Inspector())
    monkeypatch.setattr(
        module.op,
        "create_table",
        lambda table_name, *_args, **_kwargs: created_tables.append(table_name),
    )
    monkeypatch.setattr(module.op, "execute", lambda statement: executed_sql.append(statement))

    module.upgrade()

    all_sql = "\n".join(executed_sql).lower()
    assert module.revision == "0018_ensure_allowed_users"
    assert module.down_revision == "0017_harden_alembic_metadata"
    assert created_tables == ["allowed_users"]
    assert "from public" in all_sql
    assert "from anon" in all_sql
    assert "from authenticated" in all_sql
    assert "grant select on table public.allowed_users to gust_app_runtime" in all_sql


def test_phase19_migration_revision_fits_alembic_version_column() -> None:
    migration_path = (
        Path(__file__).resolve().parents[1]
        / "alembic"
        / "versions"
        / "0019_notification_preferences_pushover_reminders.py"
    )
    spec = importlib.util.spec_from_file_location("pushover_reminders", migration_path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    assert module.revision == "0019_pushover_reminders"
    assert len(module.revision) <= 32
    assert module.down_revision == "0018_ensure_allowed_users"


def test_supabase_allowlist_hardening_migration_revokes_public_roles() -> None:
    migration_path = (
        Path(__file__).resolve().parents[2]
        / "supabase"
        / "migrations"
        / "20260328214500_harden_allowed_users_grants.sql"
    )

    sql = migration_path.read_text(encoding="utf-8")

    assert (
        "revoke all privileges on table public.allowed_users from public, anon, authenticated;"
        in sql
    )
    assert "if exists (select 1 from pg_roles where rolname = 'gust_app_runtime') then" in sql
    assert "revoke all privileges on table public.allowed_users from gust_app_runtime;" in sql
    assert "grant select on table public.allowed_users to supabase_auth_admin;" in sql
    assert "grant select on table public.allowed_users to gust_app_runtime;" in sql


def test_phase10_migration_noops_for_sqlite() -> None:
    migration_path = (
        Path(__file__).resolve().parents[1] / "alembic" / "versions" / "0010_enable_postgres_rls.py"
    )
    spec = importlib.util.spec_from_file_location("enable_postgres_rls_migration", migration_path)
    assert spec is not None
    assert spec.loader is not None

    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    class _Dialect:
        name = "sqlite"

    class _Bind:
        dialect = _Dialect()

    executed_sql: list[str] = []
    module.op.get_bind = lambda: _Bind()
    module.op.execute = lambda statement: executed_sql.append(statement)

    module.upgrade()

    assert executed_sql == []


def test_phase20_migration_adds_mcp_tables_with_forced_rls_and_lookup_policy() -> None:
    import contextlib
    from unittest.mock import MagicMock

    migration_path = (
        Path(__file__).resolve().parents[1] / "alembic" / "versions" / "0020_mcp_agent_access.py"
    )
    spec = importlib.util.spec_from_file_location("mcp_agent_access", migration_path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    class _Dialect:
        name = "postgresql"

    class _Bind:
        dialect = _Dialect()

    executed_sql: list[str] = []
    created_tables: list[str] = []
    module.op.get_bind = lambda: _Bind()
    module.op.execute = lambda statement: executed_sql.append(statement)
    module.op.create_table = lambda name, *args, **kwargs: created_tables.append(name)
    module.op.create_index = lambda *args, **kwargs: None
    module.op.batch_alter_table = lambda *args, **kwargs: contextlib.nullcontext(MagicMock())

    module.upgrade()

    assert module.revision == "0020_mcp_agent_access"
    assert len(module.revision) <= 32
    assert module.down_revision == "0019_pushover_reminders"
    assert created_tables == ["mcp_access_tokens", "mcp_audit_events"]
    for table_name in created_tables:
        assert f"ALTER TABLE public.{table_name} FORCE ROW LEVEL SECURITY" in executed_sql
    lookup_policy = next(sql for sql in executed_sql if "mcp_access_tokens_token_lookup" in sql)
    assert "FOR SELECT" in lookup_policy
    assert "app.mcp_token_lookup" in lookup_policy
    audit_policy = next(sql for sql in executed_sql if "mcp_audit_events_actor_rls" in sql)
    assert "owner_token.user_id = mcp_audit_events.user_id" in audit_policy
    grants = next(sql for sql in executed_sql if "gust_app_runtime" in sql)
    assert "GRANT SELECT, INSERT, UPDATE ON TABLE public.mcp_access_tokens" in grants
    assert "GRANT SELECT, INSERT, DELETE ON TABLE public.mcp_audit_events" in grants


def test_phase21_migration_adds_ios_tables_with_forced_rls_and_actor_policies() -> None:
    migration_path = (
        Path(__file__).resolve().parents[1]
        / "alembic"
        / "versions"
        / "0021_ios_capture_delivery.py"
    )
    spec = importlib.util.spec_from_file_location("ios_capture_delivery", migration_path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    class _Dialect:
        name = "postgresql"

    class _Bind:
        dialect = _Dialect()

    executed_sql: list[str] = []
    created_tables: list[str] = []
    module.op.get_bind = lambda: _Bind()
    module.op.execute = lambda statement: executed_sql.append(statement)
    module.op.add_column = lambda *args, **kwargs: None
    module.op.create_index = lambda *args, **kwargs: None
    module.op.create_table = lambda name, *args, **kwargs: created_tables.append(name)

    module.upgrade()

    assert module.revision == "0021_ios_capture_delivery"
    assert len(module.revision) <= 32
    assert module.down_revision == "0020_mcp_agent_access"
    assert "SET LOCAL lock_timeout = '5s'" in executed_sql
    assert created_tables == ["ai_preferences", "apple_installations"]
    for table_name in created_tables:
        assert f"ALTER TABLE public.{table_name} FORCE ROW LEVEL SECURITY" in executed_sql
        assert any(
            f"CREATE POLICY {table_name}_actor_rls ON public.{table_name}" in sql
            for sql in executed_sql
        )
    apple_policy = next(sql for sql in executed_sql if "apple_installations_actor_rls" in sql)
    assert "app.internal_job" in apple_policy
    assert any(
        "GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.ai_preferences TO gust_app_runtime"
        in sql
        for sql in executed_sql
    )
    assert any(
        "GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.apple_installations "
        "TO gust_app_runtime" in sql
        for sql in executed_sql
    )


def test_phase22_migration_is_additive_and_nullable() -> None:
    migration_path = (
        Path(__file__).resolve().parents[1] / "alembic" / "versions" / "0022_voice_settings.py"
    )
    spec = importlib.util.spec_from_file_location("voice_settings_migration", migration_path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    class _Dialect:
        name = "postgresql"

    class _Bind:
        dialect = _Dialect()

    executed_sql: list[str] = []
    added: dict[str, list[str]] = {}
    module.op.get_bind = lambda: _Bind()
    module.op.execute = lambda statement: executed_sql.append(statement)

    def add_column(table, column, schema=None) -> None:
        assert schema == "public"
        # The previous release keeps writing rows while this rolls out.
        assert column.nullable
        assert column.server_default is None
        assert column.name in metadata.tables[table].c
        added.setdefault(table, []).append(column.name)

    module.op.add_column = add_column
    module.upgrade()

    assert module.revision == "0022_voice_settings"
    assert module.down_revision == "0021_ios_capture_delivery"
    assert executed_sql == ["SET LOCAL lock_timeout = '5s'"]
    assert added["ai_preferences"] == ["voice_settings"]
    assert len(added["captures"]) == 5
