"""The main flows of the console, end to end (browser -> API -> database)."""

from __future__ import annotations

import re

from playwright.sync_api import expect

from src import db
from tests.browser.conftest import TOKEN


def _toast(console, text):
    expect(
        console.page.locator("#toasts .iks-toast", has_text=text).first
    ).to_be_visible(timeout=10000)


# ---------------------------------------------------------------- access
def test_token_login_screen_and_logout(console_factory):
    console = console_factory(login=False)
    console.goto("#/overview")
    page = console.page
    expect(page.locator("#tokenForm")).to_be_visible()
    expect(page.locator("#oauthLoginBtn")).to_be_hidden()
    console.screenshot("login")
    page.fill("#tokenInput", "wrong-token-wrong-token")
    with console.allow_console(r"401"):
        page.click("#tokenSubmit")
        expect(page.locator("#tokenError")).to_have_text(re.compile("Token non valido"))
    page.fill("#tokenInput", TOKEN)
    page.click("#tokenSubmit")
    expect(page.locator("#app")).to_be_visible()
    console.wait_view("overview")
    page.click("#userMenuBtn")
    page.click("#logoutBtn")
    expect(page.locator("#loginScreen")).to_be_visible()
    expect(page.locator("#app")).to_be_hidden()


# --------------------------------------------------------------- watches
def test_create_edit_and_delete_a_watch(console, api):
    page = console.page
    console.open("#/watches", "watches")
    page.click("[data-action=add-watch]")
    dialog = page.locator("dialog.iks-dialog")
    expect(dialog).to_be_visible()
    dialog.locator("input[name=query]").fill("MALM")
    dialog.get_by_label("Nome esatto").check()
    dialog.locator("input[name=max_price]").fill("80")
    dialog.get_by_label("Solo i negozi scelti").check()
    dialog.get_by_label("Torino - Collegno").check()
    console.screenshot("watch-dialog")
    dialog.get_by_role("button", name="Aggiungi").click()
    expect(dialog).to_have_count(0)
    _toast(console, "Prodotto aggiunto")
    row = page.locator("#view-watches tr", has_text="MALM")
    expect(row).to_be_visible()
    watch = next(
        w for w in api.get("api/watches").json()["items"] if w["query"] == "MALM"
    )
    assert watch["match_mode"] == "exact"
    assert watch["max_price"] == 80
    assert watch["store_ids"] == ["456"]

    # edit: a note, all the enabled stores
    row.get_by_role("button", name="Azioni per MALM").click()
    page.get_by_role("menuitem", name="Modifica").click()
    dialog = page.locator("dialog.iks-dialog")
    dialog.get_by_label("Tutti i negozi attivi").check()
    dialog.locator("textarea[name=note]").fill("Cassettiera per la camera")
    dialog.get_by_role("button", name="Salva").click()
    expect(dialog).to_have_count(0)
    expect(
        page.locator("#view-watches tr", has_text="Cassettiera per la camera")
    ).to_be_visible()
    watch = api.get(f"api/watches/{watch['id']}").json()["watch"]
    assert watch["store_ids"] is None
    assert watch["note"] == "Cassettiera per la camera"

    # delete (confirmed)
    row = page.locator("#view-watches tr", has_text="MALM")
    row.get_by_role("button", name="Azioni per MALM").click()
    page.get_by_role("menuitem", name="Elimina").click()
    page.locator("dialog.iks-dialog").get_by_role("button", name="Elimina").click()
    expect(page.locator("#view-watches tr", has_text="MALM")).to_have_count(0)
    assert api.get(f"api/watches/{watch['id']}").status_code == 404


def test_watch_validation_keeps_the_dialog_open(console):
    page = console.page
    console.open("#/watches", "watches")
    page.click("[data-action=add-watch]")
    dialog = page.locator("dialog.iks-dialog")
    dialog.locator("input[name=query]").fill("B")
    dialog.get_by_role("button", name="Aggiungi").click()
    expect(dialog.locator("input[name=query]")).to_have_attribute(
        "aria-invalid", "true"
    )
    dialog.locator("input[name=query]").fill("BILLY")
    dialog.get_by_label("Solo i negozi scelti").check()
    dialog.get_by_role("button", name="Aggiungi").click()
    expect(dialog.locator(".iks-dialog-error")).to_contain_text("almeno un negozio")
    dialog.get_by_role("button", name="Annulla").click()
    expect(dialog).to_have_count(0)


def test_toggle_a_watch_and_scan_it(console, api):
    page = console.page
    seed = console.server.seed
    console.open("#/watches", "watches")
    row = page.locator("#view-watches tr", has_text="KALLAX")
    row.locator("[data-action=toggle]").uncheck()
    _toast(console, 'KALLAX" disattivato')
    assert (
        api.get(f"api/watches/{seed.watches['KALLAX']}").json()["watch"]["enabled"]
        is False
    )
    row = page.locator("#view-watches tr", has_text="BILLY")
    row.locator("[data-action=scan]").click()
    _toast(console, "BILLY")
    queued = [
        s for s in api.get("api/scans", params={"status": "queued"}).json()["items"]
    ]
    assert any(s["watch_ids"] == [seed.watches["BILLY"]] for s in queued)


