"""Exercise native dispatch against an isolated stock Open WebUI instance."""

import base64
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import time
from urllib.request import Request, urlopen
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

INLET_FILTER = '''from pathlib import Path
from uuid import uuid4

class Filter:
    async def inlet(self, body: dict):
        marker = uuid4().hex
        with Path("/tmp/lhr-parallel-gate/background-inlets.log").open("a") as log:
            log.write(marker + "\\n")
        body["messages"].insert(0, {"role": "system", "content": "INLET_FIXTURE=" + marker})
        return body
'''


def install_approval_tool():
    product.upsert("tools", "background_approval", {
        "id": "background_approval", "name": "Private approval fixture", "content": APPROVAL_TOOL,
        "meta": {}, "access_grants": [],
    })
    model = next(row for row in gate.api("/api/v1/models/all") if row["id"] == "agent-a-pgate")
    if "background_approval" not in model["meta"]["toolIds"]:
        model["meta"]["toolIds"].append("background_approval")
    gate.api("/api/v1/models/model/update", model)
    gate.api("/api/v1/configs/import", {"config": {"chat.tool_permissions.enable": True}})
    gate.api("/api/models")
    return model


def verify_approval(child_id, service, token, user_id):
    model = install_approval_tool()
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
    log = Path("background-approved.jsonl")
    traces = [trace for trace in map(json.loads, log.read_text().splitlines()) if not trace[2].endswith("legacy")]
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
    traces = [trace for trace in map(json.loads, log.read_text().splitlines()) if not trace[2].endswith("legacy")]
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


def verify_sequential_approval(token, transport, user_id, decision="approve"):
    uid, aid = str(uuid4()), str(uuid4())
    question = f"BACKGROUND_PARENT_APPROVAL SEQUENTIAL {uid}"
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
    expected = {}
    decided = set()
    for action in ("approve", decision):
        for _ in range(120):
            reply = gate.api(path, token=token)["chat"]["history"]["messages"][aid]
            pending = next((item for item in reply.get("output") or []
                            if item.get("name") == "delegate_task" and item["status"] == "pending"
                            and item["call_id"] not in decided), None)
            if pending or reply.get("done"):
                break
            time.sleep(0.25)
        assert pending, reply
        assignment = json.loads(pending["arguments"])
        decided.add(pending["call_id"])
        if action == "approve":
            expected[pending["call_id"]] = (transport, assignment["agent_id"], aid, user_id)
        if action == "revoke":
            original = next(row for row in gate.api("/api/v1/models/all") if row["id"] == assignment["agent_id"])
            gate.api("/api/v1/models/model/access/update", {"id": original["id"], "access_grants": []})
        gate.api(f"{path}/messages/{aid}/resolve",
                 {"call_id": pending["call_id"], "action": "approve" if action == "revoke" else action}, token=token)
    for _ in range(120):
        parent = gate.api(path, token=token)
        if parent["chat"]["history"]["messages"][aid].get("done"):
            break
        time.sleep(0.25)
    assert parent["chat"]["history"]["messages"][aid].get("done"), parent
    if decision == "revoke":
        gate.api("/api/v1/models/model/access/update", {"id": original["id"], "access_grants": original["access_grants"]})
    children = gate.api(path + "/children", token=token)
    rows = [gate.api(f"/api/v1/chats/{child['id']}", token=token) for child in children]
    observed = {}
    for row in rows:
        binding = row["meta"].get("lite_background", {}).get("value") or {}
        observed[binding.get("call_id")] = (row["chat"]["models"][0], binding.get("agent_id"),
                                             binding.get("parent_message_id"), binding.get("user_id"))
        assert row["user_id"] == user_id, row["user_id"]
    trace = Path("background-dispatch.jsonl")
    expected_models = {"a": {"pgate-a"}, "b": {"pgate-b"} if decision == "approve" else set()}
    for _ in range(120):
        requests = [item for item in map(json.loads, trace.read_text().splitlines()) if uid in item["task"]]
        provider_models = {letter: {item['model'] for item in requests
                                   if item['task'].startswith(f'APPROVAL_ASSIGNMENT_{letter}')}
                           for letter in 'ab'}
        if all(not gate.api(f"/api/tasks/chat/{row['id']}", token=token)["task_ids"] for row in rows):
            break
        time.sleep(0.25)
    print("Sequential decisions", decision, expected, observed, provider_models, flush=True)
    assert len(rows) == len(expected) and observed == expected, (expected, observed)
    assert provider_models == expected_models, requests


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
        parent = gate.api(path, token=token)
        messages = parent["chat"]["history"]["messages"]
        record = parent["meta"].get("lite_background_ready", {}).get(run["message_id"], {}).get("value", {})
        reports = [messages[report_id] for report_id in record.get("reports", [])]
        reported_children = {
            child_id for message in reports for meta in [message["meta"]]
            for child_id in meta.get("subagent_chat_ids", [meta.get("subagent_chat_id")])
        }
        children = set(gate.children(run["chat_id"]))
        if len(children) == 4 and children == reported_children and messages.get(next_run["message_id"], {}).get("done"):
            break
        time.sleep(0.25)
    assert len(children) == 4 and reported_children == children, (reports, children)
    assert any("Late report" in report["content"] for report in reports), reports
    assert not record.get("accepted"), record
    assert not any(item.get("name") == "lite_delegate"
                   for message in messages.values() for item in (message.get("output") or [])), list(messages.values())
    assert "General answer" in messages[next_run["message_id"]]["content"]


