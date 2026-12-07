"""Signed execution records stored in the owning Open WebUI chat transaction."""

from copy import deepcopy
import hmac
import re
from uuid import UUID

from .history import audit_fingerprint, fingerprint
from .protocol import completed_pairs
from .tool_history import result_status
from .routing_trace import routing_trace_signature

BINDING = "lite_background"
READY = "lite_background_ready"
CALLS = "lite_background_calls"
CHILDREN = "lite_background_children"
REJECTED = "lite_background_rejected"
BACKGROUND_RECORD_VERSION = 1


def background_artifact_id(file):
    if not isinstance(file, dict):
        return None
    nested = file.get("file")
    identifier = file.get("id") or (nested.get("id") if isinstance(nested, dict) else None)
    if not identifier:
        url = file.get("url") or file.get("image_url")
        match = re.fullmatch(r"/api/v1/files/([0-9a-fA-F-]+)/content(?:/[^?#]*)?(?:\?[^#]*)?",
                             url or "") if isinstance(url, str) else None
        identifier = match[1] if match else None
    try:
        return str(UUID(identifier)) if isinstance(identifier, str) else None
    except ValueError:
        return None


def background_artifacts(reply, audit):
    call_ids = {call["id"] for call in audit if call["executor"]["kind"] == "agent"}
    items = list(reply.get("files") or [])
    for output in reply.get("output") or []:
        if (output.get("type") == "function_call_output" and output.get("status") == "completed"
                and output.get("call_id") in call_ids):
            items.extend(output.get("files") or [])
            items.extend(part for part in output.get("output") or [] if part.get("type") == "input_image")
    return [{"id": identifier} for identifier in dict.fromkeys(map(background_artifact_id, items)) if identifier]


def background_action_candidates(state, name, arguments, properties):
    return [call for call in state["audit"] if (
        call["generation"] == state["generation"] and call["name"] == name
        and call["executor"] == {"kind": "agent", "agent_id": state["background_handoff"]["agent_id"]}
        and isinstance(call.get("arguments"), dict)
        and {key: value for key, value in call["arguments"].items() if key in properties} == arguments
    )]


def recover_background_actions(state):
    actions = state.get("background_recovered_actions") or []
    if not actions:
        return
    messages = []
    batch = None
    for action in actions:
        call = action["call"]
        key = action["attempt_id"], call["generation"]
        if key != batch:
            batch = key
            assistant = {"role": "assistant", "content": action["assistant_content"], "tool_calls": []}
            messages.append(assistant)
        assistant["tool_calls"].append(deepcopy(action["tool_call"]))
        messages.append(deepcopy(action["result"]))
    index = state["user_boundary"] + 1
    state["source"][index:index] = messages


