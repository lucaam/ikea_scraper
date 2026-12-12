"""scripts/check_docs.py: every setting (scanner and GUI) is documented."""

import importlib.util
import shutil
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
VALUES = Path("charts") / "ikea-scraper" / "values.yaml"

GUI_SETTINGS = {
    "ADMIN_TOKEN",
    "SECRET_KEY",
    "SESSION_COOKIE_SECURE",
    "SESSION_MAX_AGE_SECONDS",
    "SESSION_IDLE_TIMEOUT_SECONDS",
    "GUI_TRUSTED_ORIGINS",
    "OAUTH_CLIENT_ID",
    "OAUTH_CLIENT_SECRET",
    "OAUTH_SERVER_METADATA_URL",
    "OAUTH_AUTHORIZE_URL",
    "OAUTH_TOKEN_URL",
    "OAUTH_USERINFO_URL",
    "OAUTH_JWKS_URI",
    "OAUTH_SCOPE",
    "OAUTH_REDIRECT_URI",
    "OAUTH_ADMIN_GROUPS",
    "OAUTH_ISSUER",
    "OAUTH_TIMEOUT_SECONDS",
    "OAUTH_ASSUME_EMAIL_VERIFIED",
}


@pytest.fixture
def check_docs():
    spec = importlib.util.spec_from_file_location(
        "_check_docs_under_test", ROOT / "scripts" / "check_docs.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def layout(tmp_path, monkeypatch, check_docs):
    """A copy of src/, README.md and the Helm values that check_docs scans."""
    shutil.copytree(
        ROOT / "src",
        tmp_path / "src",
        ignore=shutil.ignore_patterns("static", "templates", "__pycache__"),
    )
    shutil.copy(ROOT / "README.md", tmp_path / "README.md")
    (tmp_path / VALUES).parent.mkdir(parents=True)
    shutil.copy(ROOT / VALUES, tmp_path / VALUES)
    monkeypatch.setattr(check_docs, "ROOT", tmp_path)
    monkeypatch.setattr(check_docs, "CONFIG", tmp_path / "src" / "config.py")
    monkeypatch.setattr(check_docs, "README", tmp_path / "README.md")
    monkeypatch.setattr(check_docs, "VALUES", tmp_path / VALUES)
    return tmp_path


def drop_readme_lines(root, name):
    readme = root / "README.md"
    lines = readme.read_text(encoding="utf-8").splitlines(keepends=True)
    kept = [line for line in lines if f"`{name}`" not in line]
    assert len(kept) < len(lines)
    readme.write_text("".join(kept), encoding="utf-8")


def edit_values(root, change):
    path = root / VALUES
    values = yaml.safe_load(path.read_text(encoding="utf-8"))
    change(values)
    path.write_text(yaml.safe_dump(values), encoding="utf-8")


def test_the_repository_documents_every_setting(check_docs, capsys):
    assert check_docs.main() == 0
    out = capsys.readouterr().out
    assert "error:" not in out
    assert f"{len(GUI_SETTINGS)} GUI settings" in out


def test_settings_of_config_py_are_found(check_docs):
    found = check_docs.config_settings(
        (ROOT / "src" / "config.py").read_text(encoding="utf-8")
    )

    # env_str / env_int / env_choice / _locale_part / _chat_ids, also when
    # the call is split over lines
    for name in ("IKEA_COUNTRY", "SQLITE_JOURNAL_MODE", "TELEGRAM_CHAT_IDS"):
        assert name in found
    assert "INFO" not in found  # a default, not a variable


def test_gui_settings_read_by_gui_auth_are_found(check_docs):
    found = check_docs.mapping_reads([ROOT / "src" / "gui_auth.py"])

    assert set(found) == GUI_SETTINGS
    assert found["SESSION_MAX_AGE_SECONDS"] == ["src/gui_auth.py"]


@pytest.mark.parametrize(
    ("field", "name"),
    [
        ("adminToken", "ADMIN_TOKEN"),
        ("oauthClientId", "OAUTH_CLIENT_ID"),
        ("oauthServerMetadataUrl", "OAUTH_SERVER_METADATA_URL"),
        ("oauthJwksUri", "OAUTH_JWKS_URI"),
    ],
)
def test_gui_secret_fields_map_to_their_variables(check_docs, field, name):
    assert check_docs.secret_field_name(field) == name


@pytest.mark.parametrize(
    "name", ["SESSION_MAX_AGE_SECONDS", "GUI_TRUSTED_ORIGINS", "OAUTH_JWKS_URI"]
)
def test_gui_setting_missing_from_the_readme_is_an_error(
    check_docs, layout, capsys, name
):
    drop_readme_lines(layout, name)

    assert check_docs.main() == 1
    out = capsys.readouterr().out
    assert f"error: README.md does not document `{name}` (src/gui_auth.py)" in out


def test_gui_setting_missing_from_the_chart_is_an_error(check_docs, layout, capsys):
    edit_values(layout, lambda values: values["gui"]["env"].pop("OAUTH_ISSUER"))

    assert check_docs.main() == 1
    assert "nor `gui.secrets` sets OAUTH_ISSUER" in capsys.readouterr().out


def test_new_gui_setting_must_be_documented(check_docs, layout, capsys):
    gui_auth = layout / "src" / "gui_auth.py"
    gui_auth.write_text(
        gui_auth.read_text(encoding="utf-8")
        + '\n\ndef _audience(env):\n    return _env(\n        env, "OAUTH_AUDIENCE"\n    )\n',
        encoding="utf-8",
    )

    assert check_docs.main() == 1
    assert "`OAUTH_AUDIENCE`" in capsys.readouterr().out


def test_config_setting_missing_from_the_readme_is_an_error(check_docs, layout, capsys):
    drop_readme_lines(layout, "IKEA_PAGE_SIZE")

    assert check_docs.main() == 1
    assert "`IKEA_PAGE_SIZE` (src/config.py)" in capsys.readouterr().out


def test_config_setting_missing_from_the_chart_is_an_error(check_docs, layout, capsys):
    edit_values(layout, lambda values: values["env"].pop("STORES_REFRESH_HOURS"))

    assert check_docs.main() == 1
    assert "`env` has no key STORES_REFRESH_HOURS" in capsys.readouterr().out


def test_settings_the_chart_manages_need_no_env_key(check_docs):
    keys = check_docs.chart_env_keys((ROOT / VALUES).read_text(encoding="utf-8"))

    assert not set(check_docs.CHART_MANAGED) & keys


def test_readme_sections_link_the_docs_relative_to_the_site():
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "mkdocs_hooks", ROOT / "scripts" / "mkdocs_hooks.py"
    )
    hooks = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(hooks)
    text = "see [OAuth](docs/oauth.md) and [x](https://example.com/docs/a.md)"
    assert hooks.site_links(text) == (
        "see [OAuth](oauth.md) and [x](https://example.com/docs/a.md)"
    )
