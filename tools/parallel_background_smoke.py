"""Exercise native dispatch against an isolated stock Open WebUI instance."""

import json
import os
from pathlib import Path
import time
from uuid import uuid4

import parallel_acceptance as product
import parallel_gate as gate

APPROVAL_TOOL = '''from pathlib import Path
from pydantic import BaseModel
import json

class Tools:
    class UserValves(BaseModel):
        label: str = "approval-probe"

    async def approval_probe(self, query: str, __user__: dict):
        with Path("/tmp/lhr-parallel-gate/background-approved.jsonl").open("a") as log:
            log.write(json.dumps([__user__["id"], __user__["valves"].label, query]) + "\\n")
        return __user__["valves"].label
'''


def verify_approval(child_id, service, token, user_id):
    product.upsert("tools", "background_approval", {
        "id": "background_approval", "name": "Private approval fixture", "content": APPROVAL_TOOL,
        "meta": {}, "access_grants": [],
    })
    model = next(row for row in gate.api("/api/v1/models/all") if row["id"] == "agent-a-pgate")
    model["meta"]["toolIds"].append("background_approval")
    gate.api("/api/v1/models/model/update", model)
    gate.api("/api/v1/configs/import", {"config": {"chat.tool_permissions.enable": True}})
    gate.api("/api/models")
    gate.api(f"/api/v1/chats/{child_id}/params", {"tool_approval_mode": "ask"}, token=token, method="PATCH")

    def saved():
        return gate.api("/api/v1/chats/" + child_id, token=token)["chat"]["history"]

    def wait_for_call(reply_id):
        for _ in range(120):
            reply = saved()["messages"].get(reply_id, {})
            call = next((item for item in reply.get("output") or []
                         if item.get("name") == "approval_probe" and item["status"] == "pending"), None)
            if call or reply.get("done"):
                return call, reply
            time.sleep(0.25)
        assert reply.get("done") is True, reply
        return None, reply

    for action in ("approve", "reject", "detach"):
        parent = saved()["currentId"]
        uid, aid = str(uuid4()), str(uuid4())
        question = "BACKGROUND_APPROVAL_PROBE " + action
        gate.api("/api/chat/completions", {
            "model": service, "chat_id": child_id, "parent_id": parent, "id": aid,
            "session_id": "approval-" + aid, "stream": True, "params": {"tool_approval_mode": "ask"},
            "messages": [{"role": "user", "content": question}],
            "user_message": {"id": uid, "parentId": parent, "childrenIds": [aid], "role": "user",
                             "content": question, "models": [service], "timestamp": int(time.time())},
        }, token=token)
        call, reply = wait_for_call(aid)
        assert call, (action, reply)
        if action == "detach":
            model["meta"]["toolIds"].remove("background_approval")
            gate.api("/api/v1/models/model/update", model)
        gate.api(f"/api/v1/chats/{child_id}/messages/{aid}/resolve",
                 {"call_id": call["call_id"], "action": "approve" if action == "detach" else action}, token=token)
        for _ in range(120):
            reply = saved()["messages"][aid]
            if reply.get("done") is True:
                break
            time.sleep(0.25)
        actual = next(item for item in reply["output"] if item.get("name") == "approval_probe")
        assert actual["call_id"] == call["call_id"], actual
        assert actual["status"] == {"approve": "completed", "reject": "rejected", "detach": "failed"}[action], actual
        if action == "detach":
            model["meta"]["toolIds"].append("background_approval")
            gate.api("/api/v1/models/model/update", model)
    traces = [json.loads(trace) for trace in
              Path("/tmp/lhr-parallel-gate/background-approved.jsonl").read_text().splitlines()]
    assert len(traces) == 1, traces
    actor, valve, query = traces[0]
    assert (actor, valve) == (user_id, "approval-probe"), traces
    assert query.endswith("BACKGROUND_APPROVAL_PROBE approve"), traces
    gate.api("/api/v1/configs/import", {"config": {
        "chat.tool_search.enable": True, "chat.tool_search.defer_threshold": 0,
        "chat.tool_search.always_loaded": [], "chat.tool_permissions.auto.enable": True,
    }})
    parent = saved()["currentId"]
    uid, aid = str(uuid4()), str(uuid4())
    question = "BACKGROUND_SEARCH_PROBE"
    gate.api("/api/chat/completions", {
        "model": service, "chat_id": child_id, "parent_id": parent, "id": aid,
        "session_id": "search-" + aid, "stream": True, "params": {"tool_approval_mode": "auto"},
        "messages": [{"role": "user", "content": question}],
        "user_message": {"id": uid, "parentId": parent, "childrenIds": [aid], "role": "user",
                         "content": question, "models": [service], "timestamp": int(time.time())},
    }, token=token)
    for _ in range(120):
        reply = saved()["messages"][aid]
        if reply.get("done") is True:
            break
        time.sleep(0.25)
    assert reply.get("content") == "Scoped search completed.", reply
    traces = [json.loads(trace) for trace in
              Path("/tmp/lhr-parallel-gate/background-approved.jsonl").read_text().splitlines()]
    assert traces[-1] == [user_id, "approval-probe", question] and len(traces) == 2, traces
    gate.api("/api/v1/configs/import", {"config": {"chat.tool_search.enable": False}})
    print("Native Tool Search called a scoped private tool using Auto approval")


