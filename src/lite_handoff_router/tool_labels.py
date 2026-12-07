"""Display labels belong to the resolved tool registry, outside provider schemas."""

import json


def tool_label_text(value):
    if isinstance(value, str) and value.isprintable() and 0 < len(value.strip()) <= 120:
        return value.strip()
    return None


def tool_labels(*fields):
    labels = {}
    for field in fields:
        labels.update({key: text for key in ("name", "running", "completed")
                       if (text := tool_label_text(field.get("display_" + key)))})
    if not labels:
        return {}
    return {"tool_labels": labels}


def tool_label_operations(frontmatter):
    try:
        operations = json.loads(frontmatter.get("display_operations", "{}"))
    except (ValueError, RecursionError):
        return {}
    return {name: values for name, values in operations.items() if isinstance(values, dict)} \
        if isinstance(operations, dict) else {}


def openapi_tool_labels(data, methods):
    paths = (data.get("openapi") or {}).get("paths") or {}
    return {operation["operationId"]: tool_labels({"display_name": operation.get("summary")})
            for path in paths.values() if isinstance(path, dict)
            for method, operation in path.items()
            if method in methods and isinstance(operation, dict) and isinstance(operation.get("operationId"), str)}


LITE_TOOL_LABELS = {
    "read_routing_profile": {"name": "Читаю профиль агента"},
    "lite_delegate": {"running": "Передаю задачу агенту", "completed": "Задача передана агенту"},
    "delegate_task": {"running": "Запускаю параллельное задание", "completed": "Задание выполнено"},
    "view_skill": {"name": "Читаю скилл"},
    "read_skill_file": {"name": "Читаю файл скилла"},
    "grep_skill_files": {"name": "Ищу по файлам скилла"},
}
