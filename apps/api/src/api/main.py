import os
from collections.abc import AsyncGenerator, MutableMapping
from contextlib import asynccontextmanager
from typing import Any

from env.api import env as http_env
from env.logging import env as logging_env
from env.mistral import env as mistral_env
from env.telemetry import env as telemetry_env
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from mistralai_capabilities.core.metrics import configure_metrics, shutdown_metrics
from mistralai_capabilities.core.tracing import TRACES_ENDPOINT, configure_tracing, shutdown_tracing
from mistralai_capabilities.fastapi.hooks import FastAPIHooks
from mistralai_capabilities.fastapi.openapi import operation_id
from mistralai_capabilities.fastapi.routing import create_api_router
from opentelemetry.instrumentation.httpx import HTTPX2ClientInstrumentor, HTTPXClientInstrumentor
from utils.logging import configure_logging
from utils.mistral import mistral_app_token, mistral_credential_configured
from utils.telemetry import configure_telemetry, shutdown_telemetry

from api.routers.api.internal.health import PROBE_PATHS

SEMCONV_OPT_IN = "OTEL_SEMCONV_STABILITY_OPT_IN"


def is_probe(scope: MutableMapping[str, Any]) -> bool:
    """Whether this request is a probe, which FastAPI then leaves out of its spans and metrics.

    Recorded, the probes would set a quiet API's request rate and latency percentiles.
    """
    return scope.get("path", "").removeprefix(scope.get("root_path", "")) in PROBE_PATHS


def opt_in_to_stable_http_semconv() -> None:
    """Add `http` to `OTEL_SEMCONV_STABILITY_OPT_IN`, a comma-separated list, unless it names an HTTP mode.

    The httpx instrumentor still defaults to the old HTTP semconv (`http.client.duration` in ms); `http`
    makes it record the stable `http.client.request.duration` in seconds. Other domains already listed
    (`database`, ...) are kept, and so is an explicit `http/dup`, which records both.
    """
    opt_in = {token.strip() for token in os.environ.get(SEMCONV_OPT_IN, "").split(",") if token.strip()}
    if not opt_in & {"http", "http/dup"}:
        os.environ[SEMCONV_OPT_IN] = ",".join(sorted(opt_in | {"http"}))


def create_app(*, hooks: FastAPIHooks | None = None) -> FastAPI:
    configure_logging(log_level=logging_env.log_level, log_format=logging_env.log_format)
    if telemetry_env.telemetry_enabled:
        configure_telemetry(
            endpoint=telemetry_env.telemetry_endpoint,
            api_key=mistral_env.mistral_api_key,
            service_name=telemetry_env.telemetry_service_name,
            export_timeout_seconds=telemetry_env.telemetry_export_timeout_seconds,
        )
    # FastAPI records its http.server.* metrics through the provider installed here.
    configure_metrics(endpoint=telemetry_env.otel_metrics_endpoint, service_name=telemetry_env.telemetry_service_name)
    # FastAPI's request spans, the httpx client spans and the Mistral SDK's, all in one trace, go to
    # Studio under the app's credential, once observability declares MISTRAL_OTLP_TRACES_ENDPOINT. Studio
    # ingests nothing without a credential, so nothing is sent; TELEMETRY_ENABLED=false (the tests set
    # it) sends nothing either.
    if telemetry_env.telemetry_enabled and mistral_credential_configured():
        configure_tracing(
            endpoint=os.environ.get(TRACES_ENDPOINT),
            service_name=telemetry_env.telemetry_service_name,
            token=mistral_app_token,
            export_timeout_seconds=telemetry_env.telemetry_export_timeout_seconds,
        )
    # http.client.* for outbound calls; the Mistral SDK sends through httpx2. The opt-in is read once
    # per process, on the first instrument(), so it is set before.
    opt_in_to_stable_http_semconv()
    for instrumentor in (HTTPXClientInstrumentor(), HTTPX2ClientInstrumentor()):
        if not instrumentor.is_instrumented_by_opentelemetry:
            instrumentor.instrument()

    manager = hooks if hooks is not None else FastAPIHooks.discover()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
        try:
            await manager.startup(app)
            yield
        finally:
            # Hooks first, so their shutdown logs still export; telemetry last, even if one raises.
            try:
                await manager.shutdown(app)
            finally:
                try:
                    shutdown_metrics()
                finally:
                    try:
                        shutdown_tracing()
                    finally:
                        shutdown_telemetry()

    # FastAPI 0.142+ logs every unhandled exception, stack trace included, to the global OTel logger
    # provider. That provider exports to TELEMETRY_ENDPOINT, which takes evaluation results only, so
    # keep the API's own error logs out of it.
    # Studio HTTP connectors import this spec and name each MCP tool after its operationId.
    app = FastAPI(
        lifespan=lifespan,
        telemetry={"logs": False, "exclude": is_probe},
        generate_unique_id_function=operation_id,
    )
    app.state.fastapi_hooks = manager
    manager.configure(app)
    app.include_router(create_api_router("api.routers"))
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[http_env.cors_origin],
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["*"],
    )
    return app


app = create_app()