class BackgroundStorage:
    def seal_background(self, kind, user_id, chat_id, message_id, value):
        record = {"version": BACKGROUND_RECORD_VERSION, "message_id": message_id, "value": deepcopy(value)}
        return {**record, "signature": self.background_signature(kind, user_id, chat_id, message_id, record)}

    def background_signature(self, kind, user_id, chat_id, message_id, record):
        return routing_trace_signature(
            ["background", kind, user_id, record], chat_id, message_id, self.background_secret())

    def open_background(self, envelope, kind, user_id, chat_id, message_id):
        if not isinstance(envelope, dict) or not isinstance(message_id, str) or not message_id:
            return None
        record = {key: value for key, value in envelope.items() if key != "signature"}
        signature = envelope.get("signature")
        if (record.get("version") == BACKGROUND_RECORD_VERSION and record.get("message_id") == message_id
                and isinstance(signature, str) and signature.isascii()
                and hmac.compare_digest(signature, self.background_signature(kind, user_id, chat_id, message_id, record))):
            return record.get("value")
        return None

    def background_record(self, meta, kind, user_id, chat_id, message_id):
        records = meta.get(kind)
        envelope = records.get(message_id) if isinstance(records, dict) else None
        return self.open_background(envelope, kind, user_id, chat_id, message_id)

    def background_binding(self, meta, user_id, chat_id):
        envelope = meta.get(BINDING)
        message_id = envelope.get("message_id") if isinstance(envelope, dict) else None
        return self.open_background(envelope, BINDING, user_id, chat_id, message_id)

    def save_background_record(self, row, kind, message_id, value):
        meta = row.meta or {}
        records = meta.get(kind)
        records = records if isinstance(records, dict) else {}
        envelope = self.seal_background(kind, row.user_id, row.id, message_id, value)
        row.meta = {**meta, kind: {**records, message_id: envelope}}

    async def bind_background_child(self, chat_id, user, entry):
        async with self.background_transaction(chat_id) as (_, row):
            meta = (row.meta or {}) if row is not None else {}
            if (row is None or row.user_id != user.id or BINDING in meta
                    or meta.get("delegation_id") != entry["delegation_id"]):
                raise ValueError("The background chat cannot be claimed")
            row.meta = {**meta, BINDING: self.seal_background(BINDING, user.id, chat_id, entry["reply_id"], entry)}

    async def attest_background_calls(self, user, state):
        calls = [call for call in state["audit"] if call["generation"] == state["generation"]]
        if not any(call["name"] == "delegate_task" for call in calls):
            return
        async with self.background_transaction(state["chat_id"]) as (_, row):
            if row is None or row.user_id != user.id:
                raise ValueError("Background parent chat is unavailable")
            meta = row.meta or {}
            message_id = state["message_id"]
            previous = self.background_record(meta, CALLS, user.id, state["chat_id"], message_id)
            if previous is None:
                self.save_background_record(row, CALLS, message_id, calls)
            elif [(c["id"], c["name"], c["arguments"]) for c in previous] != [
                    (c["id"], c["name"], c["arguments"]) for c in calls]:
                # The provider attempted another group, even if OWUI rejects it before its callable.
                self.save_background_record(row, REJECTED, message_id, calls)

    async def record_background_child(self, state, user, call_id, receipt):
        reply_id = state["message_id"]
        link = {"chat_id": receipt["subagent_chat_id"], "delegation_id": receipt["delegation_id"]}
        async with self.background_transaction(state["chat_id"]) as (_, row):
            meta = (row.meta or {}) if row is not None else {}
            children = self.background_record(meta, CHILDREN, user.id, state["chat_id"], reply_id) or {}
            if row is None or row.user_id != user.id or (call_id in children and children[call_id] != link):
                raise ValueError("The background assignment cannot be linked to this chat")
            self.save_background_record(row, CHILDREN, reply_id, {**children, call_id: link})

    async def record_background_outcome(self, state, user, text):
        chat_id, reply_id = state["chat_id"], state["message_id"]
        async with self.background_transaction(chat_id) as (db, row):
            if row is None or row.user_id != user.id:
                return
            meta = row.meta or {}
            binding = self.background_binding(meta, user.id, chat_id) or {}
            if binding.get("reply_id") != reply_id or binding.get("outcome"):
                return
            reply = await self.background_message(chat_id, reply_id, db=db)
            if (not reply or reply.get("role") != "assistant" or reply.get("done") is not True
                    or reply.get("error") or not (reply.get("meta") or {}).get("response_ended_at")):
                return
            outcome = {"status": "completed", "result": text, "files": background_artifacts(reply, state["audit"])}
            row.meta = {**meta, BINDING: self.seal_background(
                BINDING, user.id, chat_id, reply_id, {**binding, "outcome": outcome})}

    async def record_background_report(self, chat_id, user, reply_id, report_id):
        async with self.background_transaction(chat_id) as (_, row):
            if row is None or row.user_id != user.id:
                raise ValueError("The background parent chat is unavailable")
            meta = row.meta or {}
            record = self.background_record(meta, READY, user.id, chat_id, reply_id) or {}
            reports = record.get("reports") or []
            if report_id not in reports:
                record = {**record, "reports": [*reports, report_id]}
                self.save_background_record(row, READY, reply_id, record)
            return record

    async def check_background_branch(self, db, row, state, report_id, *, allow_same_report=False):
        chat_id, message_id = state["chat_id"], state["message_id"]
        source_id = state["parallel"]["source_reply_id"]
        messages = await self.background_messages(chat_id, db=db)
        continuation = messages.get(message_id) or {}
        if continuation.get("role") != "assistant" or continuation.get("parentId") != report_id:
            raise ValueError("The background handoff has no verified delivery report")
        branch = self.background_branch(messages, row.current_message_id)
        source_index = next((i for i, message in enumerate(branch) if message["id"] == source_id), None)
        suffix = branch[source_index + 1:] if source_index is not None else []
        if (not any(message["id"] == message_id for message in suffix)
                or any(message.get("role") == "user" and not (message.get("meta") or {}).get("internal")
                       for message in suffix)):
            raise ValueError("The original background group is outside the active branch")

    async def accept_background_handoff(self, state, user, agent_id, call_id, continuation_id):
        chat_id = state["chat_id"]
        source_id = state["parallel"]["source_reply_id"]
        report_id = state["parallel"]["report_id"]
        async with self.background_transaction(chat_id) as (db, row):
            if row is None or row.user_id != user.id:
                raise ValueError("The background parent chat is unavailable")
            meta = row.meta or {}
            record = self.background_record(meta, READY, user.id, chat_id, source_id) or {}
            if record.get("accepted"):
                raise ValueError("The final handoff was already accepted")
            if self.background_record(meta, REJECTED, user.id, chat_id, source_id):
                raise ValueError("An additional assignment was rejected")
            if report_id not in record.get("reports", []):
                raise ValueError("The background handoff has no verified delivery report")
            await self.check_background_branch(db, row, state, report_id)
            accepted = {"agent_id": agent_id, "call_id": call_id, "message_id": state["message_id"],
                        "report_id": report_id, "continuation_id": continuation_id}
            self.save_background_record(row, READY, source_id, {**record, "accepted": accepted})
            return accepted

    async def reserve_background_attempt(self, request, state, user, task_id):
        chat_id = state["chat_id"]
        source_id = state["parallel"]["source_reply_id"]
        handoff = state["background_handoff"]
        request_id = state["request_id"]
        async with self.background_transaction(chat_id) as (db, row):
            if row is None or row.user_id != user.id:
                raise ValueError("The background parent chat is unavailable")
            meta = row.meta or {}
            record = self.background_record(meta, READY, user.id, chat_id, source_id) or {}
            if record.get("accepted") != handoff or self.background_record(meta, REJECTED, user.id, chat_id, source_id):
                raise ValueError("The verified background handoff is unavailable")
            if record.get("delivered"):
                return "delivered"
            attempts = dict(record.get("attempts") or {})
            previous_id = record.get("attempt_id")
            previous = attempts.get(previous_id) or {}
            if previous.get("status") == "running":
                if previous_id == request_id:
                    await self.current_background_attempt(request, db, row, state, user)
                    return "running"
                previous_task = previous.get("task_id")
                if not previous_task or previous_task in await self.background_task_ids(request, chat_id):
                    return "busy"
                attempts[previous_id] = {**previous, "status": "interrupted"}
            await self.check_background_branch(db, row, state, handoff["report_id"])
            actions = record.get("actions") or []
            unknown = next((action for action in actions if not action.get("result")), None)
            if unknown:
                name = unknown["operation"]["name"]
                raise ValueError(f"The outcome of background Tool {name} is unknown. The action was not repeated.")
            if actions:
                state["background_recovered_actions"] = actions
                state["audit"].extend(action["call"] for action in actions)
                state["generation"] = max(action["call"]["generation"] for action in actions)
                state["provider_reasoning"] = {
                    action["call"]["generation"]: action["reasoning"] for action in actions if action.get("reasoning")
                }
            attempts[request_id] = {"message_id": state["message_id"], "task_id": task_id, "status": "running"}
            self.save_background_record(row, READY, source_id, {
                **record, "attempt_id": request_id, "attempts": attempts,
            })
            return "running"

    async def current_background_attempt(self, request, db, row, state, user):
        chat_id = state["chat_id"]
        source_id = state["parallel"]["source_reply_id"]
        request_id = state["request_id"]
        if row is None or row.user_id != user.id:
            raise ValueError("The background parent chat is unavailable")
        meta = row.meta or {}
        record = self.background_record(meta, READY, user.id, chat_id, source_id) or {}
        attempt = (record.get("attempts") or {}).get(request_id) or {}
        if (record.get("attempt_id") != request_id or attempt.get("message_id") != state["message_id"]
                or attempt.get("status") != "running" or record.get("accepted") != state["background_handoff"]
                or self.background_record(meta, REJECTED, user.id, chat_id, source_id)):
            raise ValueError("This background delivery attempt is no longer active")
        task_id = attempt.get("task_id")
        if task_id and task_id not in await self.background_task_ids(request, chat_id):
            raise ValueError("The native background delivery task has stopped")
        await self.check_background_branch(db, row, state, state["background_handoff"]["report_id"],
                                           allow_same_report=True)
        return record

    async def begin_background_action(self, request, state, user, operation, arguments, properties):
        candidates = background_action_candidates(state, operation["name"], arguments, properties)
        chat_id, request_id = state["chat_id"], state["request_id"]
        source_id = state["parallel"]["source_reply_id"]
        async with self.background_transaction(chat_id) as (db, row):
            record = await self.current_background_attempt(request, db, row, state, user)
            actions = list(record.get("actions") or [])
            started = {action["call"]["id"] for action in actions if action["attempt_id"] == request_id}
            call = next((call for call in candidates if call["id"] not in started), None)
            if call is None:
                raise ValueError("The background Tool call has no matching provider observation")
            for action in actions:
                if action["operation"] != operation or action["arguments"] != arguments:
                    continue
                earlier_attempt = action["attempt_id"] != request_id
                earlier_generation = action["call"]["generation"] != state["generation"]
                if not action.get("result") and (earlier_attempt or earlier_generation):
                    raise ValueError("The previous background Tool outcome is unknown")
                if earlier_attempt:
                    return action["result"]
            actions.append({"attempt_id": request_id, "operation": operation, "arguments": arguments, "call": call})
            self.save_background_record(row, READY, source_id, {**record, "actions": actions})
            return None

    async def confirm_background_actions(self, state, user):
        chat_id, request_id = state["chat_id"], state["request_id"]
        source_id = state["parallel"]["source_reply_id"]
        messages = state["source"][state["user_boundary"] + 1:]
        pairs = {}
        for index, ordinal, result_index in completed_pairs(messages):
            assistant = messages[index]
            tool_call = assistant["tool_calls"][ordinal]
            result = messages[result_index]
            if result_status(result.get("content")) == "completed":
                pairs[fingerprint(tool_call)] = {
                    "assistant_content": assistant.get("content"), "tool_call": tool_call,
                    "result": {key: result[key] for key in ("role", "tool_call_id", "content") if key in result},
                }
        if not pairs:
            return
        async with self.background_transaction(chat_id) as (_, row):
            if row is None or row.user_id != user.id:
                return
            record = self.background_record(row.meta or {}, READY, user.id, chat_id, source_id) or {}
            if record.get("attempt_id") != request_id or record.get("accepted") != state["background_handoff"]:
                return
            actions = list(record.get("actions") or [])
            changed = False
            for index, action in enumerate(actions):
                pair = pairs.get(audit_fingerprint(action["call"]))
                if action["attempt_id"] == request_id and not action.get("result") and pair:
                    observed = (state.get("provider_reasoning") or {}).get(action["call"]["generation"])
                    actions[index] = {**action, **pair, **({"reasoning": observed} if observed else {})}
                    changed = True
            if changed:
                self.save_background_record(row, READY, source_id, {**record, "actions": actions})

    async def finish_background_attempt(self, state, user, *, completed=False):
        chat_id, message_id = state["chat_id"], state["message_id"]
        source_id = state["parallel"]["source_reply_id"]
        request_id = state["request_id"]
        async with self.background_transaction(chat_id) as (db, row):
            if row is None or row.user_id != user.id:
                return
            record = self.background_record(row.meta or {}, READY, user.id, chat_id, source_id) or {}
            attempts = dict(record.get("attempts") or {})
            attempt = attempts.get(request_id) or {}
            if (record.get("attempt_id") != request_id or attempt.get("message_id") != message_id
                    or attempt.get("status") != "running"):
                return
            if completed and any(not action.get("result") for action in record.get("actions") or []):
                completed = False
            if completed:
                reply = await self.background_message(chat_id, message_id, db=db)
                if (not reply or reply.get("role") != "assistant" or reply.get("done") is not True
                        or reply.get("error") or not (reply.get("meta") or {}).get("response_ended_at")):
                    return
                record["delivered"] = message_id
            attempts[request_id] = {**attempt, "status": "completed" if completed else "interrupted"}
            self.save_background_record(row, READY, source_id, {**record, "attempts": attempts})