def test_watch_drawer(console):
    seed = console.server.seed
    console.goto(f"#/watches?watch={seed.watches['BILLY']}")
    console.wait_overlay("watch")
    drawer = console.page.locator("#overlay-watch")
    expect(drawer.locator(".iks-drawer-title")).to_have_text("BILLY")
    expect(drawer.locator(".iks-offer-card")).to_have_count(4)
    drawer.locator(".iks-drawer-close").click()
    expect(drawer).to_be_hidden()


# ---------------------------------------------------------------- stores
def test_enable_a_store(console, api):
    page = console.page
    console.open("#/stores", "stores")
    row = page.locator("#view-stores tr", has_text="Napoli")
    row.locator("[data-action=toggle]").check()
    _toast(console, "Napoli attivato")
    stores = {s["id"]: s for s in api.get("api/stores").json()["items"]}
    assert stores["353"]["enabled"] is True


def test_refresh_the_store_list(console, api):
    page = console.page
    console.open("#/stores", "stores")
    page.click("[data-action=refresh-stores]")
    _toast(console, "Richiesta inviata")
    # the scanner side, done by the test
    command = db.claim_command()
    assert command is not None and command["kind"] == "refresh_stores"
    db.finish_command(
        command["id"],
        ok=True,
        result={"added": 1, "updated": 0, "missing": 0, "total": 11},
    )
    _toast(console, "Elenco aggiornato: 11 negozi, 1 nuovo")


# ---------------------------------------------------------------- offers
def test_offer_filters_detail_and_placeholder(console):
    page = console.page
    console.open("#/offers", "offers")
    rows = page.locator("#view-offers tbody tr[data-key]")
    expect(rows).to_have_count(6)
    # the image that does not load shows the placeholder
    expect(
        page.locator("#view-offers tr", has_text="anta, vetro").locator(
            ".iks-thumb-empty"
        )
    ).to_have_count(1)
    page.get_by_label("Negozio").select_option(label="Milano - Carugate")
    expect(rows).to_have_count(2)
    page.get_by_label("Negozio").select_option(label="Tutti i negozi")
    page.get_by_label("Stato").select_option(label="Non più disponibili")
    expect(rows).to_have_count(1)
    expect(rows.first).to_contain_text("HYLTARP")
    page.get_by_label("Stato").select_option(label="Disponibili")
    search = page.get_by_role("searchbox", name="Cerca", exact=True)
    search.fill("FRIHETEN")
    search.press("Enter")
    expect(rows).to_have_count(1)
    rows.first.get_by_role("link", name="FRIHETEN").click()
    console.wait_overlay("offer")
    drawer = page.locator("#overlay-offer")
    expect(
        drawer.get_by_role("link", name=re.compile("Apri su IKEA"))
    ).to_have_attribute("href", re.compile(r"^https://www\.ikea\.com/"))
    expect(drawer.locator(".iks-price-history li")).to_have_count(2)
    expect(drawer).to_contain_text("Note del negozio")
    console.screenshot("offer-drawer")
    page.keyboard.press("Escape")
    expect(drawer).to_be_hidden()


def test_offer_export_links_follow_the_filters(console, api):
    page = console.page
    console.open("#/offers?status=all&q=BILLY", "offers")
    csv_link = page.locator("[data-export=csv]")
    expect(csv_link).to_have_attribute("href", re.compile(r"format=csv"))
    href = csv_link.get_attribute("href")
    assert "q=BILLY" in href and "status=all" in href
    response = api.get(href)
    assert response.status_code == 200
    assert "BILLY" in response.text


def test_global_search_opens_an_offer(console):
    page = console.page
    seed = console.server.seed
    console.open("#/overview", "overview")
    page.fill("#globalSearchInput", f"#{seed.offers['886000101']}")
    page.press("#globalSearchInput", "Enter")
    console.wait_overlay("offer")
    expect(page.locator("#overlay-offer .iks-drawer-title")).to_have_text("KALLAX")


# ----------------------------------------------------------------- scans
def test_scan_now_and_cancel(console, api):
    page = console.page
    console.open("#/overview", "overview")
    page.click("#view-overview [data-action=scan-now]")
    _toast(console, "Scansione richiesta")
    queued = api.get("api/scans", params={"status": "queued"}).json()["items"]
    run = next(s for s in queued if s["watch_ids"] is None)
    console.open("#/scans", "scans")
    row = page.locator(f"#view-scans tr[data-key='{run['id']}']")
    row.locator("[data-action=cancel]").click()
    page.locator("dialog.iks-dialog").get_by_role(
        "button", name="Annulla la scansione"
    ).click()
    _toast(console, f"Scansione #{run['id']} annullata")
    assert api.get(f"api/scans/{run['id']}").json()["status"] == "cancelled"


def test_scan_drawer_lists_the_results(console):
    seed = console.server.seed
    console.goto(f"#/scans?scan={seed.scans[-1]}")
    console.wait_overlay("scan")
    drawer = console.page.locator("#overlay-scan")
    expect(drawer.locator("tbody tr[data-key]")).to_have_count(4)
    expect(drawer).to_contain_text("503")


