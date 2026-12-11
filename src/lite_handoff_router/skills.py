"""A model receives a small manifest; instruction text is read lazily."""

import json
import xml.etree.ElementTree as ET
from uuid import uuid4

from .binding import bind_tool_context
from .routing_profiles import routing_file_map
from .routing_trace import record_routing_event
from .resources import routing_owner
from .runtime import require

READERS = frozenset({"view_skill", "read_skill_file", "grep_skill_files"})
SKILL_CATALOG = "list_available_skills"
ROUTING_PROFILE_READER = "read_routing_profile"


def routing_profile_tool(adapter, request, user, metadata, state):
    async def read_profile(agent_id, offset):
        actor = await adapter.user(user.id)
        if require(request, metadata, actor.id) is not state or state["active_agent"]:
            raise ValueError("Routing profile reader belongs to the current Router request")
        route = state["registry"].get(agent_id) if isinstance(agent_id, str) else None
        if route is None:
            raise ValueError("Use an agent_id from the current routing catalog")
        if type(offset) is not int or offset < 0:
            raise ValueError("Use a nonnegative integer offset from next_offset")

        try:
            await adapter.model(request, agent_id, actor)
            owner = await routing_owner(adapter, request, actor, state["router_id"])
            skill_id = route["skill_id"]
            if "path" in route:
                snapshot = await adapter.routing_skill_snapshot(skill_id, owner, route["skill_version_id"])
                content = routing_file_map(snapshot)[route["path"]]["content"]
            else:
                await adapter.skill(skill_id, owner)
                snapshots = state.setdefault("separate_routing_profiles", {})
                if skill_id not in snapshots:
                    snapshot = await adapter.routing_skill_snapshot(skill_id, owner, require_version=False)
                    snapshots.setdefault(skill_id, snapshot["content"])
                content = snapshots[skill_id]
        except Exception as error:
            raise ValueError("Routing profile is unavailable for this agent") from error
        if not content.strip() or offset >= len(content):
            raise ValueError("Routing profile is empty or offset is outside the profile")
        return await adapter.routing_profile_page(content, offset)

    async def read_routing_profile(agent_id: str, offset: int = 0) -> str:
        known_id = agent_id if isinstance(agent_id, str) and agent_id in state["registry"] else None
        try:
            page = await read_profile(agent_id, offset)
        except Exception:
            if known_id is not None:
                await record_routing_event(adapter, state, user, "profile_read", "failed", known_id)
            raise
        status = "page" if page["next_offset"] is not None else "completed"
        await record_routing_event(adapter, state, user, "profile_read", status, agent_id)
        return json.dumps({"agent_id": agent_id, **page}, ensure_ascii=False)

    return {
        "spec": {
            "name": ROUTING_PROFILE_READER,
            "description": "Read the routing profile for an agent in the catalog before delegating.",
            "parameters": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "agent_id": {"type": "string", "enum": list(state["registry"])},
                    "offset": {"type": "integer", "minimum": 0, "default": 0,
                               "description": "Use the previous next_offset to continue the same profile."},
                },
                "required": ["agent_id"],
            },
        },
        "callable": read_routing_profile,
    }


async def scoped_reader(adapter, tool, allowed_ids, user, messages, check_scope=None):
    allowed = frozenset(allowed_ids)

    async def resolve(arguments):
        skill_id = arguments.get("id")
        if not isinstance(skill_id, str) or skill_id not in allowed:
            raise ValueError("Skill is outside the current model scope")
        if check_scope is not None:
            principal = await check_scope(skill_id)
        else:
            await adapter.skill(skill_id, user)
            principal = user
        return {"__user__": (principal or user).model_dump()}

    return await bind_tool_context(adapter, tool, messages, resolve=resolve)


def prepare_skill_scope(metadata, state, model_id, skill_ids):
    # Only preserve versions read by this request's own current executor.
    previous = state.get("skill_scope") or {}
    context = dict(metadata.get("chat_context") or {})
    context.pop("messages", None)
    context.pop("params", None)
    versions = context.get("skill_versions") or {}
    versions = {key: value for key, value in versions.items() if key in skill_ids} \
        if previous.get("model_id") == model_id else {}
    context.pop("mentioned_skill_ids", None)
    context["skill_versions"] = versions
    metadata["chat_context"] = context
    for key in ("skill_ids", "mentioned_skill_ids", "available_skills", "activated_skill_ids", "terminal_skills"):
        metadata.pop(key, None)
    metadata["lite_skill_scope"] = {"model_id": model_id, "skill_ids": list(skill_ids), "request_id": state["request_id"]}


