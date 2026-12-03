"""Verify native context over HTTP using the disposable product gate."""

import json
from pathlib import Path

import parallel_acceptance as product
import parallel_gate as gate


PROBE = '''
PreviousPreparation = Filter
class Filter(PreviousPreparation):
    async def inlet(self, body: dict, __request__, __user__: dict, __metadata__: dict = None):
        from open_webui.utils import middleware
        async def recall(request, messages, user, model=None, *, sent=None):
            chat_id = request.state.metadata["chat_id"]
            return f"MIGRATION_MEMORY actor={user.id} chat={chat_id}"
        middleware.recall_memories = recall
        return await super().inlet(body, __request__, __user__, __metadata__)
'''

MEASURE = r'''
previous_complete = OWUIAdapter.complete
async def capture_request(self, request, body, user):
    import json
    from pathlib import Path
    payload = {"chat": body["metadata"]["chat_id"], "model": body["model"],
               "messages": body["messages"], "tools": [t["function"]["name"] for t in body.get("tools", [])]}
    with Path("/tmp/lhr-parallel-gate/native-context.jsonl").open("a") as output:
        output.write(json.dumps(payload) + "\n")
    return await previous_complete(self, request, body, user)
OWUIAdapter.complete = capture_request
'''


def check():
    assert gate.ROOT == Path("/tmp/lhr-parallel-gate")
    assert gate.api("/api/version")["version"] == "0.13.5"
    config = gate.api("/api/v1/configs/export")
    valves_path = "/api/v1/functions/id/lhr_parallel_preparation/valves"
    valves = gate.api(valves_path)
    originals = {}
    try:
        for identifier, fixture in (("lhr_parallel_preparation", PROBE), ("lhr_parallel_pipe", MEASURE)):
            path = f"/api/v1/functions/id/{identifier}"
            originals[path] = gate.api(path)
            gate.api(path + "/update", {**originals[path], "content": originals[path]["content"] + fixture})
        gate.api("/api/v1/configs/import", {"config": {
            "memories.enable": True, "memories.system_context.enable": True,
        }})
        gate.api(valves_path + "/update", {**valves, "tool_result_history_limit": 0})
        state = json.loads(gate.STATE.read_text())
        handoff = product.finish(product.start("handoff a with native memory", features={"memory": True}))
        parallel = product.finish(product.start("parallel product with native memory retry context", user_key="user2",
                                                 features={"memory": True}))
        assert "FORECAST_A" in handoff["message"]["content"] and not handoff["message"].get("error")
        product.verify(parallel)
        payloads = [json.loads(line) for line in (gate.ROOT / "native-context.jsonl").read_text().splitlines()]
        for report, model in ((handoff, "agent-a-pgate"), (parallel, "agent-c-pgate")):
            actor = state[report["user_key"]]["id"]
            marker = f"MIGRATION_MEMORY actor={actor} chat={report['chat_id']}"
            calls = [row for row in payloads if row["chat"] == report["chat_id"] and row["model"] == model]
            assert calls and all(marker in str(row["messages"]) for row in calls), calls
            assert all("recall_memories" not in row["tools"] for row in calls), calls
        children = set(parallel["children"])
        worker_calls = [row for row in payloads if row["chat"] in children]
        assert {row["chat"] for row in worker_calls} == children
        assert all("MIGRATION_MEMORY" not in str(row["messages"]) for row in worker_calls)
        tool_only = [message for row in payloads for message in row["messages"]
                     if message.get("role") == "assistant" and message.get("tool_calls")]
        assert tool_only, "No tool-only assistant messages reached the local provider boundary"
        output = parallel["message"]["output"]
        presentation_id = next(item["call_id"] for item in output
                               if item.get("name") == "make_presentation")
        full_result = next(item["output"] for item in output if item.get("type") == "function_call_output"
                           and item["call_id"] == presentation_id)
        assert sum(len(part.get("text", "")) for part in full_result) > 10000
        assert (gate.ROOT / "context-retry-observed").exists()
        assert (gate.ROOT / "tool-only-null-observed").exists()
        print("HTTP context gate verified actor memory, worker isolation, content:null and large-result retry")
    finally:
        for path, original in originals.items():
            gate.api(path + "/update", original)
        gate.api(valves_path + "/update", valves)
        gate.api("/api/v1/configs/import", {"config": config})


if __name__ == "__main__":
    check()
