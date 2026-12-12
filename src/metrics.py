"""Prometheus metrics of the scanner (served on ``/metrics``, prefix ``iks_``).

Counters and histograms are updated where things happen (IKEA requests,
scans, notifications); the gauges describing the database (available offers,
enabled products and stores) are refreshed after every scan by
:func:`refresh_gauges`.
"""

from __future__ import annotations

import time

from prometheus_client import CollectorRegistry, Counter, Gauge, Histogram, Info

from . import __version__

REGISTRY = CollectorRegistry(auto_describe=True)

BUILD_INFO = Info("iks_build", "Version of the running scanner", registry=REGISTRY)
BUILD_INFO.info({"version": __version__})

SCANS = Counter(
    "iks_scans",
    "Finished scans by trigger and status",
    ["trigger", "status"],
    registry=REGISTRY,
)
SCAN_DURATION = Histogram(
    "iks_scan_duration_seconds",
    "Duration of a scan",
    buckets=(1, 5, 10, 30, 60, 120, 300, 600, 1800),
    registry=REGISTRY,
)
IKEA_REQUESTS = Counter(
    "iks_ikea_requests",
    "HTTP requests to IKEA by endpoint and outcome",
    ["endpoint", "outcome"],
    registry=REGISTRY,
)
IKEA_REQUEST_DURATION = Histogram(
    "iks_ikea_request_duration_seconds",
    "Duration of an HTTP request to IKEA",
    ["endpoint"],
    buckets=(0.1, 0.25, 0.5, 1, 2, 5, 10, 30),
    registry=REGISTRY,
)
OFFERS_NEW = Counter(
    "iks_offers_new", "Offers seen for the first time", registry=REGISTRY
)
OFFERS_GONE = Counter(
    "iks_offers_gone", "Offers that are no longer listed", registry=REGISTRY
)
PRICE_DROPS = Counter(
    "iks_price_drops", "Price drops of known offers", registry=REGISTRY
)
NOTIFICATIONS = Counter(
    "iks_notifications",
    "Telegram messages by kind and status",
    ["kind", "status"],
    registry=REGISTRY,
)
LAST_SCAN = Gauge(
    "iks_last_scan_timestamp_seconds",
    "When the last scan finished (any status)",
    registry=REGISTRY,
)
LAST_SUCCESSFUL_SCAN = Gauge(
    "iks_last_successful_scan_timestamp_seconds",
    "When the last scan without errors finished",
    registry=REGISTRY,
)
OFFERS_AVAILABLE = Gauge(
    "iks_offers_available", "Offers currently available", registry=REGISTRY
)
WATCHES_ENABLED = Gauge(
    "iks_watches_enabled", "Watched products that are enabled", registry=REGISTRY
)
STORES_ENABLED = Gauge("iks_stores_enabled", "Enabled stores", registry=REGISTRY)


def observe_ikea_request(endpoint: str, outcome: str, started: float) -> None:
    """Count one request to IKEA (``started``: ``time.perf_counter()``)."""
    IKEA_REQUESTS.labels(endpoint=endpoint, outcome=outcome).inc()
    IKEA_REQUEST_DURATION.labels(endpoint=endpoint).observe(
        max(0.0, time.perf_counter() - started)
    )


def observe_scan(trigger: str, status: str, duration: float | None) -> None:
    SCANS.labels(trigger=trigger, status=status).inc()
    now = time.time()
    LAST_SCAN.set(now)
    if status == "done":
        LAST_SUCCESSFUL_SCAN.set(now)
    if duration is not None:
        SCAN_DURATION.observe(max(0.0, duration))


def refresh_gauges(*, offers_available: int, watches: int, stores: int) -> None:
    OFFERS_AVAILABLE.set(offers_available)
    WATCHES_ENABLED.set(watches)
    STORES_ENABLED.set(stores)
