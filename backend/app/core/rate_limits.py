from __future__ import annotations

import re
import threading
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from starlette.requests import Request

from app.core.concurrency import run_blocking
from app.core.request_security import client_ip_for_request
from app.core.settings import Settings
from app.core.timing import timed_stage
from app.db.engine import connection_scope
from app.db.repositories import delete_expired_rate_limit_counters, increment_rate_limit_counter

_CAPTURE_SUBMIT_PATH = re.compile(r"^/captures/[^/]+/submit$")
MCP_ENDPOINT_PATH = "/mcp"
MCP_METADATA_PATH = "/.well-known/oauth-protected-resource/mcp"
# Expired rate-limit rows only need periodic sweeping; deleting on every request adds an extra
# DB write round trip to every hot-path API call.
_EXPIRED_CLEANUP_INTERVAL_SECONDS = 60.0


def is_mcp_path(path: str) -> bool:
    return path in {MCP_ENDPOINT_PATH, MCP_METADATA_PATH}


@dataclass(frozen=True)
class RateLimitWindow:
    limit: int
    window_seconds: int


@dataclass(frozen=True)
class RateLimitPolicy:
    scope: str
    user_windows: tuple[RateLimitWindow, ...] = ()
    ip_windows: tuple[RateLimitWindow, ...] = ()
    primary_subject: str = "ip"


@dataclass(frozen=True)
class RateLimitState:
    limit: int
    remaining: int
    reset_epoch: int
    retry_after: int | None = None

    def as_headers(self, *, include_retry_after: bool) -> dict[str, str]:
        headers = {
            "X-RateLimit-Limit": str(self.limit),
            "X-RateLimit-Remaining": str(self.remaining),
            "X-RateLimit-Reset": str(self.reset_epoch),
        }
        if include_retry_after and self.retry_after is not None:
            headers["Retry-After"] = str(self.retry_after)
        return headers


@dataclass(frozen=True)
class RateLimitEvaluation:
    exceeded: bool
    headers: dict[str, str]


