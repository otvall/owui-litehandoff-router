# Spec Delta

## MODIFIED Requirements

### Requirement: Router and agents have separate capability sets

Router SHALL получать базовые Tools и Skills из административных Valves и routing Skills персонального реестра. Каждый агент SHALL получать рабочие возможности своей Workspace Model. Только промежуточный агент SHALL дополнительно получать `return_to_router` и инструкцию о возврате. Выбор адресата SHALL принадлежать только Router. При переходе система SHALL заменять набор возможностей атомарно.

#### Scenario: Router delegates to an agent with a specialized tool

- **WHEN** у Router доступны `lite_delegate` и базовый Tool, а у A — специализированный Tool
- **THEN** до передачи специализированный Tool A не становится доступным Router
- **AND** после передачи A получает только рабочие инструменты своей модели и допустимый для его режима управляющий Tool
- **AND** A и её инструменты не могут выбрать следующую модель для этого хода

#### Scenario: The router and the next agent each regain their own tools

- **WHEN** A возвращает результат и Router назначает B, причём у A и B есть разные рабочие Tools с одинаковым именем
- **THEN** Router получает свой каталог и инструменты, B выполняет свой callable со своими настройками, Skills, MCP и привязкой Machines от лица пользователя этого чата
- **AND** ни Router, ни финальный B не получают инструмент возврата A, а сохранённый callable A не может совершить переход позднее

#### Scenario: Return cannot be injected into a final agent

- **WHEN** ресурс модели или destination inlet вводит одноимённый либо подменённый `return_to_router` в расширенном режиме
- **THEN** подготовка сообщает о конфликте до вызова провайдера и не публикует подменённый callable

#### Scenario: A target fails before it becomes active

- **WHEN** новые права, обязательное подключение, inlet или проверка контекста B препятствуют подготовке
- **THEN** пользователю показана причина, B не становится владельцем, назначение не расходуется и частично подготовленные ресурсы B освобождаются
- **AND** ранее принятые результаты остаются доступны по своим правам, переход и исполненные действия не повторяются автоматически
