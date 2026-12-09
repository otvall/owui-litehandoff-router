"""Optional server terminal binding; never inherit a client's selection."""

TERMINAL_CONTEXT_FIELDS = ("machine_id", "terminal_id", "machine_skills", "terminal_skills",
                           "machine_skill_fingerprints", "terminal_skill_fingerprints", "instance_user_id")


def is_machine_ref(value):
    return isinstance(value, str) and value.startswith(("machine:", "terminal:"))


def is_terminal_server(server):
    return isinstance(server, dict) and (server.get("is_machine") is True
                                        or server.get("is_terminal") is True)


def terminal_binding(model):
    meta = model.get("info", {}).get("meta") or {}
    disabled = (meta.get("capabilities") or {}).get("terminal") is False
    for field in ("machineId", "terminalId"):
        if field in meta:
            identifier = meta[field]
            if identifier is not None and not isinstance(identifier, str):
                raise ValueError(f"Model {field} must be a string or null")
            return None if disabled else (identifier or "").strip() or None
    settings = meta.get("lite_handoff", {})
    if not isinstance(settings, dict):
        raise ValueError("Model lite_handoff settings must be an object")
    identifier = settings.get("terminal_id")
    if identifier is None:
        return None
    if not isinstance(identifier, str):
        raise ValueError("Model lite_handoff.terminal_id must be a string or null")
    if identifier.strip() and disabled:
        raise ValueError("Model terminal binding conflicts with disabled Terminal capability")
    return identifier.strip() or None


def is_terminal_tool(tool):
    return (tool.get("type") in {"terminal", "machine"} or is_machine_ref(tool.get("tool_id"))
            or is_terminal_server(tool.get("server")))


def prepare_terminal_scope(metadata, identifier):
    for key in TERMINAL_CONTEXT_FIELDS:
        metadata.pop(key, None)
    if isinstance(metadata.get("tool_servers"), list):
        metadata["tool_servers"] = [s for s in metadata["tool_servers"]
                                    if not is_terminal_server(s)]
    context = dict(metadata.get("chat_context") or {})
    for key in TERMINAL_CONTEXT_FIELDS:
        context.pop(key, None)
    if "chat_context" in metadata:
        metadata["chat_context"] = context
    if identifier:
        metadata["machine_id"] = identifier