def wait_for_parent_text(run, token, text):
    path = f"/api/v1/chats/{run['chat_id']}"
    for _ in range(160):
        parent = gate.api(path, token=token)
        messages = list(parent["chat"]["history"]["messages"].values())
        if any(text in (message.get("content") or "") for message in messages if message.get("role") == "assistant"):
            return messages
        time.sleep(0.25)
    raise AssertionError([(message.get("content"), message.get("error")) for message in messages])


def verify_result_packets(token):
    for question, text in (
            ("BACKGROUND_TWO own answer", "Router used the full results."),
            ("BACKGROUND_TWO", "Presentation ready from both complete forecasts."),
            ("BACKGROUND_TWO BACKGROUND_SAME_AGENT", "Presentation ready from both complete forecasts.")):
        run = product.start(question)
        wait_for_parent_text(run, token, text)
        children = gate.children(run["chat_id"])
        assert len(children) == 2, children
        children = [gate.api(f"/api/v1/chats/{child}", token=token)["meta"]["lite_background"]["value"] for child in children]
        assert len({child["call_id"] for child in children}) == 2, children
        agents = sorted(child["agent_id"] for child in children)
        assert agents == ["agent-a-pgate", "agent-a-pgate" if "SAME_AGENT" in question else "agent-b-pgate"], agents

    run = product.start("BACKGROUND_TWO BACKGROUND_PARTIAL")
    path = f"/api/v1/chats/{run['chat_id']}"
    try:
        for _ in range(120):
            for entry in gate.api(path + "/children", token=token):
                child = gate.api(f"/api/v1/chats/{entry['id']}", token=token)
                binding = child["meta"].get("lite_background", {}).get("value") or {}
                if binding.get("agent_id") != "agent-a-pgate" or entry["status"] != "done":
                    continue
                original_reply = child["chat"]["history"]["messages"][binding["reply_id"]]
                if binding.get("outcome") and original_reply.get("done") and original_reply.get("files"):
                    break
            else:
                time.sleep(0.25)
                continue
            break
        else:
            raise AssertionError("Agent A did not produce its full answer and file")
        original_text = binding["outcome"]["result"]
        assert original_text.startswith("FORECAST_A:") and len(original_text) > 3000
        worker_path = f"/api/v1/chats/{entry['id']}"
        changed = gate.api(f"{worker_path}/messages/{binding['reply_id']}",
                           {"content": "Edited worker response"}, token=token)
        assert changed["chat"]["history"]["messages"][binding["reply_id"]]["content"] == "Edited worker response"
        child_run = product.start("BACKGROUND_CHILD_FOLLOWUP", chat_id=entry["id"], parent_id=binding["reply_id"])
        assert product.finish(child_run)["message"]["content"] == "Unrelated child follow-up"
        artifact = original_reply["files"][0]["id"]
        try:
            gate.api(f"/api/v1/files/{artifact}", token=token, method="DELETE")
        except RuntimeError as error:
            # OWUI's slim offline fixture can fail vector cleanup after deleting the file row.
            assert "Error deleting files" in str(error), error
        try:
            gate.api(f"/api/v1/files/{artifact}", token=token)
        except RuntimeError as error:
            assert ": 404:" in str(error), error
        else:
            raise AssertionError("Deleted artifact was still readable")
    finally:
        Path("background-partial-released").touch()
    messages = wait_for_parent_text(run, token, "Router preserved partial results.")
    assert not any(item.get("name") == "lite_delegate" for message in messages for item in message.get("output") or [])
    original = next(reply for reply in messages if reply.get("content") == "Router preserved partial results.")
    by_id = {message["id"]: message for message in messages}
    report = by_id[original["parentId"]]
    record = gate.api(path, token=token)["meta"]["lite_background_ready"][run["message_id"]]["value"]
    assert report["id"] in record["reports"] and not record.get("accepted"), record
    assert original_text not in report["content"], report["id"]
    reply_id = str(uuid4())
    gate.api("/api/chat/completions", {
        "model": "lhr-parallel", "chat_id": run["chat_id"], "parent_id": report["parentId"], "id": reply_id,
        "session_id": "partial-replay-" + reply_id, "stream": True, "params": {"tool_approval_mode": "full"},
        "messages": [{"role": "user", "content": report["content"]}], "user_message": report,
        "regeneration_message_id": original["id"],
    }, token=token)
    replayed = product.finish({**run, "message_id": reply_id})
    assert replayed["message"]["content"] == original["content"], replayed["message"]
    assert len(replayed["children"]) == 2, replayed["children"]
    assert not any(item.get("name") == "lite_delegate" for item in replayed["message"].get("output") or [])
    print("Router and C received complete packets; the partial packet kept A's original reply and omitted its revoked file")