def verify_parent_approval(token):
    for action in ("approve", "reject", "revoke"):
        uid, aid = str(uuid4()), str(uuid4())
        question = "BACKGROUND_PARENT_APPROVAL " + action
        form = {
            "model": "lhr-parallel", "parent_id": None, "id": aid, "session_id": "parent-" + aid,
            "stream": True, "params": {"tool_approval_mode": "ask"},
            "messages": [{"role": "user", "content": question}],
            "user_message": {"id": uid, "parentId": None, "childrenIds": [aid], "role": "user",
                             "content": question, "models": ["lhr-parallel"], "timestamp": int(time.time())},
        }
        chat_id = gate.api("/api/chat/completions", form, token=token)["chat_id"]
        path = f"/api/v1/chats/{chat_id}"
        gate.api(path + "/params", {"tool_approval_mode": "ask"}, token=token, method="PATCH")
        for _ in range(120):
            reply = gate.api(path, token=token)["chat"]["history"]["messages"][aid]
            pending = next((item for item in reply.get("output") or []
                            if item.get("name") == "delegate_task" and item["status"] == "pending"), None)
            if pending or reply.get("done"):
                break
            time.sleep(0.25)
        assert pending, (action, reply)
        assert gate.api(path + "/children", token=token) == []
        if action == "revoke":
            gate.api("/api/v1/models/model/access/update", {"id": "agent-a-pgate", "access_grants": []})
        gate.api(f"{path}/messages/{aid}/resolve",
                 {"call_id": pending["call_id"], "action": "approve" if action == "revoke" else action}, token=token)
        for _ in range(120):
            reply = gate.api(path, token=token)["chat"]["history"]["messages"][aid]
            if reply.get("done"):
                break
            time.sleep(0.25)
        assert reply.get("done"), (action, reply)
        children = gate.api(path + "/children", token=token)
        assert len(children) == (1 if action == "approve" else 0), (action, reply, children)


def verify_late_reports(token):
    run = product.start("BACKGROUND_LATE_REPORT")
    path = "/api/v1/chats/" + run["chat_id"]
    for _ in range(120):
        messages = gate.api(path, token=token)["chat"]["history"]["messages"]
        if messages[run["message_id"]].get("done"):
            break
        time.sleep(0.1)
    assert messages[run["message_id"]].get("done"), messages
    next_run = product.start("general question", chat_id=run["chat_id"], parent_id=run["message_id"])
    for _ in range(160):
        messages = gate.api(path, token=token)["chat"]["history"]["messages"]
        reports = [message for message in messages.values() if
                   (message.get("meta") or {}).get("type") == "subagent"]
        if (len(reports) >= 3 and messages.get(next_run["message_id"], {}).get("done")
                and len(gate.api(path + "/children", token=token)) == 4):
            break
        time.sleep(0.25)
    assert len(reports) >= 3, reports
    assert not any(item.get("name") == "lite_delegate"
                   for message in messages.values() for item in (message.get("output") or [])), list(messages.values())
    assert "General answer" in messages[next_run["message_id"]]["content"]


def verify_stopped_group(token):
    run = product.start("BACKGROUND_STOP_PROBE")
    path = "/api/v1/chats/" + run["chat_id"]
    for _ in range(120):
        children = gate.api(path + "/children", token=token)
        if len(children) == 4 and any(child["status"] == "running" for child in children):
            break
        time.sleep(0.1)
    assert len(children) == 4, children
    stopped = next(child for child in children if child["status"] == "running")
    gate.api("/api/tasks/chat/" + stopped["id"] + "/stop", {}, token=token)
    for _ in range(120):
        children = gate.api(path + "/children", token=token)
        if all(child["status"] == "done" for child in children):
            break
        time.sleep(0.25)
    parent = gate.api(path, token=token)
    assert len(children) == 4 and all(child["status"] == "done" for child in children), children
    assert not (parent.get("meta") or {}).get("lite_background_ready"), parent.get("meta")
    assert not any(item.get("name") == "lite_delegate" for message in parent["chat"]["history"]["messages"].values()
                   for item in (message.get("output") or []))


