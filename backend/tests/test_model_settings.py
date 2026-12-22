"""Browser overrides, environment fallback and the models used by Guidance."""

import json
import os

import httpx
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


CONNECTION = "/api/config/connection"
BASE = "https://gateway.example/team/v1"
DRAFT = {"base_url": BASE, "api_key": "fixture-new-secret"}


@pytest.fixture
def models_api(monkeypatch):
    calls = []

    async def request(transport, req):
        calls.append(req)
        return httpx.Response(200, json={"data": [{"id": "deepseek-flash"}]})

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", request)
    return calls


def test_test_connection_uses_only_the_draft_without_saving(config_client, models_api):
    client, _ = config_client
    before = client.get(CONNECTION).json()
    assert before["base_url"] == "https://api.deepseek.com" and before["has_key"]
    result = client.post(CONNECTION + "/test", json={**DRAFT, "base_url": "  " + BASE + "/"})
    assert result.status_code == 200 and result.json()["ok"] is True
    request, = models_api
    assert request.method == "GET" and str(request.url) == BASE + "/models"
    assert request.headers["Authorization"] == "Bearer " + DRAFT["api_key"]
    assert not request.content and not routes.config_manager.CONFIG_FILE.exists()
    assert client.get(CONNECTION).json() == before
    assert DRAFT["api_key"] not in result.text and "fixture" not in str(before)


def test_saved_key_is_bound_to_exact_base_and_never_echoed(config_client, models_api):
    client, restart = config_client
    assert client.put(CONNECTION, json=DRAFT).status_code == 200
    manager = restart()
    info = client.get(CONNECTION)
    assert info.json()["base_url"] == BASE and info.json()["has_key"]
    assert "fixture" not in info.text + client.get("/api/config/keys").text
    assert DRAFT["api_key"] not in os.environ.values()
    assert client.post(CONNECTION + "/test", json={"base_url": BASE + "/"}).json()["ok"]
    assert len(models_api) == 1 and models_api[0].headers["authorization"] == "Bearer " + DRAFT["api_key"]
    original = manager.CONFIG_FILE.read_bytes()
    for url in ("https://other.example/v1", BASE + "/different", "https://api.deepseek.com"):
        body = {"base_url": url, "api_key": ""}
        assert client.post(CONNECTION + "/test", json=body).status_code == 400
        assert client.put(CONNECTION, json=body).status_code == 400
    assert len(models_api) == 1 and manager.CONFIG_FILE.read_bytes() == original


@pytest.mark.parametrize("url", ["", "file:///tmp", "http://remote.example", "https://user:pass@server.example",
                                "https://host/v1?token=key", "https://host/#fragment", "https://[bad",
                                "https://host/v1/chat/completions", "https://host/v1/../admin", "https://host:99999"])
def test_invalid_connection_address_never_sends_or_saves(config_client, models_api, url):
    client, _ = config_client
    body = {**DRAFT, "base_url": url}
    assert client.put(CONNECTION, json=body).status_code == 400
    assert client.post(CONNECTION + "/test", json=body).status_code == 400
    assert not models_api and not routes.config_manager.CONFIG_FILE.exists()


@pytest.mark.parametrize("status,reason", [(401, "密钥"), (403, "权限"), (429, "频率"), (302, "重定向"),
                                          (404, "地址"), (500, "服务"), (200, "deepseek-flash"),
                                          ("html", "列表"), ("timeout", "超时")])
def test_connection_failures_are_bounded_and_sanitized(config_client, monkeypatch, status, reason):
    calls = []

    async def request(transport, req):
        calls.append(req)
        if status == "timeout":
            raise httpx.ReadTimeout("fixture-new-secret")
        if status == "html":
            return httpx.Response(200, text="fixture-new-secret")
        return httpx.Response(status, json={"data": [{"id": "fixture-new-secret"}]},
                              headers={"Location": "https://other.example/redirect"})

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", request)
    client, _ = config_client
    result = client.post(CONNECTION + "/test", json=DRAFT)
    assert result.status_code == 200 and not result.json()["ok"]
    assert len(calls) == 1 and reason in result.json()["message"]
    assert "fixture" not in result.text and "other.example" not in result.text
    assert not routes.config_manager.CONFIG_FILE.exists()


def test_saved_connection_unifies_previews_budget_and_dispatch(config_client, monkeypatch):
    import asyncio
    from types import SimpleNamespace
    from app.core.llm import llm
    from app.core.llm.budget import FLASH, _clients, model_policy, usage_summary
    from app.guidance import review_ai, sheet_suggestion

    client, restart = config_client
    assert client.put(CONNECTION, json=DRAFT).status_code == 200
    manager = restart()
    task = dict(task_id="test", task_type="guidance", modeling_mode="guided", review_requests=4)
    monkeypatch.setattr(settings, "MODEL_RATE_CNY_PER_MILLION", None)
    task["model_budget"] = usage_summary(model_policy(task), [])
    assert not review_ai.preflight(task, "prompt", {})["available"]
    monkeypatch.setattr(settings, "MODEL_RATE_CNY_PER_MILLION", 18)
    task["model_budget"] = usage_summary(model_policy(task), [])
    for quote in (review_ai.preflight(task, "prompt", {}), sheet_suggestion.preview(task, [])):
        assert quote["available"] and quote["destination"] == BASE and quote["model"] == FLASH
        assert DRAFT["api_key"] not in str(quote)
    assert BASE not in str(task) and DRAFT["api_key"] not in str(task)
    assert manager.get_effective_model("MODELER_MODEL") == "deepseek/deepseek-chat"
    calls = []

    async def respond(**kwargs):
        calls.append(kwargs)
        return SimpleNamespace(choices=[], usage={"total_tokens": 10})

    monkeypatch.setattr(llm, "acompletion", respond)
    worker, = _clients(task)
    asyncio.run(worker.chat([{"role": "user", "content": "probe"}], max_attempts=1))
    request, = calls
    assert (request["api_base"], request["api_key"], request["model"]) == (BASE, DRAFT["api_key"], FLASH)
    assert client.put(CONNECTION, json={**DRAFT, "base_url": BASE + "/new"}).status_code == 200
    assert not review_ai.preflight(task, "prompt", {})["available"]
    assert len(calls) == 1


def test_failed_save_and_invalid_keys_do_not_change_connection(config_client, monkeypatch):
    client, _ = config_client
    assert client.put(CONNECTION, json=DRAFT).status_code == 200
    for bad in ("bad\\nkey".replace("\\n", chr(10)), "****", "有空 格"):
        assert client.put(CONNECTION, json={**DRAFT, "api_key": bad}).status_code == 400
    monkeypatch.setattr(routes.config_manager, "_save", lambda _: (_ for _ in ()).throw(OSError("fixture")))
    result = client.put(CONNECTION, json={**DRAFT, "base_url": "https://other.example"})
    assert result.status_code == 500 and "fixture" not in result.text
    assert client.get(CONNECTION).json()["base_url"] == BASE
