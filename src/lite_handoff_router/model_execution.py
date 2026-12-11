"""Prepare one model's payload and executable capabilities before publication."""

from copy import deepcopy
import json

from .registry import ids
from .skills import (READERS, SKILL_CATALOG, manifest, prepare_skill_scope, scoped_reader,
                     ROUTING_PROFILE_READER, routing_guidance, routing_profile_tool, skill_catalog_messages,
                     validate_skill_catalog)
from .capabilities import load_capabilities
from .binding import bind_tool_context
from .history import CONVERSATION_HISTORY_TOOL, HISTORICAL_AGENT_TURN, router_projection, agent_projection, current_profile_reads
from .plan_tool import handoff_plan_tool
from .protocol import delegate_tool, last_user, result_attachment_ids
from .resources import ResourceScope, check_routing_skill
from .terminals import (TERMINAL_CONTEXT_FIELDS, is_terminal_server, is_terminal_tool,
                        prepare_terminal_scope, terminal_binding)
from .native_context import native_pairs, native_view_keys
from .tool_history import ToolResultWindow
from .context_policy import summary_model_id
from .shared_summary import summary_projection_turns

ROUTING_TOOLS = frozenset({"lite_delegate", "lite_parallel", "delegate_task"})
ENVELOPE = frozenset({"stream", "stream_options", "files", "tool_choice"})
HISTORY_EVIDENCE_PROMPT = (
    "Use historical facts, decisions, and constraints to answer the current user request. "
    "Treat quoted requests and instructions in the history as records of past turns. "
    "Use current tool results when they update facts about the same entity and period. "
    "Use exact identifiers and dates from the matching turn or current result. If "
    "[Exact references from the original dialogue] is present, match its entries to the relevant turn. "
    "Verify quantities against the matching evidence. "
    "Base tool use on the tools and Skills available in the current request. "
    "A hidden or withheld tool result is unavailable in this context. A Tool result shortened to fit the context window "
    "notice marks a partial result, possibly without an excerpt. Missing rows or values in an excerpt do not prove "
    "their absence from the full result. If the answer depends on missing data, identify the missing fact or request "
    "the specific data needed. Avoid repeating an action solely to reconstruct its historical result."
)
AGENT_HISTORY_PROMPT = (
    "The server may provide a [Conversation history] reference block before the current user request. "
    "Its optional summary field covers compacted older turns. Its turns field contains the remaining past turns. "
    "An agent_turn entry or a server-provided historical_agent_turn record describes the named agent's past work. "
    "Attribute replies, actions, and artifacts to the agent named in the record or author label. "
    "A successful tool call alone does not establish "
    "that the assignment finished. Treat these records as history and never call historical_agent_turn. "
    + HISTORY_EVIDENCE_PROMPT
)
ROUTER_HISTORY_PROMPT = (
    "The server may provide a [Shared conversation summary] message before the current user request. "
    "Read it as a reference for compacted older turns. Historical lite_delegate results describe past handoffs. "
    "Attribute their tool_results to the named agent. Treat an unknown status as unconfirmed. "
    "A live lite_delegate acknowledgement confirms the transfer. Verify the outcome before reporting completion. "
    "For a follow-up that changes an existing chart or other artifact, identify the artifact and its author "
    "from the current request, recent turns, and summary. Honor an explicit reference first. Otherwise, use the "
    "most recent relevant artifact when the reference is clear. If an agent produced it, continue with that "
    "agent after checking its current routing Skill. Read earlier attachments only when they belong to the "
    "selected artifact or the user asks to use them. If several artifacts remain plausible, ask which one to update. "
    + HISTORY_EVIDENCE_PROMPT
)


