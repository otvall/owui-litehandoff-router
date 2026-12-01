"""Measure the model-facing request without contacting the provider."""

from dataclasses import dataclass
import json
import logging

from .context_policy import CONTEXT_MIN_RESPONSE_TOKENS, CONTEXT_SAFETY_MARGIN_TOKENS
from .history import CONVERSATION_HISTORY_TOOL, HISTORICAL_AGENT_TURN
from .native_context import NATIVE_CONTEXT_NAMES, native_record
from .protocol import AGENT_HISTORY_HEADING, SHARED_SUMMARY_PREFIX, completed_pairs, last_user, object_value
from .skills import READERS, ROUTING_PROFILE_READER
from .tool_history import result_status

MEDIA_PARTS = {"image_url", "input_image", "video_url", "audio_url", "input_audio", "file", "input_file"}
TOOL_BUDGET_EXCLUSIONS = READERS | NATIVE_CONTEXT_NAMES | {
    CONVERSATION_HISTORY_TOOL, HISTORICAL_AGENT_TURN, ROUTING_PROFILE_READER, "lite_delegate", "lite_parallel", "delegate_task",
}
TOOL_BUDGET_EXCERPT_CHARS = 1024
TOOL_BUDGET_NOTICE = "[Tool result shortened to fit the context window"
BUDGET_LOG = logging.getLogger(__name__)


class ContextBudgetExceeded(RuntimeError):
    """The prepared model request exceeds its configured input budget."""


@dataclass(frozen=True)
class ContextBudgetEstimate:
    breakdown: dict[str, int]
    mode: str
    exact_total: int | None = None

    @property
    def total(self):
        return self.exact_total if self.exact_total is not None else sum(self.breakdown.values())


def input_budget(policy, draft=None):
    window = policy.get("context_window_tokens")
    if window is None:
        return None
    draft = draft or {}
    options = draft.get("options")
    ollama_limit = options.get("num_predict") if isinstance(options, dict) else None
    output_limits = [draft.get(key) for key in ("max_tokens", "max_completion_tokens", "max_output_tokens")]
    output_limits.extend((ollama_limit, CONTEXT_MIN_RESPONSE_TOKENS))
    reserve = max(value for value in output_limits if type(value) is int and value > 0)
    return max(0, window - reserve - CONTEXT_SAFETY_MARGIN_TOKENS)


def estimate_context_budget(draft, *, count_serialized_request=None):
    messages = draft["messages"]
    schemas = draft.get("tools") or []
    breakdown = dict.fromkeys(("system", "dialogue", "tool exchanges", "tool schemas", "summary", "media", "overhead"), 0)

    def count(value):
        if not value:
            return 0
        text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, separators=(",", ":"))
        return (len(text.encode("utf-8", errors="replace")) + 2) // 3

    breakdown["tool schemas"] = count(schemas)
    breakdown["overhead"] = 8 + 6 * len(messages)
    for message in messages:
        role = message.get("role")
        content = message.get("content")
        category = "system" if role == "system" else "tool exchanges" if role == "tool" else "dialogue"
        if isinstance(content, list):
            for part in content:
                if isinstance(part, dict) and part.get("type") in MEDIA_PARTS:
                    image = part.get("image_url")
                    detail = image.get("detail") if isinstance(image, dict) else None
                    breakdown["media"] += 256 if detail == "low" else 2048
                else:
                    breakdown[category] += count(part)
        elif isinstance(content, str) and content.startswith(SHARED_SUMMARY_PREFIX):
            breakdown["summary"] += count(content)
        elif isinstance(content, str) and content.startswith(AGENT_HISTORY_HEADING + "\n"):
            _, _, data = content.partition("\n")
            history = object_value(data)
            summary = count(history.get("summary"))
            breakdown["summary"] += summary
            breakdown["dialogue"] += count(content) - summary
        else:
            breakdown[category] += count(content)
        for field in ("tool_calls", "tool_call_id", "name", "reasoning_content", "thinking",
                      "reasoning_details", "reasoning_items", "output"):
            breakdown["tool exchanges"] += count(message.get(field))
    if count_serialized_request is not None and not breakdown["media"]:
        # A model-specific local counter must include the actual chat template
        # and schema serialization. Keep the component estimates diagnostic.
        exact = count_serialized_request(messages, schemas)
        if type(exact) is int and exact >= 0:
            return ContextBudgetEstimate(breakdown, "exact", exact)
    return ContextBudgetEstimate(breakdown, "estimated")


def shorten_current_tool_results(draft, state, estimate, available):
    """Make a model-only copy of oversized ordinary results in the current turn."""
    messages = draft["messages"]
    first = last_user(messages) + 1
    if not first:
        return estimate, 0
    current = messages[first:]
    candidates = []
    for i, n, r in completed_pairs(current):
        call, result = current[i]["tool_calls"][n], current[r]
        name = (call.get("function") or {}).get("name")
        content = result.get("content")
        if (not name or name in TOOL_BUDGET_EXCLUSIONS or native_record(state, call, result)
                or (isinstance(content, str) and content.startswith(TOOL_BUDGET_NOTICE))):
            continue
        size = estimate_context_budget({"messages": [result]}).total
        if size > 1024:
            candidates.append((size, first + r, result))
    shortened = []
    for _, index, original in sorted(candidates, reverse=True):
        notice = f"{TOOL_BUDGET_NOTICE}; full result retained in chat; status={result_status(original.get('content'))}]"
        replacement = {key: original[key] for key in ("role", "tool_call_id", "name") if key in original}
        content = original.get("content")
        excerpt = content[:TOOL_BUDGET_EXCERPT_CHARS] if isinstance(content, str) else ""
        replacement["content"] = notice + ("\n" + excerpt if excerpt else "")
        messages[index] = replacement
        shortened.append((index, notice))
        if available is not None:
            estimate = estimate_context_budget(draft)
            if estimate.total <= available:
                break
    if available is not None:
        for index, notice in shortened:
            if estimate.total <= available:
                break
            if messages[index]["content"] != notice:
                messages[index]["content"] = notice
                estimate = estimate_context_budget(draft)
    elif shortened:
        estimate = estimate_context_budget(draft)
    return estimate, len(shortened)


def check_context_budget(estimate, available, *, recipient, before, hidden_results):
    BUDGET_LOG.info("Context budget recipient=%s mode=%s input_before=%d input_after=%d budget=%d hidden_results=%d breakdown=%s",
                    recipient, estimate.mode, before, estimate.total, available, hidden_results, estimate.breakdown)
    if estimate.total > available:
        components = ", ".join(f"{key} {value}" for key, value in estimate.breakdown.items() if value)
        mode = "оценка" if estimate.mode == "estimated" else "точный подсчёт"
        raise ContextBudgetExceeded(
            f"Входной контекст превышает бюджет. {mode}: {estimate.total} токенов при лимите {available}. "
            f"До сжатия {before}. Скрыто результатов: {hidden_results}. {components}.")