def verify_tool_artifact(token):
    def artifact(run):
        for child_id in gate.children(run["chat_id"]):
            child = gate.api(f"/api/v1/chats/{child_id}", token=token)
            binding = child["meta"]["lite_background"]["value"]
            if binding["agent_id"] != "agent-a-pgate":
                continue
            reply = child["chat"]["history"]["messages"][binding["reply_id"]]
            assert not reply.get("files"), reply.get("files")
            calls = {item["call_id"] for item in reply["output"] if item.get("name") == "profile_finish"}
            urls = {part["image_url"] for item in reply["output"] if item.get("type") == "function_call_output"
                    and item.get("call_id") in calls for part in item["output"] if part.get("type") == "input_image"}
            identifiers = [file["id"] for file in binding["outcome"]["files"]]
            assert identifiers and len(identifiers) == len(set(identifiers)), identifiers
            assert any(f"/api/v1/files/{identifiers[0]}/content" in url for url in urls), [url[:120] for url in urls]
            return identifiers[0]
        raise AssertionError("A's original Tool artifact could not be found")

    complete = product.start("BACKGROUND_TWO BACKGROUND_TOOL_ARTIFACT")
    messages = wait_for_parent_text(complete, token, "Presentation ready from both complete forecasts.")
    assert len(gate.children(complete["chat_id"])) == 2
    assert artifact(complete)
    final = next(m for m in messages if "Presentation ready from both complete forecasts." in (m.get("content") or ""))
    assert any(item.get("name") == "make_presentation" and item["status"] == "completed" for item in final["output"])

    run = product.start("BACKGROUND_TWO BACKGROUND_TOOL_ARTIFACT BACKGROUND_ARTIFACT_REVOKE")
    path = f"/api/v1/chats/{run['chat_id']}"
    failure = None
    for _ in range(160):
        parent = gate.api(path, token=token)
        history = parent["chat"]["history"]["messages"]
        failure = next((message for message in history.values()
                        if "Injected pause before artifact delivery" in str(message.get("error"))), None)
        if failure and not gate.api(f"/api/tasks/chat/{run['chat_id']}", token=token)["task_ids"]:
            break
        time.sleep(0.25)
    assert failure, [(message["id"], message.get("error")) for message in history.values()]
    identifier = artifact(run)
    try:
        gate.api(f"/api/v1/files/{identifier}", token=token, method="DELETE")
    except RuntimeError as error:
        assert "Error deleting files" in str(error), error
    report = history[failure["parentId"]]
    reply_id = str(uuid4())
    Path("background-artifact-retry").touch()
    gate.api("/api/chat/completions", {
        "model": "lhr-parallel", "chat_id": run["chat_id"], "parent_id": report["parentId"], "id": reply_id,
        "session_id": "artifact-replay-" + reply_id, "stream": True, "params": {"tool_approval_mode": "full"},
        "messages": [{"role": "user", "content": report["content"]}], "user_message": report,
        "regeneration_message_id": failure["id"],
    }, token=token)
    replayed = product.finish({**run, "message_id": reply_id})
    assert "required background artifact" in str(replayed["message"].get("error")), replayed["message"].get("error")
    assert len(replayed["children"]) == 2 and not any(
        item.get("name") == "make_presentation" for item in replayed["message"].get("output") or [])
    print("C opened an artifact saved only in Tool output; replay surfaced a revoked required input")


def verify_full_tool_search(token, filter_url):
    config = gate.api("/api/v1/configs/export")
    valves = gate.api(filter_url)
    agent = next(model for model in gate.api("/api/v1/models/all") if model["id"] == "agent-a-pgate")
    release = Path("background-search-revoke-released")
    try:
        gate.api(filter_url + "/update", {**valves, "tool_result_history_limit": 0})
        gate.api("/api/v1/configs/import", {"config": {
            "chat.tool_search.enable": True, "chat.tool_search.defer_threshold": 0,
            "chat.tool_search.always_loaded": [],
        }})
        run = product.start("BACKGROUND_TWO BACKGROUND_SEARCH_FULL")
        wait_for_parent_text(run, token, "Search group complete.")
        assert len(gate.children(run["chat_id"])) == 2

        run = product.start("BACKGROUND_TWO BACKGROUND_SEARCH_FULL_REVOKE")
        for _ in range(160):
            if Path("background-search-revoke-paused").exists():
                break
            time.sleep(0.25)
        assert Path("background-search-revoke-paused").exists()
        meta = {**agent["meta"], "toolIds": [tool for tool in agent["meta"]["toolIds"] if tool != "pgate_lookup_a"]}
        gate.api("/api/v1/models/model/update", {**agent, "meta": meta})
        release.touch()
        wait_for_parent_text(run, token, "Search group complete.")
        assert len(gate.children(run["chat_id"])) == 2
    finally:
        release.touch()
        gate.api("/api/v1/models/model/update", agent)
        gate.api(filter_url + "/update", valves)
        gate.api("/api/v1/configs/import", {"config": config})
    print("Both workers kept their own Tool Search pair at N=0; the revoked operation was absent")