class RequestRateLimiter:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._cleanup_lock = threading.Lock()
        self._last_cleanup_monotonic = 0.0
        self.auth_entry_ip = _parse_windows(settings.rate_limit_auth_entry_ip)
        self.capture_voice_user = _parse_windows(settings.rate_limit_capture_voice_user)
        self.capture_voice_ip = _parse_windows(settings.rate_limit_capture_voice_ip)
        self.capture_text_user = _parse_windows(settings.rate_limit_capture_text_user)
        self.capture_text_ip = _parse_windows(settings.rate_limit_capture_text_ip)
        self.capture_submit_user = _parse_windows(settings.rate_limit_capture_submit_user)
        self.capture_submit_ip = _parse_windows(settings.rate_limit_capture_submit_ip)
        self.authenticated_write_user = _parse_windows(settings.rate_limit_authenticated_write_user)
        self.authenticated_get_user = _parse_windows(settings.rate_limit_authenticated_get_user)
        self.public_get_ip = _parse_windows(settings.rate_limit_public_get_ip)
        self.unauthenticated_write_ip = _parse_windows(settings.rate_limit_unauthenticated_write_ip)
        self.mcp_ip = _parse_windows(settings.rate_limit_mcp_ip)
        self.mcp_read_token = _parse_windows(settings.rate_limit_mcp_read_token)
        self.mcp_write_token = _parse_windows(settings.rate_limit_mcp_write_token)

    async def evaluate_ip_request(
        self,
        *,
        request: Request,
    ) -> RateLimitEvaluation | None:
        if request.method == "OPTIONS":
            return None

        policy = self._resolve_ip_policy(request=request)
        if policy is None:
            return None
        with timed_stage("ratelimit.ip"):
            return await run_blocking(
                self._evaluate_policy,
                request=request,
                policy=policy,
                user_id=None,
                cleanup_expired=True,
            )

    async def evaluate_user_request(
        self,
        *,
        request: Request,
        user_id: str,
    ) -> RateLimitEvaluation | None:
        if request.method == "OPTIONS":
            return None

        policy = self._resolve_user_policy(request=request)
        if policy is None:
            return None
        with timed_stage("ratelimit.user"):
            return await run_blocking(
                self._evaluate_policy,
                request=request,
                policy=policy,
                user_id=user_id,
                cleanup_expired=False,
            )

    def evaluate_mcp_token_call(self, *, token_id: str, write: bool) -> RateLimitEvaluation:
        """Count one MCP tool call against its token. Every MCP call is a POST, so reads and
        writes are told apart here, by tool, instead of by HTTP method. Blocking: call it from
        a worker thread."""
        scope = "mcp_write" if write else "mcp_read"
        windows = self.mcp_write_token if write else self.mcp_read_token
        now = datetime.now(UTC)
        with connection_scope(self.settings.database_url) as connection:
            primary_state, exceeded_state = self._evaluate_subject(
                connection=connection,
                scope=scope,
                subject_key=f"token:{token_id}",
                windows=windows,
                now=now,
            )
        if exceeded_state is not None:
            return RateLimitEvaluation(
                exceeded=True,
                headers=exceeded_state.as_headers(include_retry_after=True),
            )
        return RateLimitEvaluation(
            exceeded=False,
            headers=primary_state.as_headers(include_retry_after=False),
        )

    async def evaluate_ip_and_user_request(
        self,
        *,
        request: Request,
        user_id: str,
    ) -> tuple[RateLimitEvaluation | None, RateLimitEvaluation | None]:
        """Evaluate IP and user rate-limit policies in a single DB connection/transaction.

        Saves an entire TCP+TLS+Postgres handshake on NullPool deployments while preserving
        fail-fast IP rate-limit ordering and distinct Server-Timing stages.
        """
        if request.method == "OPTIONS":
            return None, None

        ip_policy = self._resolve_ip_policy(request=request)
        user_policy = self._resolve_user_policy(request=request)
        if ip_policy is None and user_policy is None:
            return None, None

        return await run_blocking(
            self._evaluate_combined_policies,
            request=request,
            ip_policy=ip_policy,
            user_policy=user_policy,
            user_id=user_id,
        )

    def _should_cleanup_expired(self) -> bool:
        now_monotonic = time.monotonic()
        with self._cleanup_lock:
            if (
                self._last_cleanup_monotonic != 0.0
                and (now_monotonic - self._last_cleanup_monotonic)
                < _EXPIRED_CLEANUP_INTERVAL_SECONDS
            ):
                return False
            self._last_cleanup_monotonic = now_monotonic
            return True

    def _evaluate_combined_policies(
        self,
        *,
        request: Request,
        ip_policy: RateLimitPolicy | None,
        user_policy: RateLimitPolicy | None,
        user_id: str,
    ) -> tuple[RateLimitEvaluation | None, RateLimitEvaluation | None]:
        now = datetime.now(UTC)
        client_ip = client_ip_for_request(request, self.settings)
        should_cleanup = ip_policy is not None and self._should_cleanup_expired()

        ip_evaluation: RateLimitEvaluation | None = None
        user_evaluation: RateLimitEvaluation | None = None

        with connection_scope(self.settings.database_url) as connection:
            if ip_policy is not None:
                with timed_stage("ratelimit.ip"):
                    if should_cleanup:
                        delete_expired_rate_limit_counters(connection, now=now, limit=500)
                    ip_evaluation = self._evaluate_policy_on_connection(
                        connection=connection,
                        client_ip=client_ip,
                        policy=ip_policy,
                        user_id=None,
                        now=now,
                    )
                if ip_evaluation is not None and ip_evaluation.exceeded:
                    return ip_evaluation, None

            if user_policy is not None:
                with timed_stage("ratelimit.user"):
                    user_evaluation = self._evaluate_policy_on_connection(
                        connection=connection,
                        client_ip=client_ip,
                        policy=user_policy,
                        user_id=user_id,
                        now=now,
                    )

        return ip_evaluation, user_evaluation

    def _evaluate_policy(
        self,
        *,
        request: Request,
        policy: RateLimitPolicy,
        user_id: str | None,
        cleanup_expired: bool,
    ) -> RateLimitEvaluation | None:
        now = datetime.now(UTC)
        client_ip = client_ip_for_request(request, self.settings)
        should_cleanup = cleanup_expired and self._should_cleanup_expired()

        with connection_scope(self.settings.database_url) as connection:
            if should_cleanup:
                delete_expired_rate_limit_counters(connection, now=now, limit=500)
            return self._evaluate_policy_on_connection(
                connection=connection,
                client_ip=client_ip,
                policy=policy,
                user_id=user_id,
                now=now,
            )

    def _evaluate_policy_on_connection(
        self,
        *,
        connection,
        client_ip: str,
        policy: RateLimitPolicy,
        user_id: str | None,
        now: datetime,
    ) -> RateLimitEvaluation | None:
        primary_state: RateLimitState | None = None
        exceeded_state: RateLimitState | None = None

        if policy.user_windows and user_id is not None:
            current_state = self._evaluate_subject(
                connection=connection,
                scope=policy.scope,
                subject_key=f"user:{user_id}",
                windows=policy.user_windows,
                now=now,
            )
            if policy.primary_subject == "user":
                primary_state = current_state[0]
            if current_state[1] is not None:
                exceeded_state = current_state[1]

        if policy.ip_windows:
            current_state = self._evaluate_subject(
                connection=connection,
                scope=policy.scope,
                subject_key=f"ip:{client_ip}",
                windows=policy.ip_windows,
                now=now,
            )
            if primary_state is None or policy.primary_subject == "ip":
                primary_state = current_state[0]
            if exceeded_state is None and current_state[1] is not None:
                exceeded_state = current_state[1]

        if primary_state is None:
            return None
        if exceeded_state is not None:
            return RateLimitEvaluation(
                exceeded=True,
                headers=exceeded_state.as_headers(include_retry_after=True),
            )
        return RateLimitEvaluation(
            exceeded=False,
            headers=primary_state.as_headers(include_retry_after=False),
        )

    def _resolve_ip_policy(
        self,
        *,
        request: Request,
    ) -> RateLimitPolicy | None:
        path = request.url.path
        method = request.method.upper()

        if path == "/health":
            return None

        if path in {
            "/auth/session/login",
            "/auth/session/dev-login",
        }:
            return RateLimitPolicy(
                scope="auth_entry",
                ip_windows=self.auth_entry_ip,
                primary_subject="ip",
            )

        if method == "POST" and path == "/captures/voice":
            return RateLimitPolicy(
                scope="capture_voice",
                ip_windows=self.capture_voice_ip,
                primary_subject="ip",
            )

        if method == "POST" and path == "/captures/text":
            return RateLimitPolicy(
                scope="capture_text",
                ip_windows=self.capture_text_ip,
                primary_subject="ip",
            )

        if method == "POST" and _CAPTURE_SUBMIT_PATH.fullmatch(path):
            return RateLimitPolicy(
                scope="capture_submit",
                ip_windows=self.capture_submit_ip,
                primary_subject="ip",
            )

        if is_mcp_path(path):
            # Agents call from shared cloud IPs, so this is a loose flood gate. The per-token
            # limits inside each tool are the real control.
            return RateLimitPolicy(
                scope="mcp",
                ip_windows=self.mcp_ip,
                primary_subject="ip",
            )

        if method in {"GET", "HEAD"}:
            return RateLimitPolicy(
                scope="public_get",
                ip_windows=self.public_get_ip,
                primary_subject="ip",
            )

        if method in {"POST", "PUT", "PATCH", "DELETE"}:
            return RateLimitPolicy(
                scope="unauthenticated_write",
                ip_windows=self.unauthenticated_write_ip,
                primary_subject="ip",
            )

        return None

    def _resolve_user_policy(self, *, request: Request) -> RateLimitPolicy | None:
        path = request.url.path
        method = request.method.upper()

        if method == "POST" and path == "/captures/voice":
            windows = self.capture_voice_user
            scope = "capture_voice"
        elif method == "POST" and path == "/captures/text":
            windows = self.capture_text_user
            scope = "capture_text"
        elif method == "POST" and _CAPTURE_SUBMIT_PATH.fullmatch(path):
            windows = self.capture_submit_user
            scope = "capture_submit"
        elif method in {"GET", "HEAD"}:
            windows = self.authenticated_get_user
            scope = "authenticated_get"
        elif method in {"POST", "PUT", "PATCH", "DELETE"}:
            windows = self.authenticated_write_user
            scope = "authenticated_write"
        else:
            return None

        return RateLimitPolicy(
            scope=scope,
            user_windows=windows,
            primary_subject="user",
        )

    def _evaluate_subject(
        self,
        *,
        connection,
        scope: str,
        subject_key: str,
        windows: tuple[RateLimitWindow, ...],
        now: datetime,
    ) -> tuple[RateLimitState, RateLimitState | None]:
        primary_state: RateLimitState | None = None
        exceeded_state: RateLimitState | None = None

        for index, window in enumerate(windows):
            window_start = _window_start(now=now, window_seconds=window.window_seconds)
            reset_at = window_start + timedelta(seconds=window.window_seconds)
            request_count = increment_rate_limit_counter(
                connection,
                scope=scope,
                subject_key=subject_key,
                window_start=window_start,
                window_seconds=window.window_seconds,
                expires_at=reset_at,
            )
            remaining = max(window.limit - request_count, 0)
            retry_after = max(int((reset_at - now).total_seconds()), 1)
            state = RateLimitState(
                limit=window.limit,
                remaining=remaining,
                reset_epoch=int(reset_at.timestamp()),
                retry_after=retry_after,
            )
            if index == 0:
                primary_state = state
            if exceeded_state is None and request_count > window.limit:
                exceeded_state = state

        assert primary_state is not None
        return primary_state, exceeded_state


def _parse_windows(value: str) -> tuple[RateLimitWindow, ...]:
    windows: list[RateLimitWindow] = []
    for chunk in value.split(","):
        normalized = chunk.strip()
        if not normalized:
            continue
        limit_str, window_seconds_str = normalized.split("/", maxsplit=1)
        limit = int(limit_str.strip())
        window_seconds = int(window_seconds_str)
        if limit <= 0 or window_seconds <= 0:
            raise ValueError("Rate-limit windows must use positive limits and durations.")
        windows.append(RateLimitWindow(limit=limit, window_seconds=window_seconds))
    if not windows:
        raise ValueError("At least one rate-limit window is required.")
    return tuple(windows)


def _window_start(*, now: datetime, window_seconds: int) -> datetime:
    epoch_seconds = int(now.timestamp())
    start_epoch = epoch_seconds - (epoch_seconds % window_seconds)
    return datetime.fromtimestamp(start_epoch, tz=UTC)
