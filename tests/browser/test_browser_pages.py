"""Every view renders in both themes and on a phone, without console errors,
CSP violations or external requests (checked by the fixtures)."""

from __future__ import annotations

import pytest
from playwright.sync_api import expect

VIEWS = [
    ("overview", "#/overview"),
    ("offers", "#/offers"),
    ("scans", "#/scans"),
    ("watches", "#/watches"),
    ("stores", "#/stores"),
    ("notifications", "#/notifications"),
    ("settings", "#/settings"),
    ("activity", "#/activity"),
    ("access", "#/access"),
    ("system", "#/system"),
]
OVERLAYS = [
    ("offer", "#/offers?offer={offer}"),
    ("watch", "#/watches?watch={watch}"),
    ("scan", "#/scans?scan={scan}"),
]


@pytest.mark.parametrize(("view", "route"), VIEWS, ids=[v for v, _ in VIEWS])
def test_view_renders(themed_console, view, route):
    console = themed_console
    console.open(route, view)
    expect(console.page.locator(f"#view-{view} h1")).to_be_visible()
    console.page.wait_for_timeout(300)  # images and charts
    console.screenshot(f"view-{view}")


@pytest.mark.parametrize(("view", "route"), VIEWS, ids=[v for v, _ in VIEWS])
def test_view_renders_on_a_phone(mobile_console, view, route):
    console = mobile_console
    console.open(route, view)
    expect(console.page.locator(f"#view-{view} h1")).to_be_visible()
    # nothing wider than the screen
    overflow = console.page.evaluate(
        "() => document.documentElement.scrollWidth - document.documentElement.clientWidth"
    )
    assert overflow <= 1, f"{view} overflows by {overflow}px"
    console.page.wait_for_timeout(300)
    console.screenshot(f"phone-{view}")


@pytest.mark.parametrize(("kind", "route"), OVERLAYS, ids=[k for k, _ in OVERLAYS])
def test_overlay_renders(themed_console, kind, route):
    console = themed_console
    seed = console.server.seed
    target = route.format(
        offer=seed.offers["887100001"], watch=seed.watches["BILLY"], scan=seed.scans[-1]
    )
    console.goto(target)
    console.wait_overlay(kind)
    expect(console.page.locator(f"#overlay-{kind} .iks-drawer-title")).not_to_be_empty()
    console.page.wait_for_timeout(300)
    console.screenshot(f"overlay-{kind}")
