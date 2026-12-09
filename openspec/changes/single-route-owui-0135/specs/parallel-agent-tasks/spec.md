# Spec Delta

## REMOVED Requirements

### Requirement: Parallel work remains part of normal router inference

**Reason**: Выполнение групп через Lite снято с поддержки.

**Migration**: Router отвечает сам либо передаёт ход одному агенту.

### Requirement: Both routing tools use the same permitted registry

**Reason**: Выполнение групп через Lite снято с поддержки.

**Migration**: Персональный реестр питает манифест и единственный выбор через `lite_delegate`.

### Requirement: Parallel delegation is an executable inline capability

**Reason**: Выполнение групп через Lite снято с поддержки.

**Migration**: Обновить Functions и промпт Router. Для передачи одного хода использовать `lite_delegate(agent_id)`.

### Requirement: The whole batch is validated before dispatch

**Reason**: Выполнение групп через Lite снято с поддержки.

**Migration**: Выбрать одного адресата или уточнить задачу до передачи.

### Requirement: Administrative limits control availability

**Reason**: Выполнение групп через Lite снято с поддержки.

**Migration**: Сохранённые значения `max_parallel_tasks` и `parallel_timeout_seconds` игнорируются при загрузке. Из актуальных Valves удалить оба поля.

### Requirement: Each worker owns its model settings and capabilities

**Reason**: Выполнение групп через Lite снято с поддержки.

**Migration**: Настроить Tools, параметры и Skills на карточке выбранной модели.

### Requirement: Worker inputs and runtime remain isolated

**Reason**: Выполнение групп через Lite снято с поддержки.

**Migration**: Агенту передаётся отфильтрованный контекст основного чата с его исходным вопросом.

### Requirement: Parallel execution waits for the whole group

**Reason**: Выполнение групп через Lite снято с поддержки.

**Migration**: Продолжения выполняются в штатном Tool loop того же чата.

### Requirement: Only one separate group is accepted per user request

**Reason**: Выполнение групп через Lite снято с поддержки.

**Migration**: Все управляющие вызовы в ходе ограничены одной подтверждённой передачей.

### Requirement: Results report complete and attributable outcomes

**Reason**: Выполнение групп через Lite снято с поддержки.

**Migration**: Сохранённые результаты доступны как данные прежнего диалога.

### Requirement: Truncation and context limits remain explicit

**Reason**: Выполнение групп через Lite снято с поддержки.

**Migration**: Применять существующий бюджет обычных инструментов к их результатам.

### Requirement: Final handoff requires a successful group

**Reason**: Выполнение групп через Lite снято с поддержки.

**Migration**: Единственная передача происходит непосредственно из Router.

### Requirement: Downstream agents receive results as input data

**Reason**: Выполнение групп через Lite снято с поддержки.

**Migration**: Использовать исходный запрос и разрешённые вложения основного чата.

### Requirement: Artifact transfer preserves native file access

**Reason**: Выполнение групп через Lite снято с поддержки.

**Migration**: Проверять доступ к файлам чата от имени его пользователя.

### Requirement: Cancellation and deadlines stop unfinished work

**Reason**: Выполнение групп через Lite снято с поддержки.

**Migration**: Применять Stop и освобождение ресурсов текущего маршрута.

### Requirement: Native tool approvals are preserved

**Reason**: Выполнение групп через Lite снято с поддержки.

**Migration**: Использовать штатное подтверждение Tools выбранного исполнителя.

### Requirement: A new user message starts a fresh router cycle

**Reason**: Выполнение групп через Lite снято с поддержки.

**Migration**: Начало нового хода регулирует `skill-based-handoff`.

### Requirement: Supported deployment remains self contained

**Reason**: Выполнение групп через Lite снято с поддержки.

**Migration**: Устанавливать пару Functions для одиночного маршрута на OWUI 0.13.5.