def verify_provider_reasoning(token):
    config = gate.api("/openai/config")
    index = next(str(i) for i, url in enumerate(config["OPENAI_API_BASE_URLS"]) if url.endswith(":8768/v1"))
    connections = dict(config.get("OPENAI_API_CONFIGS") or {})
    connections[index] = {**(connections.get(index) or {}), "provider": "vllm"}
    try:
        gate.api("/openai/config/update", {**config, "OPENAI_API_CONFIGS": connections})
        gate.api("/api/models")
        handoff = product.finish(product.start("handoff a BACKGROUND_REASONING"))["message"]
        assert handoff["content"].startswith("FORECAST_A:") and not handoff.get("error"), handoff
        run = product.start("BACKGROUND_TWO BACKGROUND_REASONING")
        wait_for_parent_text(run, token, "Presentation ready from both complete forecasts.")
        assert len(gate.children(run["chat_id"])) == 2
    finally:
        gate.api("/openai/config/update", config)
        gate.api("/api/models")
    print("Provider fields kept ordered reasoning with each executor and dropped the previous executor's reasoning")


def verify_selected_image(token):
    png = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+a0bgAAAAASUVORK5CYII=")
    files = []
    for name in ("selected.png", "unselected.png"):
        boundary = uuid4().hex
        prefix = (f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{name}"\r\n'
                  'Content-Type: image/png\r\n\r\n').encode()
        request = Request(gate.BASE + "/api/v1/files/?process=false", data=prefix + png + f"\r\n--{boundary}--\r\n".encode(),
                          headers={"Authorization": f"Bearer {token}",
                                   "Content-Type": f"multipart/form-data; boundary={boundary}"})
        with urlopen(request, timeout=30) as response:
            identifier = json.load(response)["id"]
        files.append({"type": "image", "content_type": "image/png", "id": identifier, "name": name,
                      "url": f"/api/v1/files/{identifier}/content"})
    run = product.start(f"BACKGROUND_SELECTED_IMAGE {files[0]['id']} own answer", files=files)
    wait_for_parent_text(run, token, "Router used the full results.")
    child_id, = gate.children(run["chat_id"])
    child = gate.api(f"/api/v1/chats/{child_id}", token=token)
    received = [file["id"] for message in child["chat"]["history"]["messages"].values()
                if message["role"] == "user" for file in message.get("files") or []]
    assert received == [files[0]["id"]], received
    print("Only the selected message image reached the child as an OWUI image")


def verify_delivery_recovery(token):
    run = product.start("BACKGROUND_TWO BACKGROUND_RECOVERY")
    path = f"/api/v1/chats/{run['chat_id']}"

    def saved():
        return gate.api(path, token=token)

    for _ in range(160):
        parent = saved()
        history = parent["chat"]["history"]["messages"]
        failed = next((message for message in history.values()
                       if "Injected failure before handoff acceptance" in str(message.get("error"))), None)
        if failed and not gate.api(f"/api/tasks/chat/{run['chat_id']}", token=token)["task_ids"]:
            break
        time.sleep(0.25)
    assert failed, [(m.get("id"), m.get("error")) for m in history.values()]
    record = parent["meta"]["lite_background_ready"][run["message_id"]]["value"]
    report = history[failed["parentId"]]
    assert report["id"] in record["reports"] and not record.get("accepted"), record

    def replay():
        reply_id = str(uuid4())
        gate.api("/api/chat/completions", {
            "model": "lhr-parallel", "chat_id": run["chat_id"], "parent_id": report["parentId"], "id": reply_id,
            "session_id": "replay-" + reply_id, "stream": True, "params": {"tool_approval_mode": "full"},
            "messages": [{"role": "user", "content": report["content"]}], "user_message": report,
            "regeneration_message_id": failed["id"],
        }, token=token)
        return reply_id

    Path("background-retry-enabled").touch()
    with ThreadPoolExecutor(2) as executor:
        replies = [future.result() for future in (executor.submit(replay), executor.submit(replay))]
    wait_for_parent_text(run, token, "Presentation ready from both complete forecasts.")
    accepted = saved()["meta"]["lite_background_ready"][run["message_id"]]["value"]["accepted"]
    assert accepted["message_id"] in replies, accepted
    repeated = replay()
    for _ in range(120):
        parent = saved()
        history = parent["chat"]["history"]["messages"]
        if history.get(repeated, {}).get("done"):
            break
        time.sleep(0.25)
    assert history[repeated]["content"] == "Background handoff already completed.", history[repeated]
    assert parent["meta"]["lite_background_ready"][run["message_id"]]["value"]["accepted"] == accepted
    assert sum("Presentation ready from both complete forecasts." in (message.get("content") or "")
               for message in history.values() if message.get("role") == "assistant") == 1
    assert presentation_counts("BACKGROUND_RECOVERY") == (2, 1), presentation_counts("BACKGROUND_RECOVERY")
    print("The saved report recovered an interrupted handoff; concurrent replays and a later replay ran C once")


