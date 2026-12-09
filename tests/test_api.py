from contextlib import contextmanager

import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage

from app.config import Settings
from app.main import build_container, create_app
from app.services.execution_service import AgentService
from tests.conftest import ScriptedChatModel, tool_call


@pytest.fixture
def client(settings, tree):
    app = create_app(settings, build_container(settings))
    with TestClient(app, base_url="http://127.0.0.1") as c:
        yield c


@contextmanager
def with_llm(settings, script):
    container = build_container(settings)
    container.agent = AgentService(settings, container.registry, container.permissions,
                                   llm_factory=lambda s: ScriptedChatModel(script=script, seen=[]))
    with TestClient(create_app(settings, container), base_url="http://127.0.0.1") as c:
        yield c


def test_health_and_docs(client):
    assert client.get("/api/health").json()["status"] == "ok"
    assert client.get("/docs").status_code == 200
    assert client.get("/openapi.json").status_code == 200


def test_tools_endpoint(client):
    tools = client.get("/api/tools").json()["tools"]
    names = {t["name"] for t in tools}
    assert {"open_application", "open_folder_in_vscode", "open_file", "list_project_files"} <= names
    assert all(t["permission_level"] in (1, 2) for t in tools)


def test_permissions_endpoint(client, tree):
    body = client.get("/api/system/permissions").json()
    assert [l["state"] for l in body["levels"]] == ["automatic", "automatic", "disabled", "disabled", "disabled"]
    assert body["allowed_directories"][0]["path"] == str(tree[0].resolve())


def test_status_never_leaks_secret(settings, tree):
    s = Settings(_env_file=None, allowed_directories=[str(tree[0])], llm_provider="openai", llm_model="m", llm_api_key="sk-SECRET")
    with TestClient(create_app(s, build_container(s)), base_url="http://127.0.0.1") as c:
        r = c.get("/api/system/status")
    assert "sk-SECRET" not in r.text and r.json()["llm"]["configured"] is True


def test_status_reports_missing_llm_config(client):
    llm = client.get("/api/system/status").json()["llm"]
    assert llm["configured"] is False and any("LLM_MODEL" in i for i in llm["issues"])


def test_projects_endpoint(client):
    rows = client.get("/api/system/projects").json()["projects"]
    assert rows[0]["name"] == "Proj" and rows[0]["exists"] and rows[0]["approved"]


def test_execute_validation(client):
    assert client.post("/api/agent/execute", json={"message": ""}).status_code == 422
    assert client.post("/api/agent/execute", json={"message": "x", "conversation_id": "bad id!"}).status_code == 422


def test_execute_without_llm_config_is_503(client):
    r = client.post("/api/agent/execute", json={"message": "Open VS Code"})
    assert r.status_code == 503 and r.json()["error"] == "llm_not_configured"


def test_execute_end_to_end_with_scripted_llm(settings, tree):
    with with_llm(settings, [tool_call("validate_folder_path", path=str(tree[0] / "proj")), AIMessage(content="It's approved.")]) as c:
        r = c.post("/api/agent/execute", json={"message": "is proj ok?"})
    body = r.json()
    assert r.status_code == 200 and body["status"] == "completed" and body["response"] == "It's approved."
    assert body["actions"][0]["tool"] == "validate_folder_path" and body["actions"][0]["verified"] is True


def test_chat_keeps_default_conversation(settings):
    with with_llm(settings, [AIMessage(content="a"), AIMessage(content="b")]) as c:
        assert c.post("/api/chat", json={"message": "1"}).json()["conversation_id"] == "default"
        assert c.post("/api/chat", json={"message": "2"}).json()["conversation_id"] == "default"


def test_untrusted_host_rejected(settings):
    c = TestClient(create_app(settings, build_container(settings)), base_url="http://evil.example.com")
    assert c.get("/api/health").status_code == 400
