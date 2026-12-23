"""Security guardrails, rate limiting, and HTTP hardening for public demo deployments."""

from __future__ import annotations

import math
import os
import time
from dataclasses import dataclass
from threading import Lock
from typing import Any

from fastapi import Request
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from emg_export.edf_io import EDFRecording

_TRUTHY = {"1", "true", "yes", "on"}
_DOCS_PATHS = ("/docs", "/redoc", "/openapi.json")


def _parse_bool_env(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in _TRUTHY


def _parse_int_env(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    return max(0, int(raw))


def _parse_float_env(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    return max(0.0, float(raw))


@dataclass(frozen=True)
class PublicDemoConfig:
    """Runtime security and resource-bound configuration for the FastAPI gateway."""

    public_demo_mode: bool = False
    rate_limit_per_min: int = 0
    max_upload_bytes: int = 25 * 1024 * 1024
    max_duration_sec: float = 0.0
    max_total_samples: int = 0
    cors_origins: tuple[str, ...] = ()
    allow_iframe_embed: bool = False

    @classmethod
    def from_env(
        cls,
        *,
        public_demo_mode: bool | None = None,
        max_upload_bytes: int | None = None,
        rate_limit_per_min: int | None = None,
        max_duration_sec: float | None = None,
        max_total_samples: int | None = None,
    ) -> PublicDemoConfig:
        is_public = (
            public_demo_mode
            if public_demo_mode is not None
            else _parse_bool_env("EMG_PUBLIC_DEMO_MODE", default=False)
        )
        default_upload = 5 * 1024 * 1024 if is_public else 25 * 1024 * 1024
        default_rate = 30 if is_public else 0
        default_duration = 60.0 if is_public else 0.0
        default_samples = 2_000_000 if is_public else 0

        raw_origins = os.getenv("EMG_CORS_ORIGINS", "")
        origins = tuple(o.strip() for o in raw_origins.split(",") if o.strip())

        return cls(
            public_demo_mode=is_public,
            rate_limit_per_min=(
                rate_limit_per_min
                if rate_limit_per_min is not None
                else _parse_int_env("EMG_RATE_LIMIT_PER_MIN", default_rate)
            ),
            max_upload_bytes=(
                max_upload_bytes
                if max_upload_bytes is not None
                else _parse_int_env("EMG_MAX_UPLOAD_BYTES", default_upload)
            ),
            max_duration_sec=(
                max_duration_sec
                if max_duration_sec is not None
                else _parse_float_env("EMG_MAX_DURATION_SEC", default_duration)
            ),
            max_total_samples=(
                max_total_samples
                if max_total_samples is not None
                else _parse_int_env("EMG_MAX_TOTAL_SAMPLES", default_samples)
            ),
            cors_origins=origins,
            allow_iframe_embed=_parse_bool_env("EMG_ALLOW_IFRAME_EMBED", default=is_public),
        )


def validate_recording_limits(recording: EDFRecording, config: PublicDemoConfig) -> None:
    """Reject recordings exceeding configured duration or total-sample resource caps."""
    if config.max_duration_sec > 0 and recording.duration_sec > config.max_duration_sec:
        raise ValueError(
            f"Recording duration ({recording.duration_sec:.1f}s) exceeds maximum allowed "
            f"{config.max_duration_sec:.1f}s in public demo mode."
        )
    if config.max_total_samples > 0:
        total_samples = sum(len(sig) for sig in recording.signals.values())
        if total_samples > config.max_total_samples:
            raise ValueError(
                f"Recording contains {total_samples:,} samples, exceeding maximum allowed "
                f"{config.max_total_samples:,} samples in public demo mode."
            )


def extract_client_ip(request: Request) -> str:
    """Extract client IP safely, preferring the first X-Forwarded-For hop behind proxies."""
    xff = request.headers.get("x-forwarded-for")
    if xff:
        first_hop = xff.split(",")[0].strip()
        if first_hop:
            return first_hop[:64]
    if request.client and request.client.host:
        return request.client.host
    return "unknown"


class TokenBucketRateLimiter:
    """Thread-safe, bounded-memory per-IP token-bucket rate limiter."""

    def __init__(self, requests_per_minute: int, *, max_clients: int = 2048) -> None:
        self.requests_per_minute = max(0, int(requests_per_minute))
        self.capacity = float(self.requests_per_minute)
        self.refill_rate = self.capacity / 60.0 if self.requests_per_minute > 0 else 0.0
        self.max_clients = max(64, int(max_clients))
        self._lock = Lock()
        self._buckets: dict[str, tuple[float, float]] = {}

    def allow(self, key: str) -> tuple[bool, int]:
        """Return `(allowed, retry_after_seconds)` for the given client key."""
        if self.requests_per_minute <= 0:
            return True, 0

        now = time.monotonic()
        with self._lock:
            if len(self._buckets) >= self.max_clients and key not in self._buckets:
                # Evict oldest buckets so spoofed IPs cannot grow memory unboundedly.
                stale_cutoff = now - 120.0
                stale_keys = [k for k, (_, ts) in self._buckets.items() if ts < stale_cutoff]
                for stale in stale_keys:
                    del self._buckets[stale]
                if len(self._buckets) >= self.max_clients:
                    oldest_key = min(self._buckets, key=lambda k: self._buckets[k][1])
                    del self._buckets[oldest_key]

            tokens, last_ts = self._buckets.get(key, (self.capacity, now))
            elapsed = max(0.0, now - last_ts)
            tokens = min(self.capacity, tokens + elapsed * self.refill_rate)

            if tokens >= 1.0:
                self._buckets[key] = (tokens - 1.0, now)
                return True, 0

            self._buckets[key] = (tokens, now)
            wait_sec = max(1, int(math.ceil((1.0 - tokens) / self.refill_rate)))
            return False, wait_sec


class SecurityHeadersMiddleware:
    """Pure ASGI middleware applying strict CSP and defensive HTTP security headers."""

    def __init__(self, app: ASGIApp, *, allow_iframe_embed: bool = False) -> None:
        self.app = app
        frame_ancestors = (
            "'self' https://huggingface.co https://*.hf.space" if allow_iframe_embed else "'none'"
        )
        self._strict_csp = (
            "default-src 'self'; "
            "script-src 'self'; "
            "style-src 'self'; "
            "img-src 'self' data:; "
            "font-src 'self'; "
            "connect-src 'self'; "
            "object-src 'none'; "
            "base-uri 'none'; "
            "form-action 'self'; "
            f"frame-ancestors {frame_ancestors}"
        )
        self._docs_csp = (
            "default-src 'self' https://cdn.jsdelivr.net; "
            "script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
            "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
            "img-src 'self' data: https://fastapi.tiangolo.com; "
            "object-src 'none'; "
            "base-uri 'none'; "
            f"frame-ancestors {frame_ancestors}"
        )
        self._base_headers: list[tuple[bytes, bytes]] = [
            (b"x-content-type-options", b"nosniff"),
            (b"referrer-policy", b"no-referrer"),
            (b"permissions-policy", b"camera=(), microphone=(), geolocation=()"),
            (b"cross-origin-opener-policy", b"same-origin"),
        ]
        if not allow_iframe_embed:
            self._base_headers.append((b"x-frame-options", b"DENY"))

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        path: str = scope.get("path", "")
        csp = self._docs_csp if path.startswith(_DOCS_PATHS) else self._strict_csp
        csp_header = (b"content-security-policy", csp.encode("ascii"))

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                raw_headers: list[tuple[bytes, bytes]] = list(message.get("headers", []))
                existing = {k.lower() for k, _ in raw_headers}
                for key, val in self._base_headers:
                    if key not in existing:
                        raw_headers.append((key, val))
                if b"content-security-policy" not in existing:
                    raw_headers.append(csp_header)
                message = {**message, "headers": raw_headers}
            await send(message)

        await self.app(scope, receive, send_with_headers)


def redact_header_for_public_demo(header: dict[str, Any], *, is_preset: bool) -> dict[str, Any]:
    """Redact patient identifiers on user-uploaded EDF headers in public demo mode."""
    if is_preset:
        return header
    redacted = dict(header)
    redacted["patient_id"] = "[REDACTED]"
    return redacted
