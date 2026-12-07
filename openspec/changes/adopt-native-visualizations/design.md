# Design

## Context

`prepare_model` собирает реестр для каждой генерации и выбирает штатные читалки Skills. Прежний Inline Visualizer 2.2.3 поставляется отдельными Tool и Skill и уже проверяется собственными сценариями. Перед реализацией этого изменения нужен выпуск `upgrade-owui-0135-compatibility`. [Подготовка модели](../../../src/lite_handoff_router/model_execution.py) · [Протокол браузерной проверки Inline Visualizer](../../../docs/visualizer-browser-evidence.md)

## Goals / Non-Goals

Использовать штатный визуализатор и его браузерный рантайм с двумя обычными Functions. Приёмка распространяется на обычный просмотр сохранённых чатов. Режимы общего доступа, формат штатного виджета и политика iframe определяются OWUI.

## Decisions

### Из штатного реестра выбрать конкретный builtin

На этапе сборки Tool registry запросить `get_builtin_tools` с эффективной моделью и реальным пользователем исполнения. Для определения допуска учитывать штатный capability встроенных Tools и `meta.builtinTools.visualizations`. Из результата взять только `render_visualization`, сохранив `tool_id: builtin:render_visualization`, `type: builtin`, штатное описание и callable. Другие встроенные операции и scoped Skill readers продолжают проходить действующий путь. Для Visualizations передать текущие chat/message/event bindings, а затем использовать существующий вызов и сохранение результата OWUI. UI распознаёт виджет по типу и ID. [Реестр OWUI](https://github.com/open-webui/open-webui/blob/v0.13.5/backend/open_webui/utils/tools.py#L669-L765) · [Определение визуализации во фронтенде](https://github.com/open-webui/open-webui/blob/v0.13.5/src/lib/components/chat/Messages/structuredOutput.ts#L464-L478)

### Сохранить вариант установки с Inline Visualizer

Штатный переключатель позволяет проводить пилот на одной Workspace Model. Inline Visualizer 2.2.3 публикует `visualize`, поэтому оба имени могут сосуществовать при явно настроенных возможностях. Если подключённый внешний или локальный Tool занял `render_visualization`, диагностика должна указать конфликт до публикации реестра. Удаление либо замена настроенного Tool/Skill остаётся действием администратора. История существующих виджетов Inline остаётся доступна по текущей политике.

### Положиться на жизненный цикл виджета OWUI

Потоковые аргументы дают безопасное HTML/SVG-превью. Завершённый вызов с `accepted` и включённым исполнением скриптов позволяет штатному iframe запустить виджет. Для графика модель объявляет `libraries: ["chartjs"]`, а UI загружает Chart.js из сборки официального образа. Сценарий приёмки блокирует внешний сетевой трафик браузера и сохраняет прежнюю политику iframe. Вызов и результат остаются в structured output того сообщения, где работала модель. [Рендер виджета](https://github.com/open-webui/open-webui/blob/v0.13.5/src/lib/components/chat/Messages/VisualizationToolCall.svelte) · [Зависимость фронтенда](https://github.com/open-webui/open-webui/blob/v0.13.5/package.json) · [Сборка Docker](https://github.com/open-webui/open-webui/blob/v0.13.5/Dockerfile)

## Risks / Trade-offs

- Принятые аргументы не гарантируют корректный JavaScript. Браузерная приёмка проверяет отрисованный canvas, изменение состояния по кнопке и восстановление после повторного открытия. Сценарий с пропущенной библиотекой проверяет отказ и способность модели исправить вызов. [Исправление проверки Chart.js](https://github.com/open-webui/open-webui/pull/34912)
- Для Share Preview отсутствие виджета является штатным поведением. Отдельно проверить взаимодействие в открытом дочернем чате и отсутствие перенаправления запроса от виджета в родительский чат. [Share Preview](https://github.com/open-webui/open-webui/issues/34611) · [Дочерние чаты](https://github.com/open-webui/open-webui/issues/34382)

## Migration Plan

Начать с модели без подключённого плагина, включить штатный переключатель и пройти браузерные сценарии. Затем повторить с существующей установкой Inline Visualizer 2.2.3. Отключение Visualizations прекращает выдачу новых встроенных вызовов выбранной модели. Ранее сохранённый вывод читается по штатному пути.