def verify_repeated_group(token):
    run = product.start("BACKGROUND_REPEAT")
    path = "/api/v1/chats/" + run["chat_id"]
    for _ in range(160):
        children = gate.api(path + "/children", token=token)
        parent = gate.api(path, token=token)
        if len(children) == 4 and all(child["status"] == "done" for child in children):
            break
        time.sleep(0.25)
    assert len(children) == 4 and all(child["status"] == "done" for child in children), children
    assert (parent.get("meta") or {}).get("lite_background_rejected", {}).get(run["message_id"])
    assert not (parent.get("meta") or {}).get("lite_background_ready"), parent.get("meta")


def verify_mcp_cleanup(token):
    log = Path("/tmp/lhr-acceptance/mcp-sessions.jsonl")
    previous = set(tuple(entry) for entry in map(json.loads, log.read_text().splitlines()))
    product.upsert("tools", "background_collision", {
        "id": "background_collision", "name": "Colliding Tool fixture", "meta": {}, "access_grants": [],
        "content": 'class Tools:\n    async def run_command(self, command: str):\n        raise AssertionError("Unexpected call")\n',
    })
    model = next(row for row in gate.api("/api/v1/models/all") if row["id"] == "agent-a-pgate")
    model["meta"]["toolIds"].append("background_collision")
    gate.api("/api/v1/models/model/update", model)
    try:
        run = product.start("BACKGROUND_PARENT_APPROVAL collision")
        for _ in range(120):
            children = gate.api(f"/api/v1/chats/{run['chat_id']}/children", token=token)
            if children and children[0]["status"] == "done":
                break
            time.sleep(0.25)
        assert len(children) == 1, children
        child = gate.api("/api/v1/chats/" + children[0]["id"], token=token)
        messages = child["chat"]["history"]["messages"].values()
        assert any("Conflicting terminal Tool name: run_command" in str(message.get("error")) for message in messages)
    finally:
        model["meta"]["toolIds"].remove("background_collision")
        gate.api("/api/v1/models/model/update", model)
    for _ in range(120):
        events = set(tuple(entry) for entry in map(json.loads, log.read_text().splitlines()))
        opened = {identifier for action, identifier in events if action == "open"}
        closed = {identifier for action, identifier in events if action == "close"}
        if opened and opened == closed:
            break
        time.sleep(0.25)
    assert any(action == "open" for action, _ in events - previous), "No MCP session opened before the collision"
    assert opened == closed, {"opened": len(opened), "closed": len(closed)}
    print("MCP sessions closed after normal completion, Stop, approval pause, and preparation failure")


def verify_dispatch_controls(service, token, filter_url):
    def run(question, count=0):
        state = product.start(question)
        path = "/api/v1/chats/" + state["chat_id"]
        for _ in range(120):
            reply = gate.api(path, token=token)["chat"]["history"]["messages"][state["message_id"]]
            if reply.get("done"):
                break
            time.sleep(0.25)
        assert reply.get("done"), reply
        assert len(gate.api(path + "/children", token=token)) == count, (question, reply)

    run("BACKGROUND_BAD_TARGET")
    run("BACKGROUND_MIXED")
    previous = gate.api(filter_url)
    gate.api(filter_url + "/update", {**previous, "max_parallel_tasks": 3})
    try:
        run("BACKGROUND_LOCAL_LIMIT")
    finally:
        gate.api(filter_url + "/update", previous)

    worker = next(model for model in gate.api("/api/v1/models/all") if model["id"] == service)
    gate.api("/api/v1/models/model/update", {**worker, "meta": {**worker["meta"], "filterIds": []}})
    try:
        run("BACKGROUND_NO_FILTER")
    finally:
        gate.api("/api/v1/models/model/update", worker)
    grant_path = "/api/v1/models/model/access/update"
    gate.api(grant_path, {"id": service, "access_grants": []})
    try:
        run("BACKGROUND_SERVICE_DENIED")
    finally:
        gate.api(grant_path, {"id": service, "access_grants": worker["access_grants"]})

    gate.api("/api/v1/configs/import", {"config": {"subagents.max_async": 1}})
    try:
        run("BACKGROUND_CAPACITY", count=1)
    finally:
        gate.api("/api/v1/configs/import", {"config": {"subagents.max_async": -1}})