async def manifest(adapter, skill_ids, user, registry=None, *, chat_user=None, chat_skill_ids=()):
    routes, available = ET.Element("routing_skills"), ET.Element("available_skills")
    for route in (registry or {}).values():
        item = ET.SubElement(routes, "agent")
        ET.SubElement(item, "agent_id").text = route["agent_id"]
        ET.SubElement(item, "agent_name").text = route.get("agent_name") or route["agent_id"]
        ET.SubElement(item, "description").text = route.get("description") or ""
    routing_ids = {route["skill_id"] for route in (registry or {}).values()}
    for skill_id in skill_ids:
        if skill_id in routing_ids:
            continue
        skill = await adapter.skill(skill_id, chat_user if skill_id in chat_skill_ids else user)
        item = ET.SubElement(available, "skill")
        ET.SubElement(item, "id").text = skill_id
        ET.SubElement(item, "name").text = skill["name"]
        ET.SubElement(item, "description").text = skill.get("description") or ""
    catalogs = [routes, available] if registry is not None else [available]
    for catalog in catalogs:
        ET.indent(catalog, space="  ")
    return "\n".join(ET.tostring(catalog, encoding="unicode") for catalog in catalogs)


def routing_guidance():
    return (
        "The server-provided list_available_skills result contains the current routing catalog. "
        "It is preloaded context; do not call list_available_skills. "
        "Use the available checklist for multi-stage planning; otherwise plan privately. In a routing-tool response, emit only the tool call, with no preamble. "
        "Work back from the requested deliverable to any missing inputs. Reuse ready material. "
        "Choose the first feasible assignment by its output. Match data sources to the subject and metric. "
        "Assign one specialist per response, even for independent sources. Wait for its published result. "
        "Catalog metadata does not establish that you read a routing Skill.\n"
        'When asked about your capabilities (for example, "что ты можешь", "что ты умеешь", '
        'or "which agents are available"), answer directly in the user\'s language and list '
        'all available agents by agent_name from the current manifest. Use descriptions to '
        'briefly explain their capabilities. '
        'Do not delegate merely to describe capabilities. Only list agents from this manifest; '
        'if none have agent_id, explicitly say that no agents are currently available.\n'
        "Before lite_delegate, read that agent's complete routing profile "
        "in the current request with read_routing_profile(agent_id=...). Follow next_offset with "
        "the same agent_id until it is null. Reuse a profile already read in this request. "
        "If reading fails, report the limitation and do not delegate to that agent. "
        "Use the exact agent_id from the same entry in lite_delegate. The objective is a direct "
        "assignment for that specialist alone. Include only the action, input and result for its stage."
    )


def skill_catalog_messages(state, model_id, content):
    identifiers = state.setdefault("skill_catalog_ids", {})
    if model_id not in identifiers:
        identifiers[model_id] = "lhr_skills_" + uuid4().hex
    call_id = identifiers[model_id]
    return [
        {"role": "assistant", "content": "", "tool_calls": [{"id": call_id, "type": "function",
            "function": {"name": SKILL_CATALOG, "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": call_id, "content": content},
    ]


def validate_skill_catalog(messages, expected):
    call_id = expected[1]["tool_call_id"] if expected else None
    found = []
    for index, message in enumerate(messages):
        calls = message.get("tool_calls") or []
        if (any((c.get("function") or {}).get("name") == SKILL_CATALOG
                or call_id is not None and c.get("id") == call_id for c in calls)
                or call_id is not None and message.get("role") == "tool" and message.get("tool_call_id") == call_id):
            found.append((index, message))
    if not expected and not found:
        return
    if (len(found) != 2 or found[1][0] != found[0][0] + 1
            or [message for _, message in found] != expected):
        raise ValueError("Destination inlet changed protected Skill catalog")
    return found[0][0]
