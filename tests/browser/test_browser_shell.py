"""The shell of the console: navigation, theme, privacy mode, keyboard,
old hashes and the security of the page itself."""

from __future__ import annotations

import re

import httpx
import pytest
from playwright.sync_api import expect

from tests.browser.conftest import PHONE


def test_every_view_has_one_heading_and_labelled_controls(console):
    page = console.page
    for view in (
        "overview",
        "offers",
        "scans",
        "watches",
        "stores",
        "notifications",
        "settings",
        "activity",
        "access",
        "system",
    ):
        console.open(f"#/{view}", view)
        root = page.locator(f"#view-{view}")
        expect(root.locator("h1")).to_have_count(1)
        unlabelled = root.evaluate(
            """(root) => [...root.querySelectorAll('input, select, textarea')]
              .filter((el) => el.type !== 'hidden' && !el.closest('[hidden]'))
              .filter((el) => !(el.labels && el.labels.length) && !el.getAttribute('aria-label') && !el.getAttribute('aria-labelledby'))
              .map((el) => el.outerHTML.slice(0, 120))"""
        )
        assert unlabelled == [], f"{view}: controls without a label: {unlabelled}"


def test_sidebar_navigation_marks_the_current_view(console):
    page = console.page
    console.open("#/overview", "overview")
    page.locator("#navList .iks-nav-link[data-view=stores]").click()
    console.wait_view("stores")
    expect(page.locator("#navList .iks-nav-link[data-view=stores]")).to_have_attribute(
        "aria-current", "page"
    )
    expect(page).to_have_title(re.compile("^Negozi"))


def test_phone_drawer_navigation(console_factory):
    console = console_factory(viewport=PHONE, mobile=True)
    page = console.page
    console.open("#/overview", "overview")
    page.click("#navToggle")
    drawer = page.locator("#navDrawer")
    expect(drawer).to_be_visible()
    drawer.locator(".iks-nav-link[data-view=watches]").click()
    console.wait_view("watches")
    expect(drawer).to_be_hidden()
    expect(page.locator("#view-watches h1")).to_be_focused()


def test_theme_menu_switches_and_persists(console):
    page = console.page
    console.open("#/overview", "overview")
    page.click("#themeMenuBtn")
    page.locator("#themeMenu [data-theme-value=dark]").click()
    expect(page.locator("html")).to_have_attribute("data-bs-theme", "dark")
    page.reload()
    console.wait_view("overview")
    expect(page.locator("html")).to_have_attribute("data-bs-theme", "dark")
    console.screenshot("theme-dark-after-reload")


def test_privacy_mode_blurs_chat_ids(console):
    page = console.page
    console.open("#/notifications", "notifications")
    page.click("#privacyToggle")
    expect(page.locator("html")).to_have_attribute("data-privacy", "on")
    chat = page.locator("#view-notifications .iks-pii").first
    filter_value = chat.evaluate("(el) => getComputedStyle(el).filter")
    assert "blur" in filter_value
    page.click("#privacyToggle")
    expect(page.locator("html")).not_to_have_attribute("data-privacy", "on")


def test_slash_focuses_the_search(console):
    page = console.page
    console.open("#/overview", "overview")
    page.locator("body").press("/")
    expect(page.locator("#globalSearchInput")).to_be_focused()
    page.fill("#globalSearchInput", "KALLAX")
    page.press("#globalSearchInput", "Enter")
    console.wait_view("offers")
    # only the KALLAX within the maximum price of the watch was recorded
    expect(page.locator("#view-offers tbody tr[data-key]")).to_have_count(1)
    expect(page.get_by_role("searchbox", name="Cerca", exact=True)).to_have_value(
        "KALLAX"
    )


@pytest.mark.parametrize(
    ("old", "view"),
    [
        ("#products", "watches"),
        ("#config", "settings"),
        ("#stats", "scans"),
        ("#nonsense", "overview"),
    ],
)
def test_old_and_unknown_hashes(console, old, view):
    console.goto(old)
    console.wait_view(view)


def test_security_headers_and_no_inline_markup(gui_server):
    response = httpx.get(gui_server.url + "/")
    csp = response.headers["content-security-policy"]
    assert "script-src 'self'" in csp
    assert "require-trusted-types-for 'script'" in csp
    assert "img-src 'self' data: https://www.ikea.com" in csp
    html = response.text
    assert "__ASSET_VERSION__" not in html and "__VIEW_MODULES__" not in html
    assert " style=" not in html and "onclick" not in html.lower()
    views = re.search(r'data-views="([^"]+)"', html)
    assert views and "overview" in views.group(1).split(",")


def test_static_files_are_versioned_and_cached(gui_server):
    html = httpx.get(gui_server.url + "/").text
    version = re.search(r'data-asset-version="([0-9a-f]+)"', html).group(1)
    cached = httpx.get(gui_server.url + f"/static/app.js?v={version}")
    assert cached.status_code == 200
    assert "immutable" in cached.headers["cache-control"]
    assert httpx.get(gui_server.url + "/static/index.html").status_code == 404


def test_refresh_button_reloads_the_view(console):
    page = console.page
    console.open("#/scans", "scans")
    with page.expect_response(re.compile(r"/api/scans\?")):
        page.click("#refreshBtn")
    expect(page.locator("#refreshBtn")).not_to_have_class(re.compile("iks-spinning"))


def test_unknown_overlay_ids_close_the_drawer(console):
    console.goto("#/offers?offer=abc")
    console.wait_view("offers")
    expect(console.page.locator("#overlay-offer")).to_have_count(0)
    with console.allow_console(r"404"):
        console.goto("#/offers?offer=999999")
        console.wait_overlay("offer")
        expect(console.page.locator("#overlay-offer")).to_contain_text(
            "Offerta non trovata"
        )
