"""Check that the documented clean install and both development launchers agree."""
from pathlib import Path
import re
import tomllib

from dotenv import dotenv_values
import yaml


BACKEND = Path(__file__).resolve().parents[1]
ROOT = BACKEND.parent


def test_direct_constraints_cover_runtime_and_offline_checks():
    project = tomllib.loads((BACKEND / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    required = {re.split(r"[<=>\[]", dep)[0] for dep in project["dependencies"]} | {"pytest", "jsonschema"}
    pins = (BACKEND / "constraints.txt").read_text(encoding="utf-8").splitlines()
    pins = [line for line in pins if line and not line.startswith("#")]
    assert all(re.fullmatch(r"[a-zA-Z0-9_-]+==[0-9]+(?:\.[0-9]+)+", line) for line in pins)
    assert len(pins) == len(required)
    assert {line.partition("==")[0] for line in pins} == required
    assert "--constraint constraints.txt" in (BACKEND / "Dockerfile").read_text(encoding="utf-8")


def test_frontend_entrypoints_do_not_retry_an_unlocked_install():
    docker = (ROOT / "frontend/Dockerfile").read_text(encoding="utf-8")
    assert "pnpm@10.33.2" in docker
    for entry in [docker, (ROOT / "start-dev.cmd").read_text(encoding="utf-8")]:
        assert "pnpm install --frozen-lockfile" in entry
        assert "|| pnpm install" not in entry


def test_clean_install_has_no_fake_key_and_lists_the_default_paid_limits():
    env = dotenv_values(BACKEND / ".env.example", interpolate=False)
    assert all(not value for name, value in env.items() if name.endswith("_API_KEY"))
    assert [env[k] for k in ("MODEL_MAX_CALLS", "MODEL_MAX_TOKENS", "MODEL_MAX_SECONDS", "MODEL_MAX_CNY")] == [
        "12", "250000", "720", "2",
    ]
    assert env["LITELLM_LOCAL_MODEL_COST_MAP"].lower() == "true"
    assert "MODEL_RATE_CNY_PER_MILLION" not in env
    assert ".local" in (ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()


def test_local_launchers_publish_only_on_loopback():
    launcher = (ROOT / "start-dev.cmd").read_text(encoding="utf-8")
    assert re.findall(r"--host (\S+)", launcher) == ["127.0.0.1", "127.0.0.1"]
    assert dotenv_values(BACKEND / ".env.example", interpolate=False)["HOST"] == "127.0.0.1"
    services = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))["services"]
    assert {name for name, config in services.items() if config.get("ports")} == {"frontend", "backend"}
    for service, port in (("backend", 8000), ("frontend", 5173)):
        # Desktop ports can already be in use. Only the host port may change.
        assert services[service]["ports"] == [{
            "host_ip": "127.0.0.1", "published": "${MCMER_" + service.upper() + "_PORT:-" + str(port) + "}",
            "target": port,
        }]
    assert services["frontend"]["environment"]["VITE_BACKEND_URL"] == "http://backend:8000"