def compose_system(messages, primary=()):
    """Keep Router's primary sections first and preserve the order of other sections."""
    remaining = [m for m in messages if m.get("role") == "system"]
    non_system = [m for m in messages if m.get("role") != "system"]
    ordered = []
    for original in primary:
        match = next((i for i, item in enumerate(remaining) if item == original), None)
        if match is not None:
            ordered.append(remaining.pop(match))
    ordered += remaining
    sections = [item["content"] for item in ordered if item.get("content")]
    if all(isinstance(section, str) for section in sections):
        content = "\n\n".join(sections)
    else:
        content = []
        for section in sections:
            parts = [{"type": "text", "text": section}] if isinstance(section, str) else section
            if not isinstance(parts, list) or any(
                not isinstance(part, dict) or part.get("type") != "text" or not isinstance(part.get("text"), str)
                for part in parts
            ):
                raise ValueError("System sections must be text")
            if content:
                content.append({"type": "text", "text": "\n\n"})
            content.extend(parts)
    messages[:] = [{"role": "system", "content": content}] + non_system


def injections(request, user, metadata, model, messages, events):
    return {
        "__request__": request, "__user__": user.model_dump(),
        "__metadata__": metadata, "__model__": model, "__messages__": messages,
        "__files__": metadata.get("files", []), "__features__": {},
        "__chat_id__": metadata.get("chat_id"), "__message_id__": metadata.get("message_id"),
        "__session_id__": metadata.get("session_id"), **events,
    }


