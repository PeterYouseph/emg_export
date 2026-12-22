"""OpenTelemetry-compatible tracing and in-memory telemetry for biomedical EMG workflows.

Uses the official OpenTelemetry SDK when `emg-export[otel]` is installed, while always
maintaining a lightweight in-process span recorder so MCP/API telemetry and regression
tests work out-of-the-box with zero external infrastructure.
"""

from __future__ import annotations

import json
import os
import secrets
import sys
import time
from collections import deque
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from threading import Lock
from typing import Any

try:
    from opentelemetry import trace as _otel_trace
    from opentelemetry.sdk.resources import Resource as _OtelResource
    from opentelemetry.sdk.trace import TracerProvider as _OtelTracerProvider
    from opentelemetry.sdk.trace.export import (
        BatchSpanProcessor as _OtelBatchSpanProcessor,
    )
    from opentelemetry.sdk.trace.export import (
        ConsoleSpanExporter as _OtelConsoleSpanExporter,
    )
    from opentelemetry.sdk.trace.export import (
        SimpleSpanProcessor as _OtelSimpleSpanProcessor,
    )

    otel_trace: Any = _otel_trace
    Resource: Any = _OtelResource
    TracerProvider: Any = _OtelTracerProvider
    BatchSpanProcessor: Any = _OtelBatchSpanProcessor
    ConsoleSpanExporter: Any = _OtelConsoleSpanExporter
    SimpleSpanProcessor: Any = _OtelSimpleSpanProcessor
    _OTEL_AVAILABLE = True
except ImportError:  # pragma: no cover - exercised when optional [otel] extra is not installed
    otel_trace = None
    Resource = None
    TracerProvider = None
    BatchSpanProcessor = None
    ConsoleSpanExporter = None
    SimpleSpanProcessor = None
    _OTEL_AVAILABLE = False

ScalarAttr = str | int | float | bool