def verify_accepted_delivery_recovery(token):
    c = next(model for model in gate.api("/api/v1/models/all") if model["id"] == "agent-c-pgate")
    inlet = "background_c_prep_probe"
    code = """from pathlib import Path

class Filter:
    async def inlet(self, body):
        if "BACKGROUND_C_PREP_RETRY" in str(body["messages"]) and not Path(
                "/tmp/lhr-parallel-gate/background-c-prep-ready").exists():
            raise ValueError("Injected C preparation failure")
        return body
"""
    row = product.upsert("functions", inlet, {"id": inlet, "name": "C preparation failure fixture",
                                             "content": code, "meta": {}})
    if not row["is_active"]:
        gate.api(f"/api/v1/functions/id/{inlet}/toggle", {})
    gate.api("/api/v1/models/model/update", {**c, "meta": {**c["meta"], "filterIds": [inlet]}})
    try:
        verify_accepted_delivery_case(token, "BACKGROUND_C_PREP_RETRY", "Injected C preparation failure",
                                      lambda: Path("background-c-prep-ready").touch())
    finally:
        gate.api("/api/v1/models/model/update", c)
    verify_accepted_delivery_case(token, "BACKGROUND_C_PROVIDER_RETRY", "Injected first C request failure",
                                  lambda: Path("background-c-provider-ready").touch())

    config = gate.api("/api/v1/configs/export")
    def truncate():
        for _ in range(160):
            if Path("background-truncation-paused").exists():
                break
            time.sleep(0.25)
        assert Path("background-truncation-paused").exists()
        gate.api("/api/v1/configs/import", {"config": {"tools.output_max_chars": 80}})
        Path("background-truncation-released").touch()

    try:
        verify_accepted_delivery_case(token, "BACKGROUND_C_TRUNCATED", "OWUI truncated a routing Tool result",
                                      lambda: gate.api("/api/v1/configs/import", {"config": config}), before=truncate)
    finally:
        Path("background-truncation-released").touch()
        gate.api("/api/v1/configs/import", {"config": config})


def verify_accepted_delivery_case(token, scenario, error, release, *, before=None):
    run = product.start("BACKGROUND_TWO " + scenario)
    path = f"/api/v1/chats/{run['chat_id']}"
    if before:
        before()
    failed = None
    for _ in range(160):
        parent = gate.api(path, token=token)
        history = parent["chat"]["history"]["messages"]
        failed = next((message for message in history.values() if error in str(message.get("error"))), None)
        if failed and not gate.api(f"/api/tasks/chat/{run['chat_id']}", token=token)["task_ids"]:
            break
        time.sleep(0.25)
    assert failed, [(m["id"], m.get("error")) for m in history.values()]
    record = parent["meta"]["lite_background_ready"][run["message_id"]]["value"]
    handoff = record["accepted"]
    assert handoff["message_id"] == failed["id"] and not record.get("delivered"), record
    assert not any(item.get("name") == "make_presentation" for item in failed.get("output") or [])
    report = history[failed["parentId"]]
    reply_id = str(uuid4())
    release()
    gate.api("/api/chat/completions", {
        "model": "lhr-parallel", "chat_id": run["chat_id"], "parent_id": report["parentId"], "id": reply_id,
        "session_id": "accepted-replay-" + reply_id, "stream": True, "params": {"tool_approval_mode": "full"},
        "messages": [{"role": "user", "content": report["content"]}], "user_message": report,
        "regeneration_message_id": failed["id"],
    }, token=token)
    replayed = product.finish({**run, "message_id": reply_id})
    assert len(replayed["children"]) == 2, replayed["children"]
    assert replayed["message"]["content"] == "Presentation ready from both complete forecasts.", replayed["message"]
    for _ in range(120):
        record = gate.api(path, token=token)["meta"]["lite_background_ready"][run["message_id"]]["value"]
        if record.get("delivered") == reply_id:
            break
        time.sleep(0.25)
    assert record["accepted"] == handoff and record.get("delivered") == reply_id, record
    print(scenario + " recovered the original accepted C delivery")


def presentation_counts(scenario):
    return tuple(sum(scenario in line for line in Path(name).read_text().splitlines())
                 for name in ("presentation-requests.log", "presentation-actions.log"))