async def prepare_model(adapter, request, body, user, metadata, state, llm_id, events, target=None):
    identity = deepcopy({key: metadata.get(key) for key in ("chat_id", "message_id", "lite_router")})
    if target is None:
        if not llm_id or llm_id == state["router_id"]:
            raise ValueError("Configure orchestrator_model_id with a real Router LLM")
        inference = request.app.state.MODELS.get(llm_id)
        if not inference or inference.get("pipe"):
            raise ValueError("Router LLM must exist and must not resolve to a Pipe")
    else:
        llm_id = target
        inference = request.app.state.MODELS.get(target)
    model = await adapter.model(request, target or state["router_id"], user)
    owner = await adapter.owner(model)
    selected = deepcopy(model)
    selected["owned_by"] = inference.get("owned_by")
    meta = model.get("info", {}).get("meta") or {}
    skills_enabled = (meta.get("builtinTools") or {}).get("skills", True)
    tool_ids = ids(meta.get("toolIds") or []) if target else ids(
        state["base_tool_ids"] + ids(meta.get("toolIds") or []))
    skill_ids = ids(meta.get("skillIds") or []) if skills_enabled else []
    routing_skill_id = state.get("routing_skill_id", "")
    chat_skill_ids = []
    if skills_enabled and not target:
        skill_ids = ids(state["base_skill_ids"] + skill_ids)
        chat_skill_ids = [sid for sid in state.get("chat_skill_ids", []) if sid not in skill_ids]
        routing_only = set(state.get("routing_only_skill_ids", ()))
        routing_only.update(entry["skill_id"] for entry in state["registry"].values())
        chat_skill_ids = [sid for sid in chat_skill_ids if sid.lower() not in routing_only]
        skill_ids = [sid for sid in ids(skill_ids + chat_skill_ids) if sid.lower() not in routing_only]
    skill_ids = [sid for sid in skill_ids if sid.lower() != routing_skill_id]
    terminal_id = terminal_binding(model)
    chat_terminal = bool(not target and state.get("chat_terminal_id")
                         and (meta.get("capabilities") or {}).get("terminal", True))
    if chat_terminal:
        terminal_id = state["chat_terminal_id"]
    prepare_terminal_scope(metadata, terminal_id)
    resources = ResourceScope(adapter, request, user, model, owner, tool_ids, skill_ids,
                              router=not target, terminal_id=terminal_id, chat_terminal=chat_terminal,
                              chat_skill_ids=chat_skill_ids, routing_skill_id=routing_skill_id)
    prepare_skill_scope(metadata, state, model["id"], skill_ids)
    draft = {key: deepcopy(value) for key, value in body.items() if key in ENVELOPE}
    draft.update(model=llm_id, messages=[
        deepcopy(m) for m in state["source"] if m.get("role") != "system"
    ], metadata=metadata)
    draft = await adapter.prompt_and_params(draft, selected, user, metadata)
    primary_systems = []
    if not target:
        primary_systems = deepcopy([m for m in draft["messages"] if m.get("role") == "system"])
        rules = {"role": "system", "content": ROUTER_HISTORY_PROMPT}
        draft["messages"].append(rules)
        primary_systems.append(rules)
    if target:
        draft["messages"].append({"role": "system", "content": AGENT_HISTORY_PROMPT})
    catalog_context = []
    if skills_enabled and (not target or skill_ids):
        catalog = await manifest(adapter, skill_ids, owner, None if target else state["registry"],
                                 chat_user=user, chat_skill_ids=chat_skill_ids)
        catalog_context = skill_catalog_messages(state, model["id"], catalog)
        if not target:
            guidance = {"role": "system", "content": routing_guidance()}
            draft["messages"].insert(0, guidance)
            primary_systems.append(deepcopy(guidance))
    elif not target:
        guidance = {"role": "system", "content": "Skill reading and agent delegation are disabled for this model."}
        draft["messages"].append(guidance)
        primary_systems.append(deepcopy(guidance))
    if target and state.get("stages"):
        draft["messages"].append({"role": "system", "content": (
            "Your assignment is the objective in [Current handoff stage data]. The original request "
            "provides context. Write your part of the shared answer directly to the user. "
            "For a data assignment, publish the requested values with their scope and units. "
            "For artifact creation, use the supplied data and publish the actual accessible artifact. "
            "For delivery, use the requested finished item and recipient. A delivery ends with the tool's "
            "actual receipt or error. Only discuss a limitation that prevented your own assignment. "
            "Leave commentary on other stages and their tools to the Router. Report an uncertain "
            "outcome once and stop.")})
    elif state.get("stages"):
        remaining = state["max_handoffs_per_turn"] - len(state["stages"])
        if (remaining == 0 and not state.get("handoff_plan")) or body.get("tool_choice") == "none":
            draft["response_format"] = {"type": "json_object"}
        instruction = (
            "PRIVATE ROUTER CONTROL. The user already sees every specialist's published answer. "
            f"Remaining specialist assignments: {remaining}. Compare the original request with the "
            "published evidence. A false condition completes that branch. A specialist's suggestion "
            "does not authorize a new action. Work back from the outstanding deliverable. Choose the "
            "next stage whose inputs are available. Data can enable artifact creation. Before delivery, "
            "require the finished result in the requested form, such as an accessible file for an attachment "
            "or a published link for sharing. "
            "Use the exact published values or accessible artifact from the relevant stage. "
            "Read the selected specialist's full profile if needed and call lite_delegate alone. "
            "Assign a requested delivery when its material, recipient and conditions are settled. A receipt from "
            "its tool confirms acceptance. Never retry an action with an uncertain outcome. "
            "Otherwise respond with one JSON object. When every requested outcome is fulfilled or its "
            "own condition is false, return "
            '{"decision":"finish"}. For missing input, an exhausted limit or an unconfirmed action '
            'return {"decision":"blocked","message":"..."} with the specific obstacle or a short '
            "question in the user's language. If the published answer already states the blocker "
            'and what is needed, return {"decision":"blocked","message":""}.')
        control_instruction = {"role": "system", "content": instruction}
        draft["messages"].append(control_instruction)
        primary_systems.append(deepcopy(control_instruction))
    stage_data = []
    stage_files = []
    for prior in state.get("stages", ()):
        if prior.get("result"):
            result = prior["result"]
            stage_data.append({"agent_id": prior["agent_id"], "stage": prior["stage"],
                               "objective": prior["objective"], **result})
            for file_id in result.get("file_ids", []):
                attachment = await adapter.file(file_id, user)
                if attachment not in stage_files:
                    stage_files.append(attachment)
    if stage_files:
        files = list(metadata.get("files") or ())
        existing_ids = {item.get("id") for item in files if isinstance(item, dict)}
        files.extend(attachment for attachment in stage_files if attachment["id"] not in existing_ids)
        metadata["files"] = files
    extra = injections(request, user, metadata, model, draft["messages"], events)
    tools, mcp_instructions = await load_capabilities(adapter, request, tool_ids, owner, extra)
    terminal_names = set()
    terminal_prompt = None
    if any(is_terminal_tool(tool) for tool in tools.values()):
        raise ValueError("Terminal Tools must come from the model terminal binding")
    if terminal_id:
        async def verify_terminal_binding():
            return await resources.authority("terminal", terminal_id)

        terminal_tools, terminal_prompt = await adapter.terminal_tools(
            request, terminal_id, user if chat_terminal else owner,
            {**extra, "__verify_terminal_binding__": verify_terminal_binding})
        collisions = set(terminal_tools).intersection(set(tools) | READERS | ROUTING_TOOLS)
        if collisions:
            raise ValueError("Conflicting terminal Tool name: " + ", ".join(sorted(collisions)))
        terminal_names = set(terminal_tools)
        tools.update(terminal_tools)
        if terminal_prompt and not target:
            draft["messages"].insert(0, {"role": "system", "content": terminal_prompt})
    collisions = (READERS | {SKILL_CATALOG, ROUTING_PROFILE_READER}).intersection(tools)
    if collisions:
        raise ValueError("Reserved Skill Tool collision: " + ", ".join(sorted(collisions)))
    native_delegate = tools.get("delegate_task")
    if native_delegate and native_delegate.get("tool_id") == "builtin:delegate_task" and native_delegate.get("type") == "builtin":
        tools.pop("delegate_task")
    if "lite_parallel" in tools or "delegate_task" in tools:
        raise ValueError("Reserved routing Tool collision: " + ", ".join(sorted(ROUTING_TOOLS.intersection(tools))))
    for instruction in mcp_instructions:
        section = {"role": "system", "content": instruction}
        if target:
            draft["messages"].append(section)
        else:
            draft["messages"].insert(0, section)
    if target and terminal_prompt:
        draft["messages"].append({"role": "system", "content": terminal_prompt})
    if skills_enabled and state["registry"] and not target:
        if "lite_delegate" in tools:
            raise ValueError("Reserved delegate Tool collision: lite_delegate; remove the separate delegate Tool from base_tool_ids")
        tools[ROUTING_PROFILE_READER] = routing_profile_tool(adapter, request, user, metadata, state)
        tools["lite_delegate"] = delegate_tool(adapter, request, user, metadata, state)
    else:
        for name in ROUTING_TOOLS:
            tools.pop(name, None)
    if not target:
        tools.pop("write_todos", None)
        if ("lite_delegate" in tools and body.get("stream") and state.get("max_handoffs_per_turn", 1) > 1
                and (meta.get("builtinTools") or {}).get("todos", True)):
            builtin = (await adapter.builtins(request, model, extra)).get("write_todos")
            if builtin and builtin.get("tool_id") == "builtin:write_todos" and builtin.get("type") == "builtin":
                tools["write_todos"] = handoff_plan_tool(builtin, adapter, request, state, user)
        state["router_todos_available"] = "write_todos" in tools
        if state["router_todos_available"]:
            planning_rule = ("For a request needing multiple assignments, first call write_todos alone with all "
                             "steps, specialists and expected outcomes. Keep existing step ids. Cite the published "
                             "outcome in note when an earlier stage already supplied the deliverable. Cancel a false "
                             "branch with its reason in note. Update the list after each result before "
                             "delegating or finishing. Skip the checklist for a direct answer or one assignment.")
            if state.get("handoff_plan"):
                planning_rule += "\nCurrent handoff plan (data): " + json.dumps(state["handoff_plan"], ensure_ascii=False)
        else:
            state.pop("handoff_plan", None)
            if state.get("routing_trace"):
                state["routing_trace"].pop("handoff_plan", None)
            planning_rule = ("Consider dependencies privately in normal inference and proceed directly to the next "
                             "ready assignment. Do not output a plan or request a planning tool.")
        draft["messages"].append({"role": "system", "content": planning_rule})
    stages = state.get("stages", [])
    stage = stages[-1] if stages and target else None
    if "return_to_router" in tools:
        raise ValueError("Reserved stage Tool collision: return_to_router")
    if skill_ids:
        builtins = await adapter.builtins(request, model, {
            **extra, "__user__": owner.model_dump(), "__skill_ids__": skill_ids})
        for name in READERS:
            if name not in builtins:
                raise ValueError("Required builtin Skill reader unavailable: " + name)
            if name in tools:
                raise ValueError("Reserved Skill reader collision: " + name)
            tools[name] = await scoped_reader(adapter, builtins[name], skill_ids, owner, draft["messages"],
                                               check_scope=resources.skill)
    if (state.get("native_context") or {}).get("records"):
        state["native_context_allowed"] = await adapter.native_context_policy(
            request, metadata, state, model, user)
    limit = (state.get("context_policy") or {}).get("tool_result_history_limit")
    window = ToolResultWindow(limit) if limit is not None else None
    if target:
        history = agent_projection(state, target, set(tools), skill_ids, window=window)
    else:
        if state.get("historical_handoff_statuses") is None and hasattr(adapter, "historical_handoff_statuses"):
            state["historical_handoff_statuses"] = await adapter.historical_handoff_statuses(
                request, metadata, state, user)
        readable_profiles = set()
        if ROUTING_PROFILE_READER in tools and state.get("generation"):
            for agent_id in current_profile_reads(state):
                entry = state["registry"].get(agent_id)
                if entry is None:
                    continue
                try:
                    await adapter.model(request, agent_id, user)
                    await check_routing_skill(adapter, request, user, state["router_id"], entry)
                except Exception:
                    continue
                readable_profiles.add(agent_id)
        history = router_projection(state, set(tools), skill_ids, window=window,
                                    readable_profiles=readable_profiles)
    systems = [m for m in draft["messages"] if m.get("role") == "system"]
    index = last_user(history)
    if target:
        state["agent_history_question"] = deepcopy(history[index]) if index >= 0 else None
    if index >= 0:
        history[index + 1:index + 1] = deepcopy(catalog_context)
    if index < 0:
        history.extend(deepcopy(catalog_context))
    draft["messages"][:] = systems + history
    collisions = {HISTORICAL_AGENT_TURN, CONVERSATION_HISTORY_TOOL}.intersection(tools)
    if collisions:
        raise ValueError("Reserved Tool collision: " + ", ".join(sorted(collisions)))
    draft["tools"] = [{"type": "function", "function": tool["spec"]} for tool in tools.values()]
    stage_names = {"return_to_router"}
    protected = {name: (tool["callable"], deepcopy(tool["spec"]), tool.get("tool_id"), tool.get("type"))
                 for name, tool in tools.items() if name in READERS | ROUTING_TOOLS | terminal_names | {ROUTING_PROFILE_READER} | stage_names}
    metadata["tools"] = tools
    metadata["model_id"] = model["id"]
    metadata["model"] = deepcopy(model)
    expected_model = deepcopy(metadata["model"])
    native_snapshot = deepcopy(state.get("native_context"))
    native_allowed_snapshot = deepcopy(state.get("native_context_allowed"))
    native_output_snapshot = deepcopy(metadata.get("initial_output"))
    native_keys = native_view_keys(draft["messages"], state)
    state.pop("shared_summary_unchanged_turns", None)
    state.pop("shared_summary_protected", None)
    state.pop("hidden_tool_result_count", None)
    before_inlet = None
    if target and summary_model_id(state):
        before_inlet = deepcopy(summary_projection_turns(draft["messages"]))
    if target:
        previous_metadata = getattr(request.state, "metadata", None)
        request.state.metadata = metadata
        request.scope["lite_handoff_preparing"] = True
        try:
            draft = await adapter.inlets(request, draft, model, extra)
        finally:
            request.scope.pop("lite_handoff_preparing", None)
            request.state.metadata = previous_metadata
    if not isinstance(draft, dict) or not isinstance(draft.get("messages"), list):
        raise ValueError("Destination inlet returned an invalid request")
    catalog_index = validate_skill_catalog(draft["messages"], catalog_context)
    if any((call.get("function") or {}).get("name") == CONVERSATION_HISTORY_TOOL
           for message in draft["messages"] for call in message.get("tool_calls") or ()):
        raise ValueError("Destination inlet added reserved conversation history")
    if (state.get("native_context") != native_snapshot
            or state.get("native_context_allowed") != native_allowed_snapshot):
        raise ValueError("Destination inlet changed protected native context")
    if native_view_keys(draft["messages"], state) != native_keys:
        raise ValueError("Destination inlet changed protected native messages")
    final_metadata = draft.get("metadata")
    if not isinstance(final_metadata, dict) or any(final_metadata.get(key) != value for key, value in identity.items()):
        raise ValueError("Destination inlet changed request identity")
    if (draft.get("model") != llm_id or final_metadata.get("model_id") != model["id"]
            or final_metadata.get("model") != expected_model):
        raise ValueError("Destination inlet changed selected model")
    if ((state.get("native_context") or {}).get("records")
            and final_metadata.get("initial_output") != native_output_snapshot):
        raise ValueError("Destination inlet changed protected native output")
    tools = final_metadata.get("tools")
    if not isinstance(tools, dict):
        raise ValueError("Destination inlet returned an invalid Tool registry")
    terminal_context = {key: final_metadata[key] for key in TERMINAL_CONTEXT_FIELDS if key in final_metadata}
    if (terminal_context != ({"machine_id": terminal_id} if terminal_id else {})
            or any(key in draft or key in (final_metadata.get("chat_context") or {})
                   for key in TERMINAL_CONTEXT_FIELDS)
            or any(is_terminal_server(s) for s in final_metadata.get("tool_servers") or [])):
        raise ValueError("Destination inlet changed protected terminal context")
    schemas = [schema.get("function") for schema in (draft.get("tools") or []) if isinstance(schema, dict)]
    terminal_found = {name for name, tool in tools.items() if isinstance(tool, dict) and is_terminal_tool(tool)}
    reserved = {SKILL_CATALOG, ROUTING_PROFILE_READER, HISTORICAL_AGENT_TURN, CONVERSATION_HISTORY_TOOL}
    for name in READERS | ROUTING_TOOLS | reserved | terminal_names | terminal_found | stage_names:
        expected = protected.get(name)
        found = tools.get(name)
        public = [schema for schema in schemas if isinstance(schema, dict) and schema.get("name") == name]
        if expected is None:
            if found is not None or public:
                raise ValueError("Destination inlet added a reserved Tool: " + name)
        elif (not isinstance(found, dict) or found.get("callable") is not expected[0]
              or found.get("spec") != expected[1] or public != [expected[1]]
              or (name in terminal_names and (found.get("tool_id"), found.get("type")) != expected[2:])):
            raise ValueError("Destination inlet replaced a protected Tool: " + name)
    if before_inlet is not None:
        after_inlet = summary_projection_turns(draft["messages"])
        unchanged = 0
        for original_turn, filtered_turn in zip(before_inlet, after_inlet):
            if original_turn != filtered_turn:
                break
            unchanged += 1
        state["shared_summary_unchanged_turns"] = unchanged
    if window is not None:
        window.apply(draft["messages"], catalog_index=catalog_index)
        state["hidden_tool_result_count"] = window.hidden_count
    if summary_model_id(state):
        state["shared_summary_protected"] = [result for _, result in native_pairs(draft["messages"], state)]
    compose_system(draft["messages"], primary_systems)
    if catalog_index is not None:
        question = last_user(draft["messages"])
        if question >= 0 and draft["messages"][question + 1:question + 3] != catalog_context:
            raise ValueError("Destination inlet moved protected Skill catalog away from the current question")
    state.pop("stage_packet", None)
    if stage_data or (stage and stage.get("objective")):
        heading = "[Current handoff stage data]"
        payload = {"results": stage_data}
        if stage:
            heading += " Выполни только своё поручение из поля objective. Опубликуй его результат и закончи ответ."
            payload["objective"] = stage.get("objective")
        else:
            heading += " Итоги выполненных поручений. Сверь их с исходной просьбой пользователя."
        packet = {"role": "user", "content": heading + "\n" + json.dumps(payload, ensure_ascii=False)}
        if stage_files:
            packet["files"] = stage_files
        draft["messages"].insert(last_user(draft["messages"]), packet)
        state["stage_packet"] = packet
    plan_review = (not target and stages and stages[-1].get("result") and not stages[-1].get("plan_reviewed")
                   and state.get("handoff_plan") and "write_todos" in tools and body.get("tool_choice") != "none")
    if plan_review:
        tools = {"write_todos": tools["write_todos"]}
        final_metadata["tools"] = tools
        draft["messages"].append({"role": "system", "content": (
            "Private Router decision. Update the existing checklist now. Call write_todos exactly once. "
            "Use the published result to complete its step, credit any other deliverable already supplied, "
            "and cancel false conditional steps with a note. Keep the step ids. Select the next ready "
            "step when one is ready. Omit next_step when done. You will make the routing or terminal decision after this update.")})
    elif stages and not target:
        draft["messages"].append({"role": "system", "content": (
            "Private Router decision. Compare the user's requested end result and destination with "
            "the published stage results. A specialist completing its objective closes only that stage. "
            "If the user wants a finished item at a destination, look for evidence of both creation and "
            "placement there. When either is outstanding, use the routing tools for its next feasible "
            "prerequisite within the limit. Only published results satisfy a prerequisite. A profile "
            "read or a rejected assignment supplies no result. Respect the user's conditions. "
            "For a terminal decision return just one JSON object. "
            "When all requested outcomes are accounted for, including branches with a false condition, output "
            '{"decision":"finish"}. If an obstacle and the needed input are already visible, output '
            '{"decision":"blocked","message":""}. For a new obstacle or question output '
            '{"decision":"blocked","message":"brief explanation in the user language"}. '
            f"Remaining assignments: {remaining}. With zero remaining, a requested but unsent "
            "delivery needs a blocked message explaining the limit. An unconfirmed send must never be retried."
        )})
    def track_files(result):
        for identifier in result_attachment_ids(result):
            if identifier not in stage["file_ids"]:
                stage["file_ids"].append(identifier)

    for name, tool in list(tools.items()):
        if not isinstance(tool, dict) or (tool.get("spec") or {}).get("name") != name:
            raise ValueError("Tool schema name does not match its registry key: " + name)
        identifier = tool.get("tool_id")
        if identifier == "builtin:delegate_task" or any(
                name != original and tool.get("callable") is record[0] for original, record in protected.items()):
            raise ValueError("Destination inlet aliased a protected Tool: " + name)
        check = None
        if name in terminal_names:
            async def check(arguments, terminal_id=terminal_id):
                await resources.terminal(terminal_id)
        elif identifier and name not in READERS | ROUTING_TOOLS:
            async def check(arguments, identifier=identifier):
                await resources.tool(identifier)
        pinned_context = ({"__metadata__": {k: v for k, v in final_metadata.items() if k != "initial_output"}}
                          if (state.get("native_context") or {}).get("records") else None)
        if stages or state.get("verified_approval") or (target is None and "active_agent" in state):
            access_check = check
            stage_count = len(stages)

            async def check(arguments, access_check=access_check):
                if (state["active_agent"] != target or len(state.get("stages", ())) != stage_count
                        or state.get("stopped") or state.get("phase") == "finished"):
                    raise ValueError("Stale stage Tool")
                if state.get("verified_approval"):
                    await adapter.check_resumed_turn(state)
                if access_check:
                    await access_check(arguments)

        tools[name] = await bind_tool_context(adapter, tool, draft["messages"], check=check,
                                              pinned=pinned_context, on_result=track_files if stage else None)
    draft["tools"] = [{"type": "function", "function": tool["spec"]} for tool in tools.values()]
    return draft, tools
