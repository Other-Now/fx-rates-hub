"""Observability for the ingester: JSON logs carrying the trace id, OTLP traces, Prometheus metrics."""
from __future__ import annotations

import json
import logging
import os
import sys
import time

from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from prometheus_client import Counter, Gauge

tracer = trace.get_tracer("fxhub.ingest")

RUNS = Counter("fx_ingest_runs_total", "Ingest runs by outcome", ["provider", "status"])
ROWS = Counter("fx_ingest_rows_inserted_total", "Rate rows appended (new values and restatements)", ["provider"])
REJECTED = Counter("fx_rejected_payloads_total", "Payloads refused by validation", ["provider"])
STALE = Gauge("fx_provider_stale", "1 if no payload was accepted within the provider's stale_after window", ["provider"])
LAST_SUCCESS = Gauge("fx_provider_last_success_timestamp_seconds", "Unix time of the last accepted payload", ["provider"])
RECON_DIFF = Gauge("fx_recon_max_diff_bps", "Largest cross-provider difference in the last reconciliation", ["quote"])
RECON_BREACHES = Counter("fx_recon_breaches_total", "Cross-provider differences above threshold")

_STD = set(vars(logging.LogRecord("", 0, "", 0, "", (), None))) | {"message", "asctime"}


class JsonFormatter(logging.Formatter):
    def format(self, r: logging.LogRecord) -> str:
        doc = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(r.created)) + f".{int(r.msecs):03d}Z",
               "level": r.levelname, "logger": r.name, "msg": r.getMessage(), "service": "fxhub-ingest"}
        ctx = trace.get_current_span().get_span_context()
        if ctx.is_valid:
            doc["trace_id"], doc["span_id"] = f"{ctx.trace_id:032x}", f"{ctx.span_id:016x}"
        doc.update({k: v for k, v in vars(r).items() if k not in _STD})
        if r.exc_info:
            doc["exc"] = self.formatException(r.exc_info)
        return json.dumps(doc, default=str)


def setup(service: str = "fxhub-ingest") -> None:
    h = logging.StreamHandler(sys.stderr)          # stdout is reserved for command output (JSON)
    h.setFormatter(JsonFormatter())
    logging.basicConfig(level=os.environ.get("FXHUB_LOG_LEVEL", "INFO"), handlers=[h], force=True)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    if os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT"):
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
        tp = TracerProvider(resource=Resource.create({"service.name": service}))
        tp.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
        trace.set_tracer_provider(tp)


def shutdown() -> None:
    tp = trace.get_tracer_provider()
    if hasattr(tp, "shutdown"):
        tp.shutdown()
