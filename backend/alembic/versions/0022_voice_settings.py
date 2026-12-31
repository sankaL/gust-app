"""Add voice settings and per-capture transcription usage."""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0022_voice_settings"
down_revision = "0021_ios_capture_delivery"
branch_labels = None
depends_on = None


def upgrade() -> None:
    is_pg = op.get_bind().dialect.name == "postgresql"
    schema = "public" if is_pg else None
    if is_pg:
        op.execute("SET LOCAL lock_timeout = '5s'")
    # Nullable with no default: no table rewrite, and the previous release ignores them.
    op.add_column("ai_preferences", sa.Column("voice_settings", sa.JSON()), schema=schema)
    for column in (
        sa.Column("transcription_model", sa.Text()),
        sa.Column("transcription_fallback_reason", sa.Text()),
        sa.Column("transcription_request_count", sa.SmallInteger()),
        sa.Column("transcription_cost_usd", sa.Float()),
        sa.Column("audio_duration_ms", sa.Integer()),
    ):
        op.add_column("captures", column, schema=schema)


def downgrade() -> None:
    # Keep the owner's saved words and capture receipts during an application rollback
    # (matches 0019 to 0021).
    return
