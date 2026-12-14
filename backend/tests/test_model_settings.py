"""Browser overrides, environment fallback and the models used by Guidance."""

import json
import os

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import routes
from app.config.setting import settings
from app.services import config_manager


@pytest.fixture
def config_client(tmp_path, monkeypatch):
    monkeypatch.setattr(config_manager.ConfigManager, "CONFIG_FILE", tmp_path / "runtime_config.json")
    monkeypatch.setattr(config_manager.ConfigManager, "LEGACY_CONFIG_FILE", tmp_path / "legacy.json")
    for key, value in {
        "DEFAULT_MODEL": "openai/gpt-4.1",
        "COORDINATOR_MODEL": "",
        "MODELER_MODEL": "deepseek/deepseek-chat",
        "WRITER_MODEL": "",
        "OPENAI_BASE_URL": "",
        "LLM_PROXY_URL": "",
        "DEEPSEEK_API_KEY": "fixture-only-key",
    }.items():
        monkeypatch.setenv(key, value)
        monkeypatch.setattr(settings, key, value)

    def restart():
        manager = config_manager.ConfigManager()
        monkeypatch.setattr(config_manager, "config_manager", manager)
        monkeypatch.setattr(routes, "config_manager", manager)
        return manager

    restart()
    app = FastAPI()
    app.include_router(routes.router, prefix="/api")
    with TestClient(app) as client:
        yield client, restart


def test_clear_saved_models_restores_environment_across_restart(config_client):
    client, restart = config_client
    overrides = {
        "DEFAULT_MODEL": "deepseek/deepseek-flash",
        "COORDINATOR_MODEL": "deepseek/deepseek-reasoner",
        "WRITER_MODEL": "deepseek/deepseek-chat",
    }
    assert client.post("/api/config/keys", json=overrides).status_code == 200
    manager = restart()
    assert manager.get_effective_model("COORDINATOR_MODEL") == overrides["COORDINATOR_MODEL"]
    assert manager.get_effective_model("MODELER_MODEL") == overrides["DEFAULT_MODEL"]
    assert client.post("/api/config/keys", json=dict.fromkeys(overrides, "")).status_code == 200
    assert manager.get_effective_model("COORDINATOR_MODEL") == "openai/gpt-4.1"
    assert manager.get_effective_model("WRITER_MODEL") == "openai/gpt-4.1"
    assert os.environ["DEFAULT_MODEL"] == "openai/gpt-4.1"
    assert json.loads(manager.CONFIG_FILE.read_text(encoding="utf-8")) == {}
    manager = restart()
    assert manager.get_effective_model("COORDINATOR_MODEL") == "openai/gpt-4.1"
    assert manager.get_effective_model("MODELER_MODEL") == "deepseek/deepseek-chat"


def test_browser_lists_flash_and_shows_each_stage_with_its_actual_source(config_client):
    client, restart = config_client
    response = client.get("/api/config/models")
    assert "fixture-only-key" not in response.text
    info = response.json()
    assert "deepseek/deepseek-flash" in {item["id"] for item in info["models"]}
    stages = info["effective_models"]
    assert stages["breakdown"]["source"] == "environment"
    assert stages["breakdown"]["key"] == "DEFAULT_MODEL"
    assert stages["modeling"]["key"] == "MODELER_MODEL"
    assert stages["modeling"]["model"] == "deepseek/deepseek-chat"
    assert stages["review"] == stages["modeling"]

    for overrides, expected_key in [
        ({"DEFAULT_MODEL": "deepseek/deepseek-flash"}, "DEFAULT_MODEL"),
        ({"MODELER_MODEL": "deepseek/deepseek-reasoner"}, "MODELER_MODEL"),
    ]:
        assert client.post("/api/config/keys", json=overrides).status_code == 200
        manager = restart()
        stages = client.get("/api/config/models").json()["effective_models"]
        assert stages["review"] == stages["modeling"]
        assert stages["review"]["source"] == "runtime"
        assert stages["review"]["key"] == expected_key
        assert stages["review"]["model"] == manager.get_effective_model("MODELER_MODEL")
        assert stages["breakdown"]["model"] == "deepseek/deepseek-flash"


def test_compatibility_mapping_is_visible_without_sending_a_model_request(config_client):
    client, _ = config_client
    client.post("/api/config/keys", json={"OPENAI_BASE_URL": "https://api.deepseek.com"})
    stage = client.get("/api/config/models").json()["effective_models"]["breakdown"]
    assert stage["configured_model"] == "openai/gpt-4.1"
    assert stage["model"] == "deepseek/deepseek-v4-flash"


def test_removing_compatibility_endpoint_restores_the_original_model(config_client):
    client, _ = config_client
    client.post("/api/config/keys", json={"OPENAI_BASE_URL": "https://api.deepseek.com"})
    client.post("/api/config/keys", json={"OPENAI_BASE_URL": ""})
    stage = client.get("/api/config/models").json()["effective_models"]["breakdown"]
    assert stage["model"] == stage["configured_model"] == "openai/gpt-4.1"
    assert os.environ["OPENAI_BASE_URL"] == ""


def test_failed_model_save_does_not_change_the_running_configuration(config_client, tmp_path, monkeypatch):
    client, _ = config_client
    invalid_parent = tmp_path / "file"
    invalid_parent.write_text("", encoding="utf-8")
    monkeypatch.setattr(routes.config_manager, "CONFIG_FILE", invalid_parent / "settings.json")
    result = client.post("/api/config/keys", json={"DEFAULT_MODEL": "deepseek/deepseek-flash"})
    assert result.status_code == 500
    assert "DEFAULT_MODEL" not in client.get("/api/config/keys").json()
    assert routes.config_manager.get_effective_model("COORDINATOR_MODEL") == "openai/gpt-4.1"
