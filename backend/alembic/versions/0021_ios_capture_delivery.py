"""Add iPhone capture receipts, AI preferences, and Apple delivery bindings."""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0021_ios_capture_delivery"
down_revision = "0020_mcp_agent_access"
branch_labels = None
depends_on = None

TABLES = ("ai_preferences", "apple_installations")


def upgrade() -> None:
    bind = op.get_bind()
    is_pg = bind.dialect.name == "postgresql"
    schema = "public" if is_pg else None
    if is_pg:
        op.execute("SET LOCAL lock_timeout = '5s'")
    op.add_column("captures", sa.Column("client_capture_id", sa.Uuid(as_uuid=False)), schema=schema)
    op.add_column("captures", sa.Column("payload_fingerprint", sa.String(64)), schema=schema)
    op.add_column("captures", sa.Column("ai_selection", sa.JSON()), schema=schema)
    op.add_column(
        "captures",
        sa.Column("processing_finished", sa.Boolean(), nullable=False, server_default=sa.false()),
        schema=schema,
    )
    op.create_index(
        "uq_captures_owner_client_id",
        "captures",
        ["user_id", "client_capture_id"],
        unique=True,
        schema=schema,
        postgresql_where=sa.text("client_capture_id IS NOT NULL"),
        sqlite_where=sa.text("client_capture_id IS NOT NULL"),
    )
    op.add_column("digest_dispatches", sa.Column("retry_payload", sa.JSON()), schema=schema)
    op.create_table(
        "ai_preferences",
        sa.Column(
            "user_id",
            sa.Uuid(as_uuid=False),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("selection", sa.JSON(), nullable=False),
        schema=schema,
    )
    op.create_table(
        "apple_installations",
        sa.Column(
            "user_id",
            sa.Uuid(as_uuid=False),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("token", sa.Text(), nullable=False),
        sa.Column("environment", sa.String(12), nullable=False),
        sa.Column("task_alerts", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("daily_alerts", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("weekly_alerts", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("show_task_title", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.CheckConstraint(
            "environment IN ('development', 'production')",
            name="ck_apple_installations_environment",
        ),
        schema=schema,
    )
    if not is_pg:
        return
    for table in TABLES:
        actor = "user_id = NULLIF(current_setting('app.current_user_id', true), '')::uuid"
        if table == "apple_installations":
            actor = f"(current_setting('app.internal_job', true) = 'true') OR ({actor})"
        op.execute(f"ALTER TABLE public.{table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE public.{table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY {table}_actor_rls ON public.{table} "
            f"AS PERMISSIVE FOR ALL TO PUBLIC USING ({actor}) WITH CHECK ({actor})"
        )
        op.execute(f"REVOKE ALL PRIVILEGES ON TABLE public.{table} FROM PUBLIC")
        op.execute(f"""
            DO $$ BEGIN
                IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
                    REVOKE ALL PRIVILEGES ON TABLE public.{table} FROM anon;
                END IF;
                IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
                    REVOKE ALL PRIVILEGES ON TABLE public.{table} FROM authenticated;
                END IF;
                IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'gust_app_runtime') THEN
                    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.{table} TO gust_app_runtime;
                END IF;
            END $$;
        """)


def downgrade() -> None:
    # Retain encrypted APNs installation bindings, AI preferences, and capture replay receipts
    # rather than dropping user state during an application rollback (matches 0019 and 0020).
    return