# --------------------------------------------------------- notifications
def test_add_a_recipient_and_send_a_test(console, api):
    page = console.page
    console.open("#/notifications", "notifications")
    page.get_by_label("ID della chat").fill("not a chat")
    page.click("[data-action=add-recipient]")
    expect(page.locator("#view-notifications .iks-form-error")).to_contain_text(
        "ID della chat"
    )
    page.get_by_label("ID della chat").fill("987654321")
    page.get_by_role("textbox", name="Etichetta", exact=True).fill("Marta")
    page.click("[data-action=add-recipient]")
    _toast(console, "Destinatario aggiunto")
    row = page.locator("#view-notifications tr", has_text="987654321")
    expect(row).to_contain_text("Marta")
    row.locator("[data-action=test]").click()
    _toast(console, "Messaggio di prova in coda")
    command = db.claim_command()
    assert command is not None and command["payload"] == {"chat_id": "987654321"}
    db.finish_command(command["id"], ok=True, result={"chat_id": "987654321"})
    _toast(console, "Messaggio di prova inviato a 987654321")
    # the environment recipient is read-only
    env_row = page.locator("#view-notifications tr", has_text="@offerte_ikea_casa")
    expect(env_row.locator("[data-action=delete]")).to_have_count(0)


def test_notification_log_filters(console):
    page = console.page
    console.open("#/notifications", "notifications")
    page.get_by_label("Esito").select_option(label="Non inviata")
    log = (
        page.locator("#view-notifications .iks-card")
        .nth(1)
        .locator("tbody tr[data-key]")
    )
    expect(log).to_have_count(1)
    expect(log.first).to_contain_text("bot was kicked")


# -------------------------------------------------------------- settings
def test_change_and_reset_settings(console, api):
    page = console.page
    console.open("#/settings", "settings")
    interval = page.locator("[data-setting=scan_interval_seconds] input")
    interval.fill("20")
    page.click("[data-action=save][data-setting=scan_interval_seconds]")
    _toast(console, "Impostazione salvata")
    settings = api.get("api/settings").json()["settings"]
    assert settings["scan_interval_seconds"]["value"] == 1200
    page.locator("input[data-setting=send_photos]").uncheck()
    expect(page.locator("[data-setting=send_photos]").first).to_contain_text(
        "Impostato nella console"
    )
    assert api.get("api/settings").json()["settings"]["send_photos"]["value"] is False
    page.click("[data-action=reset][data-setting=scan_interval_seconds]")
    expect(
        page.locator(".iks-check-row[data-setting=scan_interval_seconds]")
    ).to_contain_text("Valore predefinito")
    assert (
        api.get("api/settings").json()["settings"]["scan_interval_seconds"]["source"]
        == "default"
    )


def test_interval_out_of_range_is_refused(console):
    page = console.page
    console.open("#/settings", "settings")
    page.locator("[data-setting=scan_interval_seconds] input").fill("0")
    page.click("[data-action=save][data-setting=scan_interval_seconds]")
    expect(
        page.locator(
            ".iks-check-row[data-setting=scan_interval_seconds] .iks-form-error"
        )
    ).to_be_visible()


# ------------------------------------------------------------------ live
def test_live_new_offer_toast_and_activity(console):
    page = console.page
    console.open("#/activity", "activity")
    expect(page.locator("#livePill[data-state=online]")).to_have_count(1, timeout=10000)
    db.add_event(
        "offer_new",
        offer_id=1,
        title="POÄNG",
        price=29.0,
        store_id="456",
        query="poltrona",
    )
    _toast(console, "Nuova offerta: POÄNG")
    expect(
        page.locator(
            "#view-activity .iks-activity-item[data-type=offer_new]", has_text="POÄNG"
        )
    ).to_be_visible()
    page.locator("#view-activity .iks-chip", has_text="Accessi").click()
    expect(
        page.locator("#view-activity .iks-activity-item[data-type=offer_new]")
    ).to_have_count(0)
    expect(
        page.locator("#view-activity .iks-activity-item[data-type=gui_login]").first
    ).to_be_visible()


def test_scanner_offline_banner(console):
    page = console.page
    console.open("#/overview", "overview")
    expect(page.locator("#scannerPill")).to_have_attribute("data-state", "online")
    page.click(
        "#view-overview [data-action=scan-now]"
    )  # the shell reloads api/system on refresh
    with db.write() as conn:
        conn.execute("UPDATE scanner_status SET heartbeat_at = ?", (db.iso_from_ts(0),))
    page.click("#refreshBtn")
    expect(page.locator("#banner-scanner")).to_contain_text(
        "non risponde", timeout=10000
    )


# ----------------------------------------------------------------- theme
def test_contrast_of_brand_elements(themed_console):
    console = themed_console
    console.open("#/offers", "offers")
    console.assert_contrast("#view-offers .iks-discount")
    console.assert_contrast("#view-offers .iks-offer-title a")
    console.assert_contrast("#view-offers .iks-price-now")
    console.assert_contrast(".iks-nav-link[aria-current=page]")
    console.assert_contrast(".iks-topbar .iks-logo")