def verify_c_attempt_guards(token):
    c = next(model for model in gate.api("/api/v1/models/all") if model["id"] == "agent-c-pgate")
    for action in ("stop", "branch", "revoke"):
        scenario = "BACKGROUND_C_GUARD_" + action.upper()
        run = product.start("BACKGROUND_TWO " + scenario)
        chat_id = run["chat_id"]
        path = f"/api/v1/chats/{chat_id}"
        marker = Path("background-c-" + action + "-paused")
        release = Path("background-c-" + action + "-released")
        for _ in range(160):
            if marker.exists():
                break
            time.sleep(0.25)
        assert marker.exists(), scenario
        parent = gate.api(path, token=token)
        record = parent["meta"]["lite_background_ready"][run["message_id"]]["value"]
        assert record["attempts"][record["attempt_id"]]["status"] == "running", record
        try:
            if action == "stop":
                gate.api(f"/api/tasks/chat/{chat_id}/stop", {}, token=token)
            elif action == "branch":
                root = parent["chat"]["history"]["messages"][run["message_id"]]["parentId"]
                alternative = product.start("general question", chat_id=chat_id, parent_id=root)
                product.finish(alternative)
            else:
                gate.api("/api/v1/models/model/access/update", {"id": c["id"], "access_grants": []})
            release.touch()
            for _ in range(160):
                tasks = gate.api(f"/api/tasks/chat/{chat_id}", token=token)["task_ids"]
                if not tasks:
                    break
                time.sleep(0.25)
            assert not tasks, tasks
            parent = gate.api(path, token=token)
            record = parent["meta"]["lite_background_ready"][run["message_id"]]["value"]
            assert not record.get("delivered"), record
            assert presentation_counts(scenario) == (1, 0), (scenario, presentation_counts(scenario))
        finally:
            release.touch()
            if action == "revoke":
                gate.api("/api/v1/models/model/access/update", {"id": c["id"], "access_grants": c["access_grants"]})
    print("C reserved one provider request and performed zero Tools after Stop, a branch switch, or revoked access")


def verify_c_action_recovery(token):
    for case in ("CONFIRMED", "UNKNOWN"):
        scenario = "BACKGROUND_C_ACTION_" + case
        run = product.start("BACKGROUND_TWO " + scenario)
        chat_id = run["chat_id"]
        path = f"/api/v1/chats/{chat_id}"
        task_path = f"/api/tasks/chat/{chat_id}"

        def group():
            return gate.api(path, token=token)["meta"]["lite_background_ready"][run["message_id"]]["value"]

        for _ in range(160):
            requests, actions = presentation_counts(scenario)
            if actions and (case == "UNKNOWN" or not gate.api(task_path, token=token)["task_ids"]):
                break
            time.sleep(0.25)
        assert actions == 1, (case, requests, actions)
        if case == "UNKNOWN":
            gate.api(task_path + "/stop", {}, token=token)
            for _ in range(160):
                if not gate.api(task_path, token=token)["task_ids"]:
                    break
                time.sleep(0.25)
        saved = group()
        handoff = saved["accepted"]
        action, = saved["actions"]
        assert bool(action.get("result")) == (case == "CONFIRMED"), action
        if case == "CONFIRMED":
            wire = json.loads(Path("background-c-action-confirmed.json").read_text())
            assert action["call"]["id"] == wire["call_id"] and action["result"]["content"] == wire["content"], action

        def replay():
            reply_id = str(uuid4())
            history = gate.api(path, token=token)["chat"]["history"]["messages"]
            report = history[handoff["report_id"]]
            gate.api("/api/chat/completions", {
                "model": "lhr-parallel", "chat_id": chat_id, "parent_id": report["parentId"], "id": reply_id,
                "session_id": "action-replay-" + reply_id, "stream": True, "params": {"tool_approval_mode": "full"},
                "messages": [{"role": "user", "content": report["content"]}], "user_message": report,
                "regeneration_message_id": handoff["message_id"],
            }, token=token)
            return product.finish({**run, "message_id": reply_id})

        result = replay()
        assert len(result["children"]) == 2, result["children"]
        if case == "UNKNOWN":
            assert "outcome of background Tool make_presentation is unknown" in str(result["message"]["error"])
            assert presentation_counts(scenario) == (1, 1)
        else:
            assert result["message"]["content"] == "Presentation ready from both complete forecasts.", result["message"]
            for _ in range(120):
                if group().get("delivered") == result["message_id"]:
                    break
                time.sleep(0.25)
            assert group().get("delivered") == result["message_id"], group()
            assert replay()["message"]["content"] == "Background handoff already completed."
            assert presentation_counts(scenario) == (3, 1), presentation_counts(scenario)
    print("C reused the confirmed Tool pair and left the stopped action at one execution with an unknown outcome")


