# OWUI Lite Handoff Router

Router для Open WebUI **0.13.5**: самостоятельный ответ или передача
текущего запроса разрешённому агенту через routing Skill и `lite_delegate`.
Для составной задачи `delegate_task` отправляет независимые задания штатным
фоновым сабагентам OWUI. После получения результатов Router может передать
итоговую работу C.
Агент продолжает тот же чат; новое сообщение снова получает Router.
Пользователю достаточно прав на модели: настроенные Tools/Skills/MCP загружаются
с правами владельца соответствующей Workspace Model. Личность пользователя,
его UserValves, OAuth и доступ к чатам/обычным файлам сохраняются.

Установочный комплект: один Filter и один Pipe со встроенными управляющими Tools. Runtime использует
библиотеки OWUI и доступные внутри контура модели/сервисы.

`tool_result_history_limit` в Router Preparation сохраняет N свежих рабочих
Tool results из прошлых ходов в контексте модели и заменяет остальные плашкой
без изменения чата. Результаты текущего хода идут сверх этого окна.
История передач остаётся в отдельных Tool-сообщениях, Router получает один
system с правилами и отдельный служебный `list_available_skills` с XML-каталогами. [Пример запроса](docs/context.md#пример-третьего-запроса-router).
Каталоги разделены на `routing_skills` и штатный по форме `available_skills`;
обычные Skills Router доступны из конфигурации, карточки модели и выбора в чате.

- [Установка и настройка](docs/setup.md)
- [Сборка образа OWUI с доработками дочерних чатов](docs/owui-background-image.md)
- [Промпт Router, routing Skills и общие ресурсы](docs/router-configuration.md)
- [Разработка и подготовка зависимостей](docs/development.md)
- [Проверки совместимости](docs/compatibility.md)
- [Контекст и обмен результатами](docs/context.md)
- [Пример контекста Router и двух агентов в одном чате](docs/agent-context-example.md)
- [Разделение Skills](docs/skills.md)
- [Агент для создания routing Skills](docs/routing-author-agent.md)
- [Фактическая приёмка](docs/acceptance.md)

```sh
python3 tools/build_functions.py
PYTHONPATH=src .venv/bin/python -m unittest discover -s tests -v
.venv/bin/python tools/run_native_tests.py
```

План и критерии приёмки фонового режима находятся в
[OpenSpec](openspec/changes/use-native-background-subagents/tasks.md).

Установите Functions `dist/router_preparation.py` и `dist/lite_handoff_router.py`.
Для OWUI 0.13.3 используйте [предыдущую пару Functions](docs/setup.md#обновление-и-откат).
Отдельный Tool `dist/routing_skill_authoring.py` устанавливается по инструкции помощника.
Версия указана информационно в metadata; runtime не ограничивает запуск по номеру версии.
При обновлении сохраните и восстановите `AGENTS` и Valves обеих Functions.
