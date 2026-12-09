import asyncio

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from app.config import Settings
from app.errors import AppError
from app.security.permissions import PermissionManager
from app.services.execution_service import AgentService, compute_status
from app.tools.registry import ToolRegistry
from tests.conftest import ScriptedChatModel, tool_call


def service(settings, ctx, script, level=(2, 2)):
    pm = PermissionManager(*level)
    reg = ToolRegistry(ctx, pm)
    llm = ScriptedChatModel(script=script, seen=[])
    return AgentService(settings, reg, pm, llm_factory=lambda s: llm), llm, reg


def run(svc, msg, conv=None):
    return asyncio.run(svc.run(msg, conv))


def test_llm_selected_tool_is_executed_and_verified(settings, ctx, monkeypatch):
    from app.tools.results import ToolResult
    import app.tools.registry as R
    monkeypatch.setattr(R, "launch_application", lambda apps, name, t: ToolResult.ok(f"Launched {name}", status="verified"))
    svc, llm, _ = service(settings, ctx, [tool_call("open_application", name="Notepad"), AIMessage(content="Notepad is open.")])
    res = run(svc, "Open Notepad")
    assert res.response == "Notepad is open." and res.status == "completed"
    assert [(a["tool"], a["arguments"], a["verified"]) for a in res.actions] == [("open_application", {"name": "Notepad"}, True)]
    assert res.steps == 1 and llm.calls == 2


def test_failed_tool_yields_failed_status(settings, ctx, tree):
    svc, _, _ = service(settings, ctx, [tool_call("validate_folder_path", path=str(tree[1])), AIMessage(content="Not allowed.")])
    res = run(svc, "check outside")
    assert res.status == "failed" and res.actions[0]["error_code"] == "outside_allowed_directories"


def test_unverified_result_adds_verification_note_and_partial(settings, ctx, monkeypatch):
    from app.tools.results import ToolResult
    import app.tools.registry as R
    monkeypatch.setattr(R, "launch_application", lambda *a: ToolResult(True, "requested", False, "dispatched_unverified"))
    svc, llm, _ = service(settings, ctx, [tool_call("open_application", name="x"), AIMessage(content="Requested, unconfirmed.")])
    res = run(svc, "open x")
    assert res.status == "partial"
    second_call_messages = llm.seen[1]
    assert any(isinstance(m, HumanMessage) and "verification-note" in m.content for m in second_call_messages)


def test_no_tool_needed_is_plain_answer(settings, ctx):
    svc, _, _ = service(settings, ctx, [AIMessage(content="Hello!")])
    res = run(svc, "hi")
    assert res.response == "Hello!" and res.actions == [] and res.status == "completed"


def test_permission_denied_blocks_whole_batch(settings, ctx, monkeypatch):
    called = []
    import app.tools.registry as R
    monkeypatch.setattr(R, "launch_application", lambda *a: called.append(a))
    batch = AIMessage(content="", tool_calls=[
        {"name": "get_system_info", "args": {}, "id": "r1"},
        {"name": "open_application", "args": {"name": "notepad"}, "id": "o1"}])
    svc, _, _ = service(settings, ctx, [batch, AIMessage(content="Can't do that.")], level=(1, 1))
    res = run(svc, "do both")
    assert not called
    assert {a["tool"]: a["status"] for a in res.actions} == {"get_system_info": "skipped", "open_application": "permission_denied"}
    assert res.status == "failed"


def test_unknown_tool_is_denied(settings, ctx):
    svc, _, _ = service(settings, ctx, [tool_call("format_disk"), AIMessage(content="No.")])
    res = run(svc, "x")
    assert res.actions[0]["status"] == "permission_denied" and "Unknown tool" in res.actions[0]["message"]


def test_step_limit_stops_runaway_loop(settings, ctx):
    svc, llm, _ = service(settings, ctx, [tool_call("get_system_info")])   # repeats forever
    res = run(svc, "loop")
    assert res.steps == settings.agent_max_steps and "stopped after" in res.response
    assert llm.calls == settings.agent_max_steps


def test_conversation_memory_across_requests(settings, ctx):
    svc, llm, _ = service(settings, ctx, [AIMessage(content="one"), AIMessage(content="two")])
    run(svc, "first", "conv1")
    run(svc, "second", "conv1")
    contents = [m.content for m in llm.seen[1] if isinstance(m, HumanMessage)]
    assert contents == ["first", "second"]
    run(svc, "other thread", "conv2")
    assert [m.content for m in llm.seen[2] if isinstance(m, HumanMessage)] == ["other thread"]


def test_actions_are_scoped_per_task(settings, ctx):
    svc, _, _ = service(settings, ctx, [tool_call("get_system_info"), AIMessage(content="a"), AIMessage(content="b")])
    r1 = run(svc, "q1", "c"); r2 = run(svc, "q2", "c")
    assert len(r1.actions) == 1 and r2.actions == []


def test_llm_not_configured_is_clean_503(settings, ctx):
    pm = PermissionManager(); reg = ToolRegistry(ctx, pm)
    svc = AgentService(Settings(_env_file=None), reg, pm)   # real factory, no config
    with pytest.raises(AppError) as e:
        run(svc, "hi")
    assert e.value.status_code == 503 and e.value.code == "llm_not_configured"


def test_interrupted_thread_is_repaired(settings, ctx):
    svc, llm, _ = service(settings, ctx, [tool_call("get_system_info"), AIMessage(content="ok")])
    graph = svc._get_graph()
    cfg = {"configurable": {"thread_id": "t"}}

    async def scenario():
        # simulate a crash after the LLM asked for a tool but before it ran
        await graph.aupdate_state(cfg, {"messages": [HumanMessage(content="hi"), tool_call("get_system_info", "dangling")]}, as_node="agent")
        await svc._repair_thread(graph, cfg)
        msgs = (await graph.aget_state(cfg)).values["messages"]
        return msgs

    msgs = asyncio.run(scenario())
    assert isinstance(msgs[-1], ToolMessage) and msgs[-1].tool_call_id == "dangling"


def test_compute_status():
    ok = {"success": True, "verified": True}
    assert compute_status([]) == "completed" and compute_status([ok]) == "completed"
    assert compute_status([ok, {"success": False, "verified": False}]) == "partial"
    assert compute_status([{"success": True, "verified": False}]) == "partial"
    assert compute_status([{"success": False, "verified": False}]) == "failed"