def verify_switched_branch(token):
    run = product.start("BACKGROUND_TWO BACKGROUND_BRANCH_SWITCH")
    path = f"/api/v1/chats/{run['chat_id']}"
    try:
        for _ in range(160):
            if Path("background-branch-paused").exists():
                break
            time.sleep(0.25)
        assert Path("background-branch-paused").exists(), "Native continuation did not reach the provider"
        root = gate.api(path, token=token)["chat"]["history"]["messages"][run["message_id"]]["parentId"]
        alternative = str(uuid4())
        gate.api("/api/chat/completions", {
            "model": "lhr-parallel", "chat_id": run["chat_id"], "id": alternative,
            "session_id": "branch-" + alternative, "stream": True, "params": {"tool_approval_mode": "full"},
            "messages": [{"role": "user", "content": "general question"}],
            "user_message": {"id": root, "parentId": None, "childrenIds": [alternative], "role": "user",
                             "content": "general question", "models": ["lhr-parallel"], "timestamp": int(time.time())},
        }, token=token)
        for _ in range(120):
            history = gate.api(path, token=token)["chat"]["history"]
            if history["currentId"] == alternative:
                break
            time.sleep(0.25)
        assert history["currentId"] == alternative, history["currentId"]
    finally:
        Path("background-branch-released").touch()
    for _ in range(120):
        parent = gate.api(path, token=token)
        messages = parent["chat"]["history"]["messages"].values()
        if any("outside the active branch" in str(message.get("output")) for message in messages):
            break
        time.sleep(0.25)
    else:
        raise AssertionError("The stale continuation did not reject its handoff")
    assert not parent["meta"]["lite_background_ready"][run["message_id"]]["value"].get("accepted")
    print("A branch switch during delivery rejected the stale handoff")


def verify_stopped_group(token):
    run = product.start("BACKGROUND_STOP_PROBE")
    path = "/api/v1/chats/" + run["chat_id"]
    ready = Path("background-stop-ready.log")
    release = Path("background-stop-released")
    try:
        for _ in range(120):
            children = gate.api(path + "/children", token=token)
            if (len(children) == 4 and all(child["status"] == "running" for child in children)
                    and ready.exists() and len(ready.read_text().splitlines()) == 4):
                break
            time.sleep(0.1)
        assert len(children) == 4 and all(child["status"] == "running" for child in children), children
        stopped = children[0]
        gate.api("/api/tasks/chat/" + stopped["id"] + "/stop", {}, token=token)
        for _ in range(120):
            active = gate.api("/api/tasks/chat/" + stopped["id"], token=token)["task_ids"]
            if not active:
                break
            time.sleep(0.1)
        assert not active, active
    finally:
        release.touch()
    for _ in range(120):
        children = gate.api(path + "/children", token=token)
        if all(child["status"] == "done" for child in children):
            break
        time.sleep(0.25)
    parent = gate.api(path, token=token)
    assert len(children) == 4 and all(child["status"] == "done" for child in children), children
    record = parent["meta"].get("lite_background_ready", {}).get(run["message_id"], {}).get("value", {})
    assert not record.get("accepted"), record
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
    record = parent["meta"].get("lite_background_ready", {}).get(run["message_id"], {}).get("value", {})
    assert not record.get("accepted"), record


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
        return reply

    invalid = run("BACKGROUND_TWO BACKGROUND_BAD_TARGET")
    calls = [item for item in invalid["output"] if item.get("type") == "function_call"
             and item.get("name") == "delegate_task"]
    assert not any(item.get("name") == "lite_delegate" for item in invalid["output"]), invalid["output"]
    assert [json.loads(item["arguments"])["agent_id"] for item in calls] == ["agent-a-pgate", "denied-model"]
    for call in calls:
        receipt = next(item for item in invalid["output"] if item.get("type") == "function_call_output"
                       and item.get("call_id") == call["call_id"])
        assert "Invalid parallel assignment 2" in str(receipt["output"]), receipt
    run("BACKGROUND_MIXED")
    previous = gate.api(filter_url)
    gate.api(filter_url + "/update", {**previous, "max_parallel_tasks": 0})
    try:
        run("BACKGROUND_DISABLED")
        assert not product.finish(product.start("handoff a"))["message"].get("error")
    finally:
        gate.api(filter_url + "/update", previous)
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
    gate.api("/api/v1/configs/import", {"config": {"subagents.max_async": 1}})
    try:
        run("BACKGROUND_CAPACITY", count=1)
    finally:
        gate.api("/api/v1/configs/import", {"config": {"subagents.max_async": -1}})


def legacy_chat(token):
    directory = Path("/legacy-dist")
    product.install(agent_test_filters=False, exports_dir=directory)
    if "background_model_id" in (directory / "router_preparation.py").read_text():
        service = "lhr-legacy-background"
        product.install_background_model(service)
        gate.api("/api/models")
        run = product.start("BACKGROUND_PARENT_APPROVAL legacy")
        report = product.finish(run)
        assert len(report["children"]) == 1, report["message"].get("output")
        child_id, = report["children"]
        path = f"/api/v1/chats/{child_id}"
        for _ in range(120):
            child = gate.api(path, token=token)
            if (child["meta"].get("lite_background") or {}).get("outcome"):
                break
            time.sleep(0.25)
        binding = child["meta"]["lite_background"]
        assert binding.get("outcome"), binding
        return {"native": True, "child_id": child_id, "binding": binding,
                "reply_id": binding["reply_id"], "parent": run["chat_id"]}
    run = product.start("parallel product own answer")
    report = product.finish(run)
    assert not report["message"].get("error") and len(report["children"]) == 4, report
    sources = report["message"]["sources"]
    assert len(sources) == 4 and len({source["source"]["url"] for source in sources}) == 4, sources
    return {"run": run, "sources": sources}


