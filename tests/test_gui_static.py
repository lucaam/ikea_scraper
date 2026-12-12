"""Security headers, the SPA shell and the static files of the admin GUI."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from gui_testlib import BEARER, SAME, make_app, make_static

from src import gui

CSP = gui.CONTENT_SECURITY_POLICY


@pytest.fixture
def static_copy(tmp_path):
    return make_static(tmp_path / "static")


@pytest.fixture
def client(static_copy):
    return TestClient(make_app(static_dir=static_copy))


def test_the_csp_is_self_only_with_trusted_types_and_ikea_images():
    directives = dict((part.split(" ", 1) + [""])[:2] for part in CSP.split("; "))
    assert directives["default-src"] == "'none'"
    assert directives["script-src"] == "'self'"
    assert directives["style-src"] == "'self'"
    assert directives["img-src"] == "'self' data: https://www.ikea.com"
    assert directives["connect-src"] == "'self'"
    assert directives["frame-ancestors"] == "'none'"
    assert directives["require-trusted-types-for"] == "'script'"
    assert directives["trusted-types"] == "'none'"
    assert "unsafe-inline" not in CSP and "unsafe-eval" not in CSP
    # IKEA images send no CORP header: credentialless, not require-corp
    assert gui.SECURITY_HEADERS["Cross-Origin-Embedder-Policy"] == "credentialless"


@pytest.mark.parametrize(
    "path", ["/", "/health", "/config", "/api/me", "/login", "/static/app.css", "/x"]
)
def test_every_response_has_the_security_headers(client, path):
    response = client.get(path)
    for name, value in gui.SECURITY_HEADERS.items():
        assert response.headers[name] == value, name
    assert "strict-transport-security" not in response.headers


def test_api_responses_have_the_headers_and_are_not_cached(client):
    response = client.get("/api/watches", headers=BEARER)
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["content-security-policy"] == CSP


def test_unhandled_errors_have_the_security_headers_too(static_copy, monkeypatch):
    def boom():
        raise RuntimeError("bug")

    monkeypatch.setattr(gui.gui_queries, "watches_with_stats", boom)
    client = TestClient(make_app(static_dir=static_copy), raise_server_exceptions=False)
    response = client.get("/api/watches", headers=BEARER)
    assert response.status_code == 500
    assert response.headers["content-security-policy"] == CSP
    assert "bug" not in response.text


def test_hsts_only_on_https(static_copy):
    https = TestClient(make_app(static_dir=static_copy), base_url="https://testserver")
    assert https.get("/health").headers["strict-transport-security"] == gui.HSTS


def test_static_cache_rules(client):
    version = client.app.state.gui.asset_version
    immutable = client.get(f"/static/app.css?v={version}")
    assert immutable.status_code == 200
    assert immutable.headers["cache-control"] == gui.CACHE_IMMUTABLE
    stale = client.get("/static/app.css?v=old")
    assert stale.headers["cache-control"] == "no-cache"
    plain = client.get("/static/app.css")
    assert plain.headers["cache-control"] == "no-cache"
    assert "etag" in plain.headers
    assert client.get("/").headers["cache-control"] == "no-store"


@pytest.mark.parametrize(
    "path",
    [
        "/static/index.html",
        "/static/",
        "/static/.hidden",
        "/static/views/.secret.js",
        "/static/app.js.map",
        "/static/../gui.py",
        "/static/missing.js",
    ],
)
def test_static_files_that_are_never_served(client, static_copy, path):
    (static_copy / ".hidden").write_text("x")
    (static_copy / "views" / ".secret.js").write_text("x")
    (static_copy / "app.js.map").write_text("{}")
    assert client.get(path).status_code == 404


def test_placeholders_are_replaced(client):
    page = client.get("/")
    version = client.app.state.gui.asset_version
    assert page.status_code == 200
    assert "__ASSET_VERSION__" not in page.text
    assert "__VIEW_MODULES__" not in page.text
    assert f'href="static/app.css?v={version}"' in page.text
    assert 'data-views="offers,overview"' in page.text


def test_the_asset_version_hashes_every_static_file(static_copy):
    first = gui._asset_version(static_copy)
    assert len(first) == 12
    (static_copy / "views" / "offers.js").write_text("export default 1\n")
    second = gui._asset_version(static_copy)
    assert second != first
    (static_copy / "views" / "offers.js").rename(static_copy / "views" / "o.js")
    assert gui._asset_version(static_copy) != second  # the path counts too
    assert gui._asset_version(static_copy / "missing") == gui._asset_version(
        static_copy / "missing2"
    )


def test_view_modules_come_from_the_views_directory(static_copy):
    assert gui._view_modules(static_copy / "views") == "offers,overview"
    (static_copy / "views" / "watch-detail.js").write_text("")
    (static_copy / "views" / "styles.css").write_text("")
    assert gui._view_modules(static_copy / "views") == "offers,overview,watch-detail"
    assert gui._view_modules(static_copy / "nothing") == ""
    (static_copy / "views" / "Bad_Name.js").write_text("")
    with pytest.raises(ValueError, match="invalid view module name"):
        gui._view_modules(static_copy / "views")
    app = make_app(static_dir=static_copy)
    assert app.state.gui.index_html is None
    assert "invalid view module name" in app.state.gui.index_error


def test_a_missing_shell_is_a_clear_error(tmp_path):
    with pytest.raises(FileNotFoundError, match="index.html is missing"):
        gui.render_index(tmp_path, "abc")
    app = make_app(static_dir=tmp_path)
    response = TestClient(app).get("/")
    assert response.status_code == 503
    assert "index.html" in response.text


def test_the_error_page_escapes_its_values(client):
    from starlette.requests import Request

    scope = {"type": "http", "app": client.app, "headers": [], "query_string": b""}
    page = gui.error_page(Request(scope), 400, "<b>title</b>", "<script>x</script>")
    body = page.body.decode()
    assert "<script>x</script>" not in body
    assert "&lt;script&gt;x&lt;/script&gt;" in body
    assert "&lt;b&gt;title&lt;/b&gt;" in body
    assert 'href="login?method=token"' in body  # ADMIN_TOKEN is set


def test_the_login_form_escapes_the_error(client):
    response = client.post("/login", data={"token": "<img src=x>"}, headers=SAME)
    assert response.status_code == 401
    assert "<img" not in response.text


def test_the_templates_use_the_project_names():
    for name in ("login.html", "error.html"):
        text = (gui.TEMPLATES_DIR / name).read_text(encoding="utf-8")
        assert "IKEA Scraper" in text and "IKS" in text
        assert "SMR" not in text and "smr-" not in text
        assert "$asset_version" in text


def test_the_real_console_shell_has_the_placeholders():
    index = Path(gui.STATIC_DIR) / "index.html"
    if not index.is_file():
        pytest.skip("the console front end is not there yet")
    text = index.read_text(encoding="utf-8")
    assert gui.ASSET_VERSION_PLACEHOLDER in text
    assert 'data-views="__VIEW_MODULES__"' in text
    rendered = gui.render_index(gui.STATIC_DIR, "0123456789ab")
    assert gui.ASSET_VERSION_PLACEHOLDER not in rendered


def test_no_api_docs_are_exposed(client):
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert client.get(path).status_code == 404


def test_the_module_level_app_imports_without_any_environment():
    assert isinstance(gui.app, gui.GuiApp)
    assert gui.oauth is gui.app.state.gui.oauth
