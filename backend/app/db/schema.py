from __future__ import annotations

import sqlalchemy as sa

metadata = sa.MetaData()

task_status = sa.Enum("open", "completed", name="task_status", native_enum=False)
capture_status = sa.Enum(
    "pending_transcription",
    "transcription_failed",
    "ready_for_review",
    "submitted",
    "extraction_failed",
    "completed",
    name="capture_status",
    native_enum=False,
)
reminder_status = sa.Enum(
    "pending",
    "claimed",
    "sent",
    "cancelled",
    "failed",
    name="reminder_status",
    native_enum=False,
)
digest_type = sa.Enum(
    "daily",
    "weekly",
    name="digest_type",
    native_enum=False,
)
digest_dispatch_status = sa.Enum(
    "sent",
    "failed",
    "skipped_empty",
    name="digest_dispatch_status",
    native_enum=False,
)
notification_channel = sa.Enum(
    "email", "pushover", "apple", name="notification_channel", native_enum=False
)
recurrence_frequency = sa.Enum(
    "daily",
    "weekly",
    "monthly",
    "yearly",
    name="recurrence_frequency",
    native_enum=False,
)

timestamp_default = sa.text("CURRENT_TIMESTAMP")

users = sa.Table(
    "users",
    metadata,
    sa.Column("id", sa.Uuid(as_uuid=False), primary_key=True),
    sa.Column("email", sa.Text(), nullable=False, unique=True),
    sa.Column("display_name", sa.Text(), nullable=True),
    sa.Column("timezone", sa.Text(), nullable=False),
    sa.Column("mcp_enabled", sa.Boolean(), nullable=False, server_default=sa.false()),
    sa.Column("mcp_enabled_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column(
        "created_at", sa.DateTime(timezone=True), nullable=False, server_default=timestamp_default
    ),
    sa.Column(
        "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=timestamp_default
    ),
)

