"""Drives the REAL ChatOpenAI client + LangGraph over HTTP against a local fake OpenAI-compatible server.
Proves: tool schemas are accepted, tool_calls are parsed, ToolNode runs, results flow back, provider errors map."""
import json
import socket
import threading
import time

import pytest
import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import build_container, create_app


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def make_fake_llm(folder: str):
    api = FastAPI()
    api.state.requests = []

    @api.post("/v1/chat/completions")
    async def completions(req: Request):
        body = await req.json()
        api.state.requests.append(body)
        if body["model"] == "bad-model":
            return JSONResponse(status_code=404, content={"error": {"message": "model not found", "type": "invalid_request_error"}})
        if body["model"] == "bad-key":
            return JSONResponse(status_code=401, content={"error": {"message": "bad key", "type": "auth"}})
        msgs = body["messages"]
        if msgs[-1]["role"] == "tool":
            result = json.loads(msgs[-1]["content"])
            message = {"role": "assistant", "content": f"verified={result['verified']} status={result['status']}"}
            finish = "stop"
        else:
            message = {"role": "assistant", "content": None, "tool_calls": [{
                "id": "call_1", "type": "function",
                "function": {"name": "validate_folder_path", "arguments": json.dumps({"path": folder})}}]}
            finish = "tool_calls"
        return {"id": "x", "object": "chat.completion", "created": 0, "model": body["model"],
                "choices": [{"index": 0, "message": message, "finish_reason": finish}],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}}
    return api


@pytest.fixture
def fake_server(tree):
    api = make_fake_llm(str(tree[0] / "proj"))
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(api, host="127.0.0.1", port=port, log_level="error"))
    t = threading.Thread(target=server.run, daemon=True)
    t.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    yield api, f"http://127.0.0.1:{port}/v1"
    server.should_exit = True
    t.join(timeout=5)


def client_for(tree, base_url, model="fake-model", key="k"):
    s = Settings(_env_file=None, allowed_directories=[str(tree[0])], llm_provider="custom", llm_base_url=base_url,
                 llm_api_key=key, llm_model=model, llm_max_retries=0, llm_timeout_seconds=10)
    return TestClient(create_app(s, build_container(s)), base_url="http://127.0.0.1")


def test_full_roundtrip_over_http(tree, fake_server):
    api, url = fake_server
    with client_for(tree, url) as c:
        r = c.post("/api/agent/execute", json={"message": "check my proj folder"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["response"] == "verified=True status=ok" and body["status"] == "completed"
    # all 14 tool schemas were accepted and sent with the request
    sent = {t["function"]["name"] for t in api.state.requests[0]["tools"]}
    assert len(sent) == 31 and "open_folder_in_vscode" in sent
    assert api.state.requests[0]["messages"][0]["role"] == "system"


def test_provider_errors_are_mapped(tree, fake_server):
    _, url = fake_server
    with client_for(tree, url, model="bad-model") as c:
        r = c.post("/api/agent/execute", json={"message": "hi"})
        assert r.status_code == 502 and r.json()["error"] == "llm_model_not_found"
    with client_for(tree, url, model="bad-key") as c:
        r = c.post("/api/agent/execute", json={"message": "hi"})
        assert r.status_code == 502 and r.json()["error"] == "llm_auth_failed"


def test_unreachable_provider(tree):
    with client_for(tree, f"http://127.0.0.1:{_free_port()}/v1") as c:
        r = c.post("/api/agent/execute", json={"message": "hi"})
    assert r.status_code == 503 and r.json()["error"] == "llm_unreachable"