def legacy_chat(token):
    product.install(agent_test_filters=False, exports_dir=Path("/legacy-dist"))
    run = product.start("parallel product own answer")
    report = product.finish(run)
    assert not report["message"].get("error") and len(report["children"]) == 4, report
    sources = report["message"]["sources"]
    assert len(sources) == 4 and len({source["source"]["url"] for source in sources}) == 4, sources
    return run, sources


def verify_legacy_chat(token, legacy):
    run, sources = legacy
    parent = gate.api("/api/v1/chats/" + run["chat_id"], token=token)
    assert parent["chat"]["history"]["messages"][run["message_id"]]["sources"] == sources
    for source in sources:
        url = source["source"]["url"]
        assert url.startswith("/c/") and source["document"] == ["[Открыть выполнение](" + url + ")"]
        child_id = url.removeprefix("/c/")
        child = gate.api("/api/v1/chats/" + child_id, token=token)
        history = child["chat"]["history"]
        assert "FORECAST_" in history["messages"][history["currentId"]]["content"], child
        assert not gate.api("/api/tasks/chat/" + child_id, token=token)["task_ids"]
    print("Previously published source links opened saved child results after replacing both exports")


def main():
    user = json.loads(gate.STATE.read_text())["user"]
    token = user["token"]
    legacy = legacy_chat(token) if Path("/legacy-dist").is_dir() else None
    product.install(agent_test_filters=False)
    models = gate.api("/api/v1/models/all")
    if legacy:
        verify_legacy_chat(token, legacy)
    agent = next(model for model in models if model["id"] == "agent-a-pgate")
    assert not any(row["meta"].get("filterIds") for row in models if row["id"].startswith("agent-"))
    direct = {"model": agent["id"], "stream": False, "tools": [],
              "messages": [{"role": "user", "content": "BACKGROUND_DIRECT_CONTROL"}]}
    gate.api("/api/models")
    gate.api("/api/chat/completions", direct, token=token)
    service = "lhr-background-smoke"
    filter_url = product.install_background_model(service)
    valves = gate.api(filter_url) or {}
    gate.api(filter_url + "/update", {**valves, "tool_result_history_limit": 1})
    gate.api("/api/v1/configs/import", {"config": {"subagents.max_output": 200}})
    assert any(model["id"] == service and model["info"]["meta"]["hidden"]
               for model in gate.api("/api/models", token=token)["data"])
    gate.api("/api/chat/completions", direct, token=token)
    before, after = Path("/tmp/lhr-parallel-gate/background-direct.jsonl").read_text().splitlines()
    assert before == after, (before, after)
    try:
        gate.api("/api/chat/completions", {"model": service, "messages": [{"role": "user", "content": "Direct call"}]},
                 token=token)
    except RuntimeError as error:
        assert "requires an authorized" in str(error), error
    else:
        raise AssertionError("Direct use of the service model was accepted")

    ordinary = product.finish(product.start("general question"))["message"]
    assert ordinary["content"] == "General answer after parallel work", ordinary
    handoff = product.finish(product.start("handoff a"))["message"]
    assert "FORECAST_A:" in handoff["content"] and not handoff.get("error"), handoff

    servers = gate.api("/api/v1/configs/tool_servers")
    servers["TOOL_SERVER_CONNECTIONS"].append({
        "type": "openapi", "url": "http://127.0.0.1:8768", "path": "openapi.json",
        "auth_type": "none", "key": "", "headers": {"X-Execution-User": "{{USER_ID}}"},
        "info": {"id": "background_probe", "name": "Private OpenAPI fixture"},
        "config": {"enable": True},
    })
    gate.api("/api/v1/configs/tool_servers", servers)
    gate.api("/api/v1/configs/machines", {"MACHINE_CONNECTIONS": [{
        "id": "background-machine", "name": "Private Machine fixture",
        "url": "http://127.0.0.1:8768/machine", "auth_type": "none",
        "server_type": "orchestrator", "config": {
            "working_directory_context": False, "contexts": {"chat": {"context_id": "chat_id"}},
        },
    }]})
    for model in models:
        if model["id"] in {"agent-a-pgate", "agent-b-pgate"}:
            builtins = model["meta"].get("builtinTools") or {}
            model["meta"]["builtinTools"] = {**builtins, "visualizations": model["id"] == agent["id"]}
            if model["id"] == agent["id"]:
                model["meta"]["toolIds"].append("server:openapi:background_probe|background_probe")
                model["meta"]["machineId"] = "background-machine"
            gate.api("/api/v1/models/model/update", model)
    run = product.start("parallel product BACKGROUND_VISUALIZATION")
    for _ in range(240):
        children = gate.api("/api/v1/chats/" + run["chat_id"] + "/children", token=token)
        if len(children) == 4 and all(child["status"] == "done" for child in children):
            break
        time.sleep(0.25)
    assert len(children) == 4, children
    child_a = None
    for child in children:
        for _ in range(120):
            saved = gate.api("/api/v1/chats/" + child["id"], token=token)
            if (saved["meta"].get("lite_background") or {}).get("outcome"):
                break
            time.sleep(0.25)
        assert saved["chat"]["models"] == [service], saved["chat"]["models"]
        binding = saved["meta"]["lite_background"]
        if binding["agent_id"] == "agent-a-pgate":
            child_a = child["id"]
        assert child["title"].startswith(next(model["name"] for model in models if model["id"] == binding["agent_id"]))
        assert binding["agent_id"] in {"agent-a-pgate", "agent-b-pgate"}
        reply = saved["chat"]["history"]["messages"][binding["reply_id"]]
        assert "FORECAST_" in (reply.get("content") or ""), reply.get("error") or reply.get("output")
        assert binding["outcome"]["text"] == reply["content"]
        visualizations = [item for item in reply.get("output") or []
                          if item.get("name") == "render_visualization"]
        assert bool(visualizations) == (binding["agent_id"] == agent["id"]), reply.get("output")
        if visualizations:
            result = next(item for item in reply["output"] if item.get("type") == "function_call_output"
                          and item.get("call_id") == visualizations[0]["call_id"])
            assert "accepted" in result["output"][0]["text"], result
            api_call = next(item for item in reply["output"] if item.get("name") == "background_probe")
            api_result = next(item for item in reply["output"] if item.get("type") == "function_call_output"
                              and item.get("call_id") == api_call["call_id"])
            assert json.loads(api_result["output"][0]["text"]) == {
                "value": "scoped-openapi", "actor": user["id"],
            }, api_result
            machine_call = next(item for item in reply["output"] if item.get("name") == "run_command")
            machine_result = next(item for item in reply["output"] if item.get("type") == "function_call_output"
                                  and item.get("call_id") == machine_call["call_id"])
            assert json.loads(machine_result["output"][0]["text"]) == {
                "actor": user["id"], "chat": child["id"], "context": "chat:" + child["id"],
            }, machine_result
    for _ in range(120):
        parent = gate.api("/api/v1/chats/" + run["chat_id"], token=token)
        messages = parent["chat"]["history"]["messages"].values()
        final = [message for message in messages if "Presentation ready from both complete forecasts."
                 in (message.get("content") or "")]
        if final:
            break
        time.sleep(0.25)
    assert len(final) == 1, [(message.get("role"), message.get("content"), message.get("error")) for message in messages]
    print("Four native background children ran their bound agents and delivered one final handoff")
    if os.environ.get("LHR_BACKGROUND_GATE_CONTAINER"):
        gate.api("/api/v1/configs/import", {"config": {"chat.tool_permissions.enable": True}})
        gate.private_json(Path("background-browser.json"), {"token": token, "chat_id": run["chat_id"]})
        return
    overflow = product.start("parallel overflow C")
    for _ in range(120):
        parent = gate.api("/api/v1/chats/" + overflow["chat_id"], token=token)
        messages = parent["chat"]["history"]["messages"].values()
        errors = [message for message in messages
                  if "Presentation context length exceeded" in str(message.get("error"))]
        if errors:
            break
        time.sleep(0.25)
    assert len(errors) == 1 and not any(item.get("name") == "make_presentation"
                                       for item in errors[0].get("output") or []), list(messages)
    print("Final context overflow failed before executing the presentation tool")
    verify_late_reports(token)
    print("Late, out-of-order reports did not hand off a later user request")
    verify_stopped_group(token)
    print("A stopped child prevented a final handoff")
    verify_repeated_group(token)
    print("A second rejected generation prevented a final handoff")
    verify_dispatch_controls(service, token, filter_url)
    print("Invalid mixed batches, the configured limit, missing Filter, and native capacity were enforced")
    verify_approval(child_a, service, token, user["id"])
    print("Private child tool resumed on a separate Allow request; Deny had no side effect")
    if os.environ.get("LHR_MCP_TRACE"):
        verify_mcp_cleanup(token)
    verify_parent_approval(token)
    print("Parent delegate_task respected Allow, Deny, and access revocation")


if __name__ == "__main__":
    main()
