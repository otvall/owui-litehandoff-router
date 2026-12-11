"""HTTP acceptance for a shared Open Terminal in the disposable OWUI 0.14.0 fixture."""

import json
import os
from pathlib import Path
import sys
import time
from uuid import uuid4

import acceptance_http as gate

root = Path(__file__).resolve().parent
assert root == Path("/tmp/lhr-terminal-gate")
assert os.environ["LHR_DISPOSABLE_INSTANCE"] in {
    "lhr-single-route-0140-test", "lhr-single-route-managed-0140", "lhr-single-route-migration-after",
}
gate.TOKEN = root / {"user": "actor-token", "second-user": "second-actor-token", "admin": "admin-token"}[os.environ.get("LHR_ACTOR", "admin")]
assert gate.api("/api/version")["version"] == "0.14.0"
machine = os.environ.get("LHR_MACHINE_ID", "fixture-shared-terminal")
chat_machine = os.environ.get("LHR_CHAT_MACHINE_ID", machine)


def create(kind, data):
    return gate.api(f"/api/v1/{kind}/create", data)


def install_exports(update=False):
    for id_, name in [
        ("shared_prep", "router_preparation"),
        ("shared_pipe", "lite_handoff_router"),
    ]:
        content = (root / "dist" / f"{name}.py").read_text()
        if id_ == "shared_prep":
            content = content.replace(
                "AGENTS: dict[str, str] = {}",
                "AGENTS: dict[str, str] = "
                + repr(
                    {
                        "shared-fixture-" + letter: "shared-route-" + letter
                        for letter in "abc"
                    }
                ),
            )
        row = gate.api(
            f"/api/v1/functions/id/{id_}/update" if update else "/api/v1/functions/create", {"id": id_, "name": id_, "content": content, "meta": {}}
        )
        if not row["is_active"]:
            gate.api(f"/api/v1/functions/id/{id_}/toggle", {})
    if update:
        return
    gate.api("/api/v1/functions/id/shared_prep/valves/update", {"max_handoffs_per_turn": 2})
    gate.api(
        "/api/v1/functions/id/shared_pipe/valves/update",
        {"orchestrator_model_id": "shared-router"},
    )


if sys.argv[1] == "update-exports":
    install_exports(update=True)
elif sys.argv[1] == "setup":
    config = gate.api("/openai/config")
    gate.api(
        "/openai/config/update",
        {
            **config,
            "OPENAI_API_BASE_URLS": ["http://127.0.0.1:8770/v1"],
            "OPENAI_API_KEYS": ["fixture"],
        },
    )
    gate.api(
        "/api/v1/configs/import",
        {
            "config": {
                **gate.api("/api/v1/configs/export"),
                "subagents.enable": True,
                "chat.tool_permissions.enable": True,
                "chat.context_compaction.enable": False,
                "openai.enable": True,
            }
        },
    )
    if "LHR_MACHINE_ID" not in os.environ:
        gate.api(
            "/api/v1/configs/machines",
            {
                "MACHINE_CONNECTIONS": [
                    {
                        "id": machine,
                        "name": "Shared Open Terminal",
                        "url": os.environ["LHR_TERMINAL_URL"],
                        "enabled": True,
                        "auth_type": "bearer",
                        "key": os.environ["LHR_TERMINAL_KEY"],
                        "config": {},
                    }
                ]
            },
        )
    for letter in "abc":
        create(
            "skills",
            {
                "id": "shared-route-" + letter,
                "name": "Select " + letter,
                "description": "Fixture " + letter,
                "files": [{"path": "SKILL.md", "content": "# Fixture " + letter}],
                "meta": {},
                "access_grants": [],
            },
        )
    install_exports()
    for letter in "abc":
        create(
            "models",
            {
                "id": "shared-fixture-" + letter,
                "name": "Gate " + letter,
                "base_model_id": "shared-" + letter,
                "meta": {
                    "machineId": machine,
                    "capabilities": {"terminal": letter != "b"},
                },
                "params": {"function_calling": "native"},
                "access_grants": [],
            },
        )
    create(
        "models",
        {
            "id": "shared-fixture-router",
            "name": "Gate Router",
            "base_model_id": "shared_pipe",
            "meta": {
                "machineId": machine,
                "capabilities": {"terminal": True},
                "filterIds": ["shared_prep"],
            },
            "params": {"function_calling": "native"},
            "access_grants": [],
        },
    )
    print("Configured one machine for Router, A, B and C; B has Terminal disabled")
