"""The scanner's own HTTP endpoints: ``/health`` and ``/metrics`` (port 8080).

``/health`` answers 200 while the scanner works: its heartbeat reaches the
database and its main loop is not stuck. It answers 503 otherwise, so a
Kubernetes liveness probe restarts a wedged scanner. With ``HEALTH_DEBUG``
the body also carries the scanner state.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse, Response
from starlette.routing import Route

from . import config, metrics

HealthSource = Callable[[], tuple[bool, Mapping[str, Any]]]


def create_app(health: HealthSource) -> Starlette:
    """``health()`` returns ``(ok, details)``."""

    async def health_endpoint(request: Request) -> Response:
        ok, details = health()
        body: dict[str, Any] = {"ok": ok}
        if config.HEALTH_DEBUG:
            body.update(details)
        else:
            body["reason"] = details.get("reason")
        return JSONResponse(body, status_code=200 if ok else 503)

    async def metrics_endpoint(request: Request) -> Response:
        return Response(
            generate_latest(metrics.REGISTRY), media_type=CONTENT_TYPE_LATEST
        )

    async def not_found(request: Request) -> Response:
        return PlainTextResponse("Not Found", status_code=404)

    return Starlette(
        routes=[
            Route("/health", health_endpoint, methods=["GET", "HEAD"]),
            Route("/metrics", metrics_endpoint, methods=["GET"]),
            Route("/", not_found),
        ]
    )