notification_preferences = sa.Table(
    "notification_preferences",
    metadata,
    sa.Column("user_id", sa.Uuid(as_uuid=False), sa.ForeignKey("users.id"), primary_key=True),
    sa.Column("email_daily_enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
    sa.Column("email_weekly_enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
    sa.Column("pushover_enabled", sa.Boolean(), nullable=False, server_default=sa.false()),
    sa.Column(
        "pushover_task_reminders_enabled", sa.Boolean(), nullable=False, server_default=sa.false()
    ),
    sa.Column(
        "pushover_daily_digest_enabled", sa.Boolean(), nullable=False, server_default=sa.false()
    ),
    sa.Column(
        "pushover_weekly_digest_enabled", sa.Boolean(), nullable=False, server_default=sa.false()
    ),
    sa.Column("date_only_reminder_time", sa.Time(), nullable=False, server_default="08:00:00"),
    sa.Column("pushover_user_key_encrypted", sa.Text(), nullable=True),
    sa.Column("pushover_user_key_hint", sa.Text(), nullable=True),
    sa.Column("pushover_verified_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column("pushover_connection_error_code", sa.Text(), nullable=True),
    sa.Column(
        "created_at", sa.DateTime(timezone=True), nullable=False, server_default=timestamp_default
    ),
    sa.Column(
        "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=timestamp_default
    ),
)

allowed_users = sa.Table(
    "allowed_users",
    metadata,
    sa.Column("email", sa.Text(), primary_key=True),
    sa.Column(
        "created_at", sa.DateTime(timezone=True), nullable=False, server_default=timestamp_default
    ),
)

groups = sa.Table(
    "groups",
    metadata,
    sa.Column("id", sa.Uuid(as_uuid=False), primary_key=True),
    sa.Column("user_id", sa.Uuid(as_uuid=False), sa.ForeignKey("users.id"), nullable=False),
    sa.Column("name", sa.Text(), nullable=False),
    sa.Column("description", sa.Text(), nullable=True),
    sa.Column("is_system", sa.Boolean(), nullable=False, server_default=sa.false()),
    sa.Column("system_key", sa.Text(), nullable=True),
    sa.Column(
        "created_at", sa.DateTime(timezone=True), nullable=False, server_default=timestamp_default
    ),
    sa.Column(
        "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=timestamp_default
    ),
)

tasks = sa.Table(
    "tasks",
    metadata,
    sa.Column("id", sa.Uuid(as_uuid=False), primary_key=True),
    sa.Column("user_id", sa.Uuid(as_uuid=False), sa.ForeignKey("users.id"), nullable=False),
    sa.Column("group_id", sa.Uuid(as_uuid=False), sa.ForeignKey("groups.id"), nullable=False),
    sa.Column(
        "capture_id",
        sa.Uuid(as_uuid=False),
        sa.ForeignKey("captures.id", ondelete="SET NULL"),
        nullable=True,
    ),
    sa.Column("series_id", sa.Uuid(as_uuid=False), nullable=True),
    sa.Column("title", sa.Text(), nullable=False),
    sa.Column("description", sa.Text(), nullable=True),
    sa.Column("status", task_status, nullable=False, server_default="open"),
    sa.Column("needs_review", sa.Boolean(), nullable=False, server_default=sa.false()),
    sa.Column("due_date", sa.Date(), nullable=True),
    sa.Column("reminder_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column("reminder_date", sa.Date(), nullable=True),
    sa.Column("reminder_offset_minutes", sa.Integer(), nullable=True),
    sa.Column("recurrence_frequency", recurrence_frequency, nullable=True),
    sa.Column("recurrence_interval", sa.Integer(), nullable=True),
    sa.Column("recurrence_weekday", sa.SmallInteger(), nullable=True),
    sa.Column("recurrence_day_of_month", sa.SmallInteger(), nullable=True),
    sa.Column("recurrence_month", sa.SmallInteger(), nullable=True),
    sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column(
        "created_at", sa.DateTime(timezone=True), nullable=False, server_default=timestamp_default
    ),
    sa.Column(
        "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=timestamp_default
    ),
    sa.CheckConstraint("length(trim(title)) > 0", name="ck_tasks_title_not_blank"),
    sa.CheckConstraint(
        "(status = 'completed' AND completed_at IS NOT NULL) "
        "OR (status = 'open' AND completed_at IS NULL)",
        name="ck_tasks_completed_at_matches_status",
    ),
    sa.CheckConstraint(
        "(recurrence_frequency IS NULL AND recurrence_interval IS NULL "
        "AND recurrence_weekday IS NULL AND recurrence_day_of_month IS NULL "
        "AND recurrence_month IS NULL) "
        "OR (recurrence_interval = 1 AND ("
        "(recurrence_frequency = 'daily' AND recurrence_weekday IS NULL "
        "AND recurrence_day_of_month IS NULL AND recurrence_month IS NULL) "
        "OR (recurrence_frequency = 'weekly' AND recurrence_weekday IS NOT NULL "
        "AND recurrence_day_of_month IS NULL AND recurrence_month IS NULL) "
        "OR (recurrence_frequency = 'monthly' AND recurrence_weekday IS NULL "
        "AND recurrence_day_of_month IS NOT NULL AND recurrence_month IS NULL) "
        "OR (recurrence_frequency = 'yearly' AND recurrence_weekday IS NULL "
        "AND recurrence_day_of_month IS NOT NULL AND recurrence_month IS NOT NULL)))",
        name="ck_tasks_recurrence_shape",
    ),
    sa.CheckConstraint(
        "NOT (reminder_at IS NOT NULL AND reminder_date IS NOT NULL)",
        name="ck_tasks_reminder_precision",
    ),
)

subtasks = sa.Table(
    "subtasks",
    metadata,
    sa.Column("id", sa.Uuid(as_uuid=False), primary_key=True),
    sa.Column("task_id", sa.Uuid(as_uuid=False), sa.ForeignKey("tasks.id"), nullable=False),
    sa.Column("user_id", sa.Uuid(as_uuid=False), sa.ForeignKey("users.id"), nullable=False),
    sa.Column("title", sa.Text(), nullable=False),
    sa.Column("is_completed", sa.Boolean(), nullable=False, server_default=sa.false()),
    sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column(
        "created_at", sa.DateTime(timezone=True), nullable=False, server_default=timestamp_default
    ),
    sa.Column(
        "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=timestamp_default
    ),
    sa.CheckConstraint("length(trim(title)) > 0", name="ck_subtasks_title_not_blank"),
)

captures = sa.Table(
    "captures",
    metadata,
    sa.Column("id", sa.Uuid(as_uuid=False), primary_key=True),
    sa.Column("user_id", sa.Uuid(as_uuid=False), sa.ForeignKey("users.id"), nullable=False),
    sa.Column("input_type", sa.Text(), nullable=False),
    sa.Column("status", capture_status, nullable=False),
    sa.Column("source_text", sa.Text(), nullable=True),
    sa.Column("transcript_text", sa.Text(), nullable=True),
    sa.Column("transcript_edited_text", sa.Text(), nullable=True),
    sa.Column("transcription_provider", sa.Text(), nullable=True),
    sa.Column("transcription_latency_ms", sa.Integer(), nullable=True),
    sa.Column("transcription_model", sa.Text(), nullable=True),
    sa.Column("transcription_fallback_reason", sa.Text(), nullable=True),
    sa.Column("transcription_request_count", sa.SmallInteger(), nullable=True),
    sa.Column("transcription_cost_usd", sa.Float(), nullable=True),
    sa.Column("audio_duration_ms", sa.Integer(), nullable=True),
    sa.Column("extraction_attempt_count", sa.SmallInteger(), nullable=False, server_default="0"),
    sa.Column("tasks_created_count", sa.Integer(), nullable=False, server_default="0"),
    sa.Column("tasks_skipped_count", sa.Integer(), nullable=False, server_default="0"),
    sa.Column("error_code", sa.Text(), nullable=True),
    sa.Column("client_capture_id", sa.Uuid(as_uuid=False)),
    sa.Column("payload_fingerprint", sa.String(64)),
    sa.Column("ai_selection", sa.JSON()),
    sa.Column("processing_finished", sa.Boolean(), nullable=False, server_default=sa.false()),
    sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column(
        "created_at", sa.DateTime(timezone=True), nullable=False, server_default=timestamp_default
    ),
    sa.Column(
        "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=timestamp_default
    ),
)

extracted_tasks = sa.Table(
    "extracted_tasks",
    metadata,
    sa.Column("id", sa.Uuid(as_uuid=False), primary_key=True),
    sa.Column("user_id", sa.Uuid(as_uuid=False), sa.ForeignKey("users.id"), nullable=False),
    sa.Column("capture_id", sa.Uuid(as_uuid=False), sa.ForeignKey("captures.id"), nullable=False),
    sa.Column("title", sa.Text(), nullable=False),
    sa.Column("description", sa.Text(), nullable=True),
    sa.Column("group_id", sa.Uuid(as_uuid=False), sa.ForeignKey("groups.id"), nullable=False),
    sa.Column("group_name", sa.Text(), nullable=True),
    sa.Column("due_date", sa.Date(), nullable=True),
    sa.Column("reminder_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column("reminder_date", sa.Date(), nullable=True),
    sa.Column("recurrence_frequency", sa.Text(), nullable=True),
    sa.Column("recurrence_weekday", sa.SmallInteger(), nullable=True),
    sa.Column("recurrence_day_of_month", sa.SmallInteger(), nullable=True),
    sa.Column("recurrence_month", sa.SmallInteger(), nullable=True),
    sa.Column("top_confidence", sa.Float(), nullable=False),
    sa.Column("needs_review", sa.Boolean(), nullable=False, server_default=sa.false()),
    sa.Column("status", sa.Text(), nullable=False, server_default="'pending'"),
    # Ordered list of subtask titles extracted from the transcript.
    # Stored as a JSON array of strings; null when no subtasks were identified.
    sa.Column("subtask_titles", sa.JSON(), nullable=True),
    sa.Column(
        "created_at", sa.DateTime(timezone=True), nullable=False, server_default=timestamp_default
    ),
    sa.Column(
        "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=timestamp_default
    ),
    sa.CheckConstraint("length(trim(title)) > 0", name="ck_extracted_tasks_title_not_blank"),
    sa.CheckConstraint(
        "top_confidence >= 0.0 AND top_confidence <= 1.0",
        name="ck_extracted_tasks_confidence_range",
    ),
    sa.CheckConstraint(
        "NOT (reminder_at IS NOT NULL AND reminder_date IS NOT NULL)",
        name="ck_extracted_tasks_reminder_precision",
    ),
    sa.CheckConstraint(
        "status IN ('pending', 'approved', 'discarded')",
        name="ck_extracted_tasks_status_valid",
    ),
)

reminders = sa.Table(
    "reminders",
    metadata,
    sa.Column("id", sa.Uuid(as_uuid=False), primary_key=True),
    sa.Column("user_id", sa.Uuid(as_uuid=False), sa.ForeignKey("users.id"), nullable=False),
    sa.Column(
        "task_id", sa.Uuid(as_uuid=False), sa.ForeignKey("tasks.id"), nullable=False, unique=True
    ),
    sa.Column("scheduled_for", sa.DateTime(timezone=True), nullable=False),
    sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column("status", reminder_status, nullable=False),
    sa.Column("idempotency_key", sa.Text(), nullable=False, unique=True),
    sa.Column("claim_token", sa.Uuid(as_uuid=False), nullable=True),
    sa.Column("claimed_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column("claim_expires_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column("send_attempt_count", sa.Integer(), nullable=False, server_default="0"),
    sa.Column("last_error_code", sa.Text(), nullable=True),
    sa.Column("provider_message_id", sa.Text(), nullable=True),
    sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column("cancelled_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column(
        "created_at", sa.DateTime(timezone=True), nullable=False, server_default=timestamp_default
    ),
    sa.Column(
        "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=timestamp_default
    ),
)

digest_dispatches = sa.Table(
    "digest_dispatches",
    metadata,
    sa.Column("id", sa.Uuid(as_uuid=False), primary_key=True),
    sa.Column("user_id", sa.Uuid(as_uuid=False), sa.ForeignKey("users.id"), nullable=False),
    sa.Column("digest_type", digest_type, nullable=False),
    sa.Column("channel", notification_channel, nullable=False, server_default="email"),
    sa.Column("period_start_date", sa.Date(), nullable=False),
    sa.Column("period_end_date", sa.Date(), nullable=False),
    sa.Column("status", digest_dispatch_status, nullable=False),
    sa.Column("idempotency_key", sa.Text(), nullable=False, unique=True),
    sa.Column("provider_message_id", sa.Text(), nullable=True),
    sa.Column("last_error_code", sa.Text(), nullable=True),
    sa.Column("attempted_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column(
        "created_at", sa.DateTime(timezone=True), nullable=False, server_default=timestamp_default
    ),
    sa.Column(
        "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=timestamp_default
    ),
    sa.Column("retry_payload", sa.JSON(none_as_null=True)),
)

rate_limit_counters = sa.Table(
    "rate_limit_counters",
    metadata,
    sa.Column("scope", sa.Text(), primary_key=True),
    sa.Column("subject_key", sa.Text(), primary_key=True),
    sa.Column("window_start", sa.DateTime(timezone=True), primary_key=True),
    sa.Column("window_seconds", sa.Integer(), primary_key=True),
    sa.Column("request_count", sa.Integer(), nullable=False, server_default="0"),
    sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column(
        "created_at", sa.DateTime(timezone=True), nullable=False, server_default=timestamp_default
    ),
    sa.Column(
        "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=timestamp_default
    ),
    sa.CheckConstraint(
        "length(scope) BETWEEN 1 AND 100",
        name="ck_rate_limit_counters_scope_length",
    ),
    sa.CheckConstraint(
        "length(subject_key) BETWEEN 1 AND 300",
        name="ck_rate_limit_counters_subject_length",
    ),
    sa.CheckConstraint(
        "window_seconds > 0 OR (window_seconds = 0 AND scope LIKE 'action_lock:%')",
        name="ck_rate_limit_counters_valid_window",
    ),
    sa.CheckConstraint(
        "request_count >= 0",
        name="ck_rate_limit_counters_nonnegative_count",
    ),
)

mcp_access_tokens = sa.Table(
    "mcp_access_tokens",
    metadata,
    sa.Column("id", sa.Uuid(as_uuid=False), primary_key=True),
    sa.Column(
        "user_id",
        sa.Uuid(as_uuid=False),
        sa.ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    ),
    sa.Column("name", sa.String(length=60), nullable=False),
    sa.Column("token_prefix", sa.String(length=16), nullable=False),
    sa.Column("token_hash", sa.String(length=64), nullable=False, unique=True),
    sa.Column("access_level", sa.String(length=16), nullable=False),
    sa.Column(
        "created_at", sa.DateTime(timezone=True), nullable=False, server_default=timestamp_default
    ),
    sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
    sa.CheckConstraint(
        "access_level IN ('read', 'read_write')",
        name="ck_mcp_access_tokens_access_level",
    ),
    sa.CheckConstraint("length(trim(name)) > 0", name="ck_mcp_access_tokens_name_not_blank"),
    sa.CheckConstraint("length(token_hash) = 64", name="ck_mcp_access_tokens_hash_length"),
)

mcp_audit_events = sa.Table(
    "mcp_audit_events",
    metadata,
    sa.Column("id", sa.Uuid(as_uuid=False), primary_key=True),
    sa.Column(
        "user_id",
        sa.Uuid(as_uuid=False),
        sa.ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    ),
    sa.Column(
        "token_id",
        sa.Uuid(as_uuid=False),
        sa.ForeignKey("mcp_access_tokens.id", ondelete="CASCADE"),
        nullable=False,
    ),
    sa.Column("tool_name", sa.String(length=64), nullable=False),
    sa.Column("target_type", sa.String(length=16), nullable=True),
    sa.Column("target_id", sa.Uuid(as_uuid=False), nullable=True),
    # Batch creates record every created task ID here, as a JSON array of strings.
    sa.Column("target_ids", sa.JSON(), nullable=True),
    sa.Column("outcome", sa.String(length=16), nullable=False),
    sa.Column("error_code", sa.String(length=64), nullable=True),
    sa.Column("idempotency_key", sa.String(length=64), nullable=True),
    sa.Column(
        "created_at", sa.DateTime(timezone=True), nullable=False, server_default=timestamp_default
    ),
    sa.CheckConstraint(
        "outcome IN ('ok', 'error', 'denied')",
        name="ck_mcp_audit_events_outcome",
    ),
    sa.CheckConstraint(
        "target_type IS NULL OR target_type IN ('task', 'subtask', 'group')",
        name="ck_mcp_audit_events_target_type",
    ),
)

sa.Index(
    "uq_groups_user_lower_name",
    groups.c.user_id,
    sa.func.lower(groups.c.name),
    unique=True,
)
sa.Index(
    "uq_groups_user_system_key",
    groups.c.user_id,
    groups.c.system_key,
    unique=True,
    sqlite_where=groups.c.system_key.is_not(None),
)
sa.Index("ix_tasks_user_status_group", tasks.c.user_id, tasks.c.status, tasks.c.group_id)
sa.Index("ix_tasks_user_needs_review", tasks.c.user_id, tasks.c.needs_review)
sa.Index("ix_tasks_user_due_date", tasks.c.user_id, tasks.c.due_date)
sa.Index("ix_tasks_series_status", tasks.c.series_id, tasks.c.status)
sa.Index(
    "idx_tasks_completed_analytics",
    tasks.c.user_id,
    tasks.c.status,
    tasks.c.completed_at.desc(),
    tasks.c.id.desc(),
    postgresql_where=sa.and_(tasks.c.deleted_at.is_(None), tasks.c.completed_at.is_not(None)),
    sqlite_where=sa.and_(tasks.c.deleted_at.is_(None), tasks.c.completed_at.is_not(None)),
)
sa.Index("ix_subtasks_task_id", subtasks.c.task_id)
sa.Index("ix_captures_user_created_at", captures.c.user_id, captures.c.created_at.desc())
sa.Index("ix_captures_expires_at", captures.c.expires_at)
sa.Index("ix_reminders_status_scheduled_for", reminders.c.status, reminders.c.scheduled_for)
sa.Index("ix_reminders_status_next_attempt_at", reminders.c.status, reminders.c.next_attempt_at)
sa.Index("ix_reminders_claim_expires_at", reminders.c.claim_expires_at)
sa.Index(
    "uq_digest_dispatches_user_period",
    digest_dispatches.c.user_id,
    digest_dispatches.c.digest_type,
    digest_dispatches.c.period_start_date,
    digest_dispatches.c.period_end_date,
    digest_dispatches.c.channel,
    unique=True,
)
sa.Index(
    "ix_digest_dispatches_type_period",
    digest_dispatches.c.digest_type,
    digest_dispatches.c.period_start_date,
    digest_dispatches.c.period_end_date,
)
sa.Index("ix_extracted_tasks_user_id", extracted_tasks.c.user_id)
sa.Index("ix_extracted_tasks_capture_id", extracted_tasks.c.capture_id)
sa.Index("ix_extracted_tasks_user_status", extracted_tasks.c.user_id, extracted_tasks.c.status)
sa.Index("ix_rate_limit_counters_expires_at", rate_limit_counters.c.expires_at)
sa.Index(
    "ix_mcp_access_tokens_user_created_at",
    mcp_access_tokens.c.user_id,
    mcp_access_tokens.c.created_at.desc(),
)
sa.Index(
    "ix_mcp_audit_events_user_created_at",
    mcp_audit_events.c.user_id,
    mcp_audit_events.c.created_at.desc(),
)
sa.Index("ix_mcp_audit_events_created_at", mcp_audit_events.c.created_at)
sa.Index("ix_mcp_audit_events_token_id", mcp_audit_events.c.token_id)
sa.Index(
    "uq_mcp_audit_events_token_idempotency_key",
    mcp_audit_events.c.token_id,
    mcp_audit_events.c.idempotency_key,
    unique=True,
    postgresql_where=mcp_audit_events.c.idempotency_key.is_not(None),
    sqlite_where=mcp_audit_events.c.idempotency_key.is_not(None),
)

sa.Index(
    "uq_captures_owner_client_id",
    captures.c.user_id,
    captures.c.client_capture_id,
    unique=True,
    postgresql_where=captures.c.client_capture_id.is_not(None),
    sqlite_where=captures.c.client_capture_id.is_not(None),
)

ai_preferences = sa.Table(
    "ai_preferences",
    metadata,
    sa.Column(
        "user_id",
        sa.Uuid(as_uuid=False),
        sa.ForeignKey("users.id", ondelete="CASCADE"),
        primary_key=True,
    ),
    sa.Column("selection", sa.JSON(), nullable=False),
    sa.Column("voice_settings", sa.JSON(), nullable=True),
)

apple_installations = sa.Table(
    "apple_installations",
    metadata,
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
)
