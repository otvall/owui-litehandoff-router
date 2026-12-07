"""Install two product exports and isolated tool-label test fixtures."""
import json
import os

import parallel_acceptance as product
import parallel_gate as gate


def tool(title):
    return '''"""
display_name: <b>Fixture tool</b>
display_running: Checking fixture
display_completed: ''' + title + '''
"""
class Tools:
    async def label_probe(self, query: str) -> dict:
        if query == "error":
            return {"error": "Fixture rejected"}
        return {"query": query}
'''


def put_tool(title):
    product.upsert("tools", "labels_probe", {"id": "labels_probe", "name": "Tool label fixture",
                                            "content": tool(title), "meta": {}, "access_grants": []})


def install():
    product.install()
    gate.api("/api/v1/configs/import", {"config": {"chat.tool_permissions.enable": True}})
    put_tool("Checked fixture")
    model = next(row for row in gate.api("/api/v1/models/all") if row["id"] == "lhr-parallel")
    model["meta"]["toolIds"] = ["labels_probe"]
    model["meta"]["skillIds"] = ["work-a-pgate"]
    gate.api("/api/v1/models/model/update", model)
    agent = next(row for row in gate.api("/api/v1/models/all") if row["id"] == "agent-a-pgate")
    agent["name"] = "Hidden Labels Specialist"
    gate.api("/api/v1/models/model/update", agent)
    product.upsert("models", "native-labels-route", {"id": "native-labels-route", "name": "Native Route Worker",
                   "base_model_id": "pgate-b", "params": {}, "meta": {}, "access_grants": model["access_grants"]})
    gate.api("/api/v1/configs/router_models", {"ROUTER_MODELS": [{
        "id": "native-labels-router", "name": "Native Router Control",
        "meta": {"routes": [{"model_id": "native-labels-route"}], "strategy": "first"},
    }]})
    gate.api("/api/models")
    gate.api("/api/v1/models/model/access/update", {"id": "native-labels-router", "name": "Native Router Control",
                                                   "access_grants": model["access_grants"]})
    account = json.loads(gate.STATE.read_text())["user"]
    gate.private_json(gate.ROOT / "label-account.json", {key: account[key] for key in ("email", "password")})


if __name__ == "__main__":
    import sys

    assert os.environ.get("LHR_LABELS_GATE_CONTAINER"), "Run only in the disposable labels container"
    if sys.argv[1:] == ["rename"]:
        put_tool("Updated fixture label")
    else:
        install()