@dataclass(frozen=True)
class RecordedSpan:
    """Structured telemetry span captured for observability and eval inspection."""

    name: str
    trace_id: str
    span_id: str
    duration_ms: float
    status: str
    attributes: dict[str, ScalarAttr] = field(default_factory=dict)
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class TelemetryManager:
    """Coordinates optional OpenTelemetry export and bounded in-process span recording."""

    def __init__(self, service_name: str = "emg-export", max_spans: int = 500) -> None:
        self.service_name = service_name
        self._lock = Lock()
        self._spans: deque[RecordedSpan] = deque(maxlen=max_spans)
        self._otel_configured = False
        self._exporter_mode = os.getenv("EMG_OTEL_EXPORTER", "memory").strip().lower()
        self._configure_otel_if_requested()

    @property
    def otel_sdk_available(self) -> bool:
        return _OTEL_AVAILABLE

    @property
    def exporter_mode(self) -> str:
        return self._exporter_mode

    def _configure_otel_if_requested(self) -> None:
        if not _OTEL_AVAILABLE or self._otel_configured:
            return
        if self._exporter_mode not in {"console", "otlp"}:
            return

        provider = TracerProvider(resource=Resource.create({"service.name": self.service_name}))
        if self._exporter_mode == "console":
            provider.add_span_processor(SimpleSpanProcessor(ConsoleSpanExporter(out=sys.stderr)))
        elif self._exporter_mode == "otlp":
            try:
                from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

                endpoint = os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT")
                exporter = OTLPSpanExporter(endpoint=endpoint) if endpoint else OTLPSpanExporter()
                provider.add_span_processor(BatchSpanProcessor(exporter))
            except ImportError:
                provider.add_span_processor(
                    SimpleSpanProcessor(ConsoleSpanExporter(out=sys.stderr))
                )

        otel_trace.set_tracer_provider(provider)
        self._otel_configured = True

    def reset(self) -> None:
        """Clear recorded in-process spans (useful in tests and eval runs)."""
        with self._lock:
            self._spans.clear()

    def recent_spans(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock:
            items = list(self._spans)[-max(1, limit) :]
        return [s.to_dict() for s in items]

    def summary(self) -> dict[str, Any]:
        """Compute aggregate latency, tool-call counts, and QC verdict distribution."""
        with self._lock:
            spans = list(self._spans)

        tool_counts: dict[str, int] = {}
        tool_latencies: dict[str, list[float]] = {}
        qc_verdicts: dict[str, int] = {"PASS": 0, "WARN": 0, "FAIL": 0}
        error_count = 0

        for span in spans:
            if span.status == "ERROR":
                error_count += 1
            tool = span.attributes.get("emg.tool")
            if isinstance(tool, str):
                tool_counts[tool] = tool_counts.get(tool, 0) + 1
                tool_latencies.setdefault(tool, []).append(span.duration_ms)
            verdict = span.attributes.get("emg.qc.status")
            if isinstance(verdict, str) and verdict in qc_verdicts:
                qc_verdicts[verdict] += 1

        latency_by_tool: dict[str, dict[str, float]] = {}
        for tool, values in tool_latencies.items():
            ordered = sorted(values)
            p95_idx = min(len(ordered) - 1, max(0, int(round(0.95 * (len(ordered) - 1)))))
            latency_by_tool[tool] = {
                "avg_ms": round(sum(ordered) / len(ordered), 3),
                "p95_ms": round(ordered[p95_idx], 3),
                "max_ms": round(ordered[-1], 3),
            }

        return {
            "service": self.service_name,
            "otel_sdk_available": self.otel_sdk_available,
            "exporter_mode": self._exporter_mode,
            "total_spans": len(spans),
            "error_spans": error_count,
            "tool_call_counts": tool_counts,
            "qc_verdicts": qc_verdicts,
            "latency_by_tool_ms": latency_by_tool,
        }

    @contextmanager
    def span(
        self,
        name: str,
        attributes: dict[str, ScalarAttr] | None = None,
    ) -> Iterator[dict[str, ScalarAttr]]:
        """Record an OpenTelemetry-compatible span and capture duration, attributes, and status."""
        attrs: dict[str, ScalarAttr] = dict(attributes or {})
        start = time.perf_counter()
        status = "OK"
        error_msg: str | None = None

        if _OTEL_AVAILABLE and otel_trace is not None:
            tracer = otel_trace.get_tracer(self.service_name)
            with tracer.start_as_current_span(name) as otel_span:
                for key, val in attrs.items():
                    otel_span.set_attribute(key, val)
                ctx = otel_span.get_span_context()
                trace_id = f"{ctx.trace_id:032x}" if ctx.trace_id else secrets.token_hex(16)
                span_id = f"{ctx.span_id:016x}" if ctx.span_id else secrets.token_hex(8)
                try:
                    yield attrs
                except Exception as exc:
                    status = "ERROR"
                    error_msg = f"{type(exc).__name__}: {exc}"
                    otel_span.record_exception(exc)
                    raise
                finally:
                    for key, val in attrs.items():
                        otel_span.set_attribute(key, val)
                    duration_ms = round((time.perf_counter() - start) * 1000.0, 3)
                    self._record(
                        RecordedSpan(
                            name=name,
                            trace_id=trace_id,
                            span_id=span_id,
                            duration_ms=duration_ms,
                            status=status,
                            attributes=attrs,
                            error=error_msg,
                        )
                    )
        else:
            trace_id = secrets.token_hex(16)
            span_id = secrets.token_hex(8)
            try:
                yield attrs
            except Exception as exc:
                status = "ERROR"
                error_msg = f"{type(exc).__name__}: {exc}"
                raise
            finally:
                duration_ms = round((time.perf_counter() - start) * 1000.0, 3)
                recorded = RecordedSpan(
                    name=name,
                    trace_id=trace_id,
                    span_id=span_id,
                    duration_ms=duration_ms,
                    status=status,
                    attributes=attrs,
                    error=error_msg,
                )
                self._record(recorded)
                if self._exporter_mode == "console":
                    sys.stderr.write(json.dumps(recorded.to_dict()) + "\n")

    def _record(self, span: RecordedSpan) -> None:
        with self._lock:
            self._spans.append(span)


telemetry = TelemetryManager()