def verify_legacy_chat(token, legacy):
    if legacy.get("native"):
        child_id, reply_id = legacy["child_id"], legacy["reply_id"]
        children = gate.api(f"/api/v1/chats/{legacy['parent']}/children", token=token)
        assert [child["id"] for child in children] == [child_id], children
        child = gate.api(f"/api/v1/chats/{child_id}", token=token)
        assert child["meta"]["lite_background"] == legacy["binding"]
        reply = child["chat"]["history"]["messages"][reply_id]
        assert reply["done"] and reply["content"], reply
        print("The original native child link reopened after replacing both exports")
        return
    run, sources = legacy["run"], legacy["sources"]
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
    service = "lhr-parallel"
    filter_url = "/api/v1/functions/id/lhr_parallel_preparation/valves"
    valves = gate.api(filter_url) or {}
    gate.api(filter_url + "/update", {**valves, "tool_result_history_limit": 1})
    gate.api("/api/v1/configs/import", {"config": {"subagents.max_output": 200}})
    gate.api("/api/chat/completions", direct, token=token)
    before, after = Path("/tmp/lhr-parallel-gate/background-direct.jsonl").read_text().splitlines()
    assert before == after, (before, after)
    if os.environ.get("LHR_APPROVAL_COMPAT"):
        gate.api("/api/v1/configs/import", {"config": {"chat.tool_permissions.enable": True}})
        for decision in ("approve", "reject", "revoke"):
            verify_sequential_approval(token, service, user["id"], decision)
        gate.api("/api/v1/configs/import", {"config": {"chat.tool_permissions.enable": False}})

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
    inlet = "background_inlet_probe"
    row = product.upsert("functions", inlet, {"id": inlet, "name": "Background inlet probe",
                                             "content": INLET_FILTER, "meta": {}})
    if not row["is_active"]:
        gate.api(f"/api/v1/functions/id/{inlet}/toggle", {})
    for model in models:
        if model["id"] in {"agent-a-pgate", "agent-b-pgate"}:
            builtins = model["meta"].get("builtinTools") or {}
            model["meta"]["builtinTools"] = {**builtins, "visualizations": model["id"] == agent["id"]}
            if model["id"] == agent["id"]:
                model["meta"]["toolIds"].append("server:openapi:background_probe|background_probe")
                model["meta"]["machineId"] = "background-machine"
                model["meta"]["filterIds"] = [inlet]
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
            if (saved["meta"].get("lite_background", {}).get("value") or {}).get("outcome"):
                break
            time.sleep(0.25)
        assert saved["chat"]["models"] == [service], saved["chat"]["models"]
        binding = saved["meta"]["lite_background"]["value"]
        if binding["agent_id"] == "agent-a-pgate":
            child_a = child["id"]
        assert child["title"].startswith(next(model["name"] for model in models if model["id"] == binding["agent_id"]))
        assert binding["agent_id"] in {"agent-a-pgate", "agent-b-pgate"}
        reply = saved["chat"]["history"]["messages"][binding["reply_id"]]
        assert "FORECAST_" in (reply.get("content") or ""), reply.get("error") or reply.get("output")
        assert binding["outcome"]["status"] == "completed", binding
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
    inlets = sorted(Path("background-inlets.log").read_text().splitlines())
    attempts = sorted(Path("background-attempts.log").read_text().splitlines())
    assert inlets and inlets == attempts, (inlets, attempts)
    print(f"Agent inlet ran once for each of {len(attempts)} provider attempts")
    if os.environ.get("LHR_BACKGROUND_GATE_CONTAINER"):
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
    verify_result_packets(token)
    verify_selected_image(token)
    verify_tool_artifact(token)
    verify_full_tool_search(token, filter_url)
    verify_provider_reasoning(token)
    verify_delivery_recovery(token)
    verify_accepted_delivery_recovery(token)
    verify_c_attempt_guards(token)
    verify_c_action_recovery(token)
    verify_switched_branch(token)
    verify_late_reports(token)
    print("Late, out-of-order reports did not hand off a later user request")
    verify_stopped_group(token)
    print("A stopped child prevented a final handoff")
    verify_repeated_group(token)
    print("A second rejected generation prevented a final handoff")
    verify_dispatch_controls(service, token, filter_url)
    print("Invalid mixed batches, the configured limit, missing Filter, and native capacity were enforced")
    if os.environ.get("LHR_APPROVAL_COMPAT"):
        verify_approval(child_a, service, token, user["id"])
        verify_parent_approval(token)
    if os.environ.get("LHR_MCP_TRACE"):
        verify_mcp_cleanup(token)


if __name__ == "__main__":
    main()
