"""docker-compose.yml agrees with the scanner shutdown and the GUI settings."""

import importlib.util
import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]


def compose():
    return yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))


def compose_services():
    return compose()["services"]


def seconds(duration) -> float:
    """A Compose duration ("30s", "1m15s", "1h") or a number of seconds."""
    text = str(duration).strip()
    if re.fullmatch(r"\d+(\.\d+)?", text):
        return float(text)
    parts = re.findall(r"(\d+(?:\.\d+)?)(h|ms|m|s|us)", text)
    assert "".join(n + u for n, u in parts) == text, f"bad duration {duration!r}"
    scale = {"h": 3600, "m": 60, "s": 1, "ms": 1e-3, "us": 1e-6}
    return sum(float(number) * scale[unit] for number, unit in parts)


def default_config(monkeypatch):
    """src/config.py evaluated with an empty environment (its defaults)."""
    monkeypatch.delenv("SCANNER_SHUTDOWN_TIMEOUT_SECONDS", raising=False)
    # A submodule of src (its relative imports work), never registered.
    spec = importlib.util.spec_from_file_location(
        "src._config_defaults", ROOT / "src" / "config.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(
    ("duration", "expected"), [("30s", 30), ("1m15s", 75), ("90", 90), ("1h", 3600)]
)
def test_seconds_parses_compose_durations(duration, expected):
    assert seconds(duration) == expected


def test_the_scanner_gets_enough_time_to_stop_before_sigkill(monkeypatch):
    # Docker's default is 10 s: shorter than the graceful shutdown, so the
    # scan in progress would be killed before it records its run.
    service = compose_services()["scanner"]
    environment = service.get("environment") or {}
    assert (
        environment.get("SCANNER_SHUTDOWN_TIMEOUT_SECONDS") is None
    ), "a value here needs a matching stop_grace_period: update this test"
    budget = default_config(monkeypatch).SCANNER_SHUTDOWN_TIMEOUT_SECONDS + 10

    assert seconds(service["stop_grace_period"]) >= budget


def test_only_the_scanner_gets_the_bot_token():
    services = compose_services()

    assert "TELEGRAM_BOT_TOKEN" in services["scanner"]["environment"]
    assert "TELEGRAM_BOT_TOKEN" not in services["gui"]["environment"]
    for name in ("SECRET_KEY", "ADMIN_TOKEN", "OAUTH_CLIENT_SECRET"):
        assert name in services["gui"]["environment"]
        assert name not in services["scanner"]["environment"]


def test_both_processes_share_the_database_volume():
    services = compose_services()

    for name in ("scanner", "gui"):
        assert "data:/app/data" in services[name]["volumes"], name
        # DB_PATH comes from the image (/app/data/ikea_tracker.db)
        assert "DB_PATH" not in services[name]["environment"], name
    assert "data" in compose()["volumes"]


def test_the_scanner_runs_the_default_command():
    # One scanner: never scaled, the image CMD (python -m src.scanner).
    service = compose_services()["scanner"]

    assert "command" not in service
    assert "deploy" not in service


def test_gui_can_trust_the_reverse_proxy():
    # uvicorn reads FORWARDED_ALLOW_IPS (default 127.0.0.1): it must reach the
    # container, and the command must not override it.
    service = compose_services()["gui"]

    assert "FORWARDED_ALLOW_IPS" in service["environment"]
    assert "--forwarded-allow-ips" not in str(service["command"])


def test_gui_hides_the_server_header_and_caps_websocket_frames():
    service = compose_services()["gui"]
    command = str(service["command"]).split()

    assert command[:2] == ["uvicorn", "src.gui:app"]
    assert "--no-server-header" in command
    assert command[command.index("--ws-max-size") + 1] == "65536"
    # the idle timeout can be set from .env like the other GUI settings
    assert "SESSION_IDLE_TIMEOUT_SECONDS" in service["environment"]


def test_ports_are_published_on_localhost_by_default():
    for name, service in compose_services().items():
        for port in service.get("ports", []):
            assert port.startswith("${BIND_ADDRESS:-127.0.0.1}:"), name


def test_every_compose_setting_exists():
    """No typo: every variable passed to a container is read by the app."""
    config = (ROOT / "src" / "config.py").read_text(encoding="utf-8")
    gui_auth = (ROOT / "src" / "gui_auth.py").read_text(encoding="utf-8")
    known = {"FORWARDED_ALLOW_IPS"}  # uvicorn's own
    for name, service in compose_services().items():
        for variable in service["environment"]:
            assert (
                f'"{variable}"' in config
                or f'"{variable}"' in gui_auth
                or variable in known
            ), f"{name}: {variable}"


def test_containers_are_hardened_like_the_chart():
    for name in ("scanner", "gui"):
        service = compose_services()[name]
        assert service["read_only"] is True
        assert service["cap_drop"] == ["ALL"]
        assert "no-new-privileges:true" in service["security_opt"]
        assert "/tmp" in service["tmpfs"]
