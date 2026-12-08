"""HTTP acceptance for a shared Open Terminal in the disposable OWUI 0.13.5 fixture."""

import json
import os
from pathlib import Path
import sys
import time
from uuid import uuid4

import parallel_gate as gate

root = Path(__file__).resolve().parent
assert root == Path("/tmp/lhr-terminal-gate")
assert os.environ["LHR_DISPOSABLE_INSTANCE"] == "lhr-upgrade-0135"
gate.TOKEN = root / "admin-token"
assert gate.api("/api/version")["version"] == "0.13.5"
machine = "fixture-shared-terminal"


def create(kind, data):
    return gate.api(f"/api/v1/{kind}/create", data)


if sys.argv[1] == "setup":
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
                "subagents.enable": True,
                "subagents.max_concurrent": 4,
                "chat.context_compaction.enable": False,
                "openai.enable": True,
            }
        },
    )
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
        row = create(
            "functions", {"id": id_, "name": id_, "content": content, "meta": {}}
        )
        if not row["is_active"]:
            gate.api(f"/api/v1/functions/id/{id_}/toggle", {})
    gate.api(
        "/api/v1/functions/id/shared_pipe/valves/update",
        {"orchestrator_model_id": "shared-router"},
    )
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
    question = sys.argv[1] + " marker_" + uuid4().hex[:8]
    mid, uid = str(uuid4()), str(uuid4())
    user_message = {
        "id": uid,
        "parentId": None,
        "childrenIds": [mid],
        "role": "user",
        "content": question,
        "models": ["shared-fixture-router"],
        "timestamp": int(time.time()),
    }
    result = gate.api(
        "/api/chat/completions",
        {
            "model": "shared-fixture-router",
            "stream": True,
            "session_id": "fixture-" + uuid4().hex,
            "id": mid,
            "parent_id": None,
            "messages": [{"role": "user", "content": question}],
            "user_message": user_message,
            "machine_id": machine,
            "background_tasks": {},
            "params": {"tool_approval_mode": "full"},
        },
    )
    chat_id = result["chat_id"]
    for _ in range(160):
        parent = gate.api("/api/v1/chats/" + chat_id)
        messages = parent["chat"]["history"]["messages"]
        message = messages.get(mid, {})
        if message.get("done") or message.get("error"):
            break
        time.sleep(0.25)
    children = gate.api(f"/api/v1/chats/{chat_id}/children")
    outcomes = []
    for child in children:
        saved = gate.api("/api/v1/chats/" + child["id"])["chat"]["history"]
        outcomes.append(saved["messages"][saved["currentId"]].get("content"))
    print(
        json.dumps(
            {
                "chat_id": chat_id,
                "status": message.get("done"),
                "error": message.get("error"),
                "answer": message.get("content"),
                "worker_answers": outcomes,
            }
        )[:10000]
    )
    output = message.get("output") or []
    display_results = [
        item
        for item in output
        if item["type"] == "function_call_output"
        and any(
            '"machine_id":"' + machine + '"' in part.get("text", "")
            for part in item.get("output", [])
        )
    ]
    assert len(display_results) == 1, output
    assert message.get("done") and not message.get("error"), message
    assert ("PASS C" if sys.argv[1] == "group" else "PASS A") in message[
        "content"
    ], message
    if sys.argv[1] == "group":
        assert len(outcomes) == 2 and any(
            "PASS B NO TERMINAL" in (reply or "") for reply in outcomes
        ), outcomes