else:
    gate.api("/api/models")
    prompt = "direct запусти двух агентов" if sys.argv[1] == "direct" else sys.argv[1]
    prior = sys.argv[2] if sys.argv[1] in {"followup", "migrated-handoff"} else None
    parent_id = None
    history = []
    if prior:
        thread = gate.api("/api/v1/chats/" + prior)["chat"]["history"]
        parent_id = thread["currentId"]
        cursor = parent_id
        while cursor:
            item = thread["messages"][cursor]
            history.insert(0, {"role": item["role"], "content": item.get("content", "")})
            cursor = item.get("parentId")
        prompt = "direct followup" if sys.argv[1] == "followup" else "handoff after migration"
    question = prompt + " marker_" + uuid4().hex[:8]
    mid, uid = str(uuid4()), str(uuid4())
    user_message = {
        "id": uid,
        "parentId": parent_id,
        "childrenIds": [mid],
        "role": "user",
        "content": question,
        "models": ["shared-fixture-router"],
        "timestamp": int(time.time()),
    }
    if sys.argv[1] == "cli-files":
        import requests
        filename = "attachment_" + question.split("marker_")[-1] + ".txt"
        upload = requests.post(gate.BASE + "/api/v1/files/", params={"process": "false"},
                               headers={"Authorization": "Bearer " + gate.TOKEN.read_text().strip()},
                               files={"file": (filename, filename.encode(), "text/plain")}, timeout=30)
        upload.raise_for_status()
        user_message["files"] = [{"type": "file", "id": upload.json()["id"], "name": filename}]
    result = gate.api(
        "/api/chat/completions",
        {
            "model": "shared-fixture-router",
            "stream": True,
            "session_id": "fixture-" + uuid4().hex,
            "id": mid,
            "parent_id": parent_id,
            **({"chat_id": prior} if prior else {}),
            "messages": history + [{"role": "user", "content": question}],
            "user_message": user_message,
            **({"machine_id": chat_machine} if chat_machine else {}),
            "background_tasks": {},
            "params": {"tool_approval_mode": "ask" if sys.argv[1] in {"approval", "reject-route", "reject-command", "revoke-agent", "stop-pending", "chain"} else "full"},
        },
    )
    chat_id = result["chat_id"]
    resolved = set()
    revoked = False
    stopped = False
    for _ in range(160):
        parent = gate.api("/api/v1/chats/" + chat_id)
        messages = parent["chat"]["history"]["messages"]
        message = messages.get(mid, {})
        pending = next((item for item in message.get("output") or [] if item.get("type") == "function_call"
                        and item.get("status") == "pending" and item.get("call_id") not in resolved), None)
        if sys.argv[1] in {"approval", "reject-route", "reject-command", "revoke-agent", "stop-pending", "chain"} and pending:
            if pending["name"] == "run_command" and any(
                    item.get("name") == "run_command" and item.get("status") == "completed" for item in message["output"]):
                gate.api(f"/api/v1/chats/{chat_id}/runs/cancel", {})
                raise AssertionError("The provider requested a second command after approval")
            if len(resolved) >= 16:
                raise RuntimeError("Approval sequence did not converge")
            pending_id = pending["call_id"]
            resolved.add(pending_id)
            reject = ((sys.argv[1], pending["name"]) in {("reject-route", "lite_delegate"), ("reject-command", "run_command")})
            action = "reject" if reject else "approve"
            print("stop before" if sys.argv[1] == "stop-pending" and pending["name"] == "run_command" else action,
                  pending["name"], flush=True)
            resolve_path = f"/api/v1/chats/{chat_id}/messages/{mid}/resolve"
            decision = {"call_id": pending_id, "action": action}
            if sys.argv[1] == "stop-pending" and pending["name"] == "run_command":
                assert os.environ["LHR_ACTOR"] == "user"
                for _ in range(40):
                    if not gate.api(f"/api/v1/chats/{chat_id}/runs")["run_ids"]:
                        break
                    time.sleep(.1)
                assert gate.api(f"/api/v1/chats/{chat_id}/runs")["run_ids"] == []
                gate.api(f"/api/v1/chats/{chat_id}/runs/cancel", {})
                try:
                    gate.api(resolve_path, decision)
                except RuntimeError as error:
                    assert ": 409:" in str(error), error
                else:
                    raise AssertionError("Late approval succeeded after Stop")
                stopped = True
                break
            if sys.argv[1] == "revoke-agent" and pending["name"] == "run_command":
                assert os.environ["LHR_ACTOR"] == "user"
                admin = (root / "admin-token").read_text().strip()
                model = next(m for m in gate.api("/api/v1/models/all", token=admin) if m["id"] == "shared-fixture-a")
                grants = model["access_grants"]
                assert grants
                acl = "/api/v1/models/model/access/update"
                try:
                    gate.api(acl, {"id": model["id"], "access_grants": []}, token=admin)
                    try:
                        gate.api(resolve_path, decision)
                    except RuntimeError as error:
                        assert "no longer available" in str(error) or "denied" in str(error).lower(), error
                    for _ in range(20):
                        message = gate.api("/api/v1/chats/" + chat_id)["chat"]["history"]["messages"][mid]
                        if message.get("error") or message.get("done"):
                            break
                        time.sleep(.1)
                    assert not any(i.get("name") == "run_command" and i.get("started_at") for i in message["output"])
                    assert "PASS A" not in message.get("content", "")
                    revoked = True
                finally:
                    gate.api(acl, {"id": model["id"], "access_grants": grants}, token=admin)
                break
            gate.api(resolve_path, decision)
        if sys.argv[1] == "stop" and not stopped and any(
                item.get("type") == "function_call" and item.get("name") == "run_command"
                and item.get("status") == "completed" for item in message.get("output") or []):
            assert gate.api(f"/api/v1/chats/{chat_id}/runs")["run_ids"]
            gate.api(f"/api/v1/chats/{chat_id}/runs/cancel", {})
            stopped = True
        if message.get("done") or message.get("error"):
            break
        time.sleep(0.25)
    if stopped:
        message = gate.api("/api/v1/chats/" + chat_id)["chat"]["history"]["messages"][mid]
    children = gate.api(f"/api/v1/chats/{chat_id}/children")
    assert children == [], children
    calls = [item["name"] for item in message.get("output", []) if item["type"] == "function_call"]
    print(json.dumps({"chat_id": chat_id, "message_id": mid, "command_calls": calls.count("run_command"),
                      "calls": calls, "answer": message.get("content"), "error": message.get("error")}))
    if sys.argv[1] == "revoke-agent":
        assert revoked
        print("Denied after revocation, marker", question.split("marker_")[-1])
        sys.exit(0)
    assert message.get("done") and not message.get("error"), message.get("error")
    if sys.argv[1] in {"direct", "followup"}:
        assert not prior or chat_id == prior
        assert "PASS DIRECT" in message["content"] and set(calls) <= {"list_available_skills"}
    elif sys.argv[1] in {"reject-route", "reject-command"}:
        assert resolved and calls.count("lite_delegate") == 1
        assert ("PASS REJECT ROUTER" if sys.argv[1] == "reject-route" else "PASS REJECT AGENT") in message["content"]
        assert not any(i.get("name") == "run_command" and i.get("started_at") for i in message["output"])
    elif sys.argv[1] == "cli-files":
        assert "PASS CLI " in message["content"] and calls.count("run_command") == 1
        command_id = next(i["call_id"] for i in message["output"] if i.get("name") == "run_command")
        output = next(i["output"][0]["text"] for i in message["output"]
                      if i["type"] == "function_call_output" and i["call_id"] == command_id)
        process = json.loads(output)
        listing = "".join(entry.get("data", "") for entry in process["output"]).splitlines()
        assert process["exit_code"] == 0 and listing == [upload.json()["id"] + "  " + filename]
    elif sys.argv[1] == "chain":
        assert "PASS B NO TERMINAL" in message["content"]
        assert calls.count("lite_delegate") == 2 and calls.count("run_command") == calls.count("display_file") == 1
    elif sys.argv[1] == "stop-pending":
        assert stopped and not any(i.get("name") == "run_command" and i.get("started_at") for i in message["output"])
    elif sys.argv[1] == "stop":
        assert stopped and calls.count("run_command") == 1 and "STOP SHOULD CANCEL" not in message["content"]
    elif sys.argv[1] == "visualizer":
        assert "PASS VISUALIZER" in message["content"] and calls.count("visualize") == 1
        assert message.get("embeds") or any(item.get("embeds") for item in message["output"])
    else:
        if sys.argv[1] == "approval":
            assert resolved, "Native approval was disabled"
            try:
                gate.api(f"/api/v1/chats/{chat_id}/messages/{mid}/resolve",
                         {"call_id": pending_id, "action": "approve"})
            except RuntimeError as error:
                assert ": 409:" in str(error), error
            else:
                raise AssertionError("Native resolver accepted a repeated approval")
        assert "PASS A " + question.split("marker_")[-1] in message["content"]
        assert calls.count("run_command") == calls.count("lite_delegate") == calls.count("display_file") == 1
        assert any('"machine_id":"' + machine + '"' in part.get("text", "")
                   for item in message["output"] if item.get("type") == "function_call_output"
                   for part in item.get("output", []))
