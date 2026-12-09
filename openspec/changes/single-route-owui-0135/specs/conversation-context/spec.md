# Spec Delta

## MODIFIED Requirements

### Requirement: Preserve the current tool continuation

Полные валидные вызовы и результаты текущего исполнителя SHALL сохраняться в серверной истории. Между продолжениями модель SHALL получать структурно корректное представление с окном N для результатов прошлых ходов и допустимым summary по context-budgeting. Служебные user-сообщения с изображением результата SHALL NOT считаться новым запросом. Сокращение представления SHALL NOT менять исполнителя или подтверждать handoff вместо серверного exchange.

#### Scenario: Agent performs multiple sequential tool calls

- **WHEN** A последовательно выполняет два своих Tools
- **THEN** окно N учитывает только результаты до текущего пользовательского сообщения. Результаты обеих операций остаются доступными при продолжении даже при N=0. Сводка может заменить только более ранние завершённые пользовательские ходы
- **AND** модель остаётся A до завершения пользовательского запроса

#### Scenario: Tool produces an image represented as a user message

- **WHEN** OWUI добавляет изображение результата Tool в служебное user-сообщение
- **THEN** система сохраняет прежнюю связь с Tool-цепочкой; этот текстовый/HTML этап не вводит новый контракт раздельного скрытия агрегированных изображений
- **AND** Router не запускается заново только из-за роли `user` этого сообщения

#### Scenario: A handoff marker is absent from the compacted view

- **WHEN** модельное представление содержит плашку либо summary вместо старого handoff exchange
- **THEN** сервер определяет допустимый переход по полному источнику и своему runtime-состоянию
- **AND** текст summary и похожие клиентские данные не подтверждают переход

#### Scenario: The active agent continues after tool approval

- **WHEN** пользователь подтверждает инструмент A и Open WebUI возобновляет тот же ответ новым HTTP-запросом
- **THEN** подтверждённый инструмент и следующие генерации используют разрешённые для A ресурсы и историю исходного сообщения
- **AND** следующий самостоятельный пользовательский ход получает собственный выбор маршрута

### Requirement: Ordinary skill catalog follows native OWUI XML

Router SHALL выводить после `routing_skills` отдельный `<available_skills>` с записями `<skill>` и дочерними `id`, `name`, `description`. Оба блока SHALL присутствовать даже пустыми. Обычные Skills SHALL объединять конфигурацию, карточку Router и явный выбор в чате без дублей. Routing Skills SHALL NOT повторяться в обычном каталоге. Агент SHALL получать только свой `available_skills` без Router-каталога.

#### Scenario: User explicitly selects an ordinary chat skill

- **WHEN** пользователь выбирает Skill через `skill_ids` запроса либо native mention текущего user-сообщения
- **THEN** Router фиксирует выбор на текущий запрос и включает доступный активный Skill в `available_skills`
- **AND** Skill только из чата читается с правами пользователя, включая повторную проверку при native callable refresh; owner-доступ не подменяет отказ
- **AND** прошлые mentions и произвольный metadata-каталог не добавляют Skills; обычный выбор не разрешает делегирование

#### Scenario: A selected skill is also configured or used for routing

- **WHEN** один ID поступил из нескольких источников
- **THEN** обычный каталог содержит не более одной записи и сохраняет owner-права явно настроенного ресурса
- **AND** при наличии ID в routing-реестре он представлен только routing-записями с точными agent IDs

#### Scenario: Chat choice is not an agent grant

- **WHEN** Router передаёт запрос агенту
- **THEN** адресат сохраняет только собственный набор Skills и не наследует chat-only Skills Router
- **AND** новый запрос заново определяет явный выбор; недоступный или неактивный выбранный Skill не читается с правами владельца Router

### Requirement: Current skill catalog is protected server tool context

Router и агенты с доступными Skills SHALL получать одну актуальную пару `assistant.tool_calls(list_available_skills)` → `tool` со строковым XML. Router SHALL получать `routing_skills` и `available_skills`, выбранный агент — собственный `available_skills`. Пара SHALL NOT расходовать N, предоставлять callable/schema или учитываться как действие модели либо чтение routing Skill.

#### Scenario: Old or wide native catalog exists

- **WHEN** исходная история содержит прежние либо native каталоги Skills
- **THEN** они исключаются из модельного представления, а свежая scoped-пара добавляется Router или агенту с доступными Skills
- **AND** текущий каталог не дублируется в system и не изменяет user-вопрос

#### Scenario: Continue the current tool chain

- **WHEN** Router или выбранный агент получает результаты инструментов текущего хода
- **THEN** единственная пара каталога остаётся сразу после текущего вопроса и перед вызовами и результатами этого хода

#### Scenario: All working results are hidden

- **WHEN** N=0 и каталог положен адресату по текущему scope
- **THEN** собственный актуальный каталог адресата остаётся полным, включая пустые блоки
- **AND** Tools получают ту же пару в __messages__, которую видит модель

#### Scenario: Agent has no available skills

- **WHEN** у выбранного агента нет доступных Skills
- **THEN** его модельный запрос не содержит пары каталога, системной инструкции по Skills или встроенных читателей Skills
- **AND** отозванный или широкий каталог не восстанавливается из истории

#### Scenario: Inlet changes service context

- **WHEN** destination inlet удаляет, подменяет, дублирует или сам добавляет служебную пару
- **THEN** подготовка отклоняется независимо от N
- **AND** неверный каталог не публикуется в executable registry

### Requirement: Historical skill instructions do not become active instructions

Справка Router SHALL отмечать загрузку рабочего Skill по его ID и чтение routing-профиля по `agent_id` без полного исторического текста инструкций. Из завершённых запросов полные результаты читателей SHALL исключаться из нативной истории и входа суммаризатора. Текущие разрешённые чтения SHALL сохраняться в Tool-цепочке исполнителя сверх окна истории.

#### Scenario: Another agent loaded a working skill

- **WHEN** в завершённом запросе B загрузил Skill через `view_skill`, чтение файла или поиск по файлам
- **THEN** Router получает сведения о загрузке без полного текста инструкций B
- **AND** A не получает служебную загрузку Skill B в собственной Tool-истории

#### Scenario: A current skill read is needed for execution

- **WHEN** A загрузил разрешённый собственный Skill в текущем запросе
- **THEN** результат остаётся доступен A на следующем продолжении
- **AND** при следующем пользовательском сообщении актуальные инструкции подготавливаются заново

#### Scenario: The same agent returns after a skill update

- **WHEN** A выбран в новом пользовательском запросе после изменения ранее прочитанного Skill
- **THEN** полная старая загрузка Skill не восстанавливается из завершённого запроса как нативный Tool result
- **AND** A получает актуальный каталог и при необходимости читает действующие инструкции заново

#### Scenario: Router read a shared profile

- **WHEN** Router прочитал разрешённый routing-профиль в текущем ходе и затем передаёт запрос
- **THEN** прочитанные страницы остаются в текущей цепочке Router, пока профиль доступен
- **AND** страницы профиля не входят в рабочий контекст агента
- **AND** в последующих ходах и сводке доступны только допустимые сведения о чтении без текста профиля и пути

### Requirement: Routing skill catalog uses XML without changing scope

Каталог Router SHALL использовать `routing_skills` с записями `<agent>` без атрибутов и дочерними `agent_id`, `agent_name`, `description` в этом порядке. `agent_id` SHALL передаваться при чтении и передаче. XML SHALL экранироваться. Каталог SHALL NOT расширять доступ, заменять схемы Tools или содержать Skill ID, имя Skill, путь, версию и полный профиль.

#### Scenario: Two independent routing skills are available

- **WHEN** прежний источник `AGENTS` содержит доступных A и B с отдельными routing Skills
- **THEN** XML содержит две записи с точными Workspace Model ID, названиями моделей и краткими описаниями из соответствующих Skills
- **AND** инструкции требуют читать профиль по `agent_id` перед передачей

#### Scenario: Catalog contains special characters or is empty

- **WHEN** название содержит XML-символы либо пользователю не разрешён ни один агент
- **THEN** XML остаётся корректным и не создаёт ложных записей
- **AND** Router может сообщить об отсутствии агентов без вызова делегирования

#### Scenario: Baseline does not include folder routing

- **WHEN** администратор очищает `routing_skill_id` и возвращается к сохранённому `AGENTS`
- **THEN** формат каталога и аргумент `agent_id` сохраняются
- **AND** новый читатель открывает отдельный Skill из восстановленного соответствия

#### Scenario: Routing profiles are stored in one skill

- **WHEN** общий Workspace Skill с `agents.json` содержит разрешённые профили A и B и профиль недоступного C
- **THEN** Router получает тот же XML-формат с одной записью на каждого разрешённого агента и описанием из `agents.json`
- **AND** общий `SKILL.md`, перечень файлов и сырое содержимое `agents.json` отсутствуют в каталоге

#### Scenario: A working model receives skills after routing

- **WHEN** агент получает текущий вопрос после передачи
- **THEN** скрытый `list_available_skills` при наличии Skills содержит только собственный блок `available_skills`
- **AND** у Router один скрытый результат может содержать оба блока, а текущее чтение профиля следует за ним обычным Tool exchange

## REMOVED Requirements

### Requirement: Shared dialogue follows the selected agent

**Reason**: Прежний контракт включал выполнение дочерних заданий группы.

**Migration**: Для одиночного маршрута действует требование «The selected agent receives the original routed dialogue».

### Requirement: Context limits do not silently change conversation meaning

**Reason**: Прежний контракт включал выполнение дочерних заданий группы.

**Migration**: Для одиночного маршрута действует требование «Context limits apply to the routed turn».

### Requirement: Model requests emit one composed system message

**Reason**: Прежний контракт включал выполнение дочерних заданий группы.

**Migration**: Для одиночного маршрута действует требование «Router and selected agent each emit one composed system message».

## ADDED Requirements

### Requirement: The selected agent receives the original routed dialogue

При обычном handoff агент SHALL получать текущий запрос и очищенное представление общей видимой переписки. При включённом context-budgeting допустимый старый префикс SHALL передаваться общей для Router и обычных агентов сводкой со свежим хвостом. Текущий вопрос и вложения SHALL сохраняться без пересказа, чужие системные инструкции SHALL исключаться. После подтверждённой передачи продолжения SHALL использовать контекст того же агента в исходном чате.

#### Scenario: User refers to another agent answer

- **WHEN** ранее B ответил пользователю, а новое уточнение Router передал A
- **THEN** A получает текст уточнения и ответ B с заглушками для распознанных блоков Inline Visualizer либо существенные сведения из ответа в обозначенном summary
- **AND** A не получает системный промпт или рабочие Skills B

#### Scenario: User supplied attachment survives handoff

- **WHEN** исходный запрос содержит поддерживаемый OWUI файл или изображение
- **THEN** контекст выбранного агента сохраняет ссылку или штатное представление этого вложения
- **AND** передача не заменяет исходный запрос только пересказом Router

#### Scenario: An existing chat contains retired group results

- **WHEN** после обновления пользователь продолжает сохранённый чат с результатами прежних заданий
- **THEN** видимый диалог и доступные пользователю вложения сохраняются в чате
- **AND** записи заданий не открывают новый маршрут, не исполняются и не публикуются агенту как вызовы его инструментов

### Requirement: Context limits apply to the routed turn

Система SHALL применять скрытие результатов и пересказ только по явной административной политике context-budgeting с обозначением в контексте модели. При невозможности вместить защищённые данные SHALL возвращаться понятная ошибка без повторного исполнения Tools. Сырые чужие результаты SHALL NOT превращаться в собственную Tool-историю адресата, в том числе через summary.

#### Scenario: Context exceeds the provider limit

- **WHEN** после допустимого скрытия и суммаризации вход не помещается в бюджет либо провайдер отклоняет его по длине
- **THEN** пользователь получает ошибку ограничения контекста
- **AND** система не скрывает дополнительное усечение за успешным ответом и не повторяет выполненные действия

#### Scenario: Another agent needs a previously produced artifact

- **WHEN** A требуется результат B, представленный в общем ответе или доступном файле
- **THEN** A использует это общее представление с сохранением штатных прав
- **AND** отсутствующий в нём сырой Tool result B не подставляется автоматически как результат Tool A

#### Scenario: Context policy is disabled

- **WHEN** окно результатов и собственная суммаризация отключены
- **THEN** система не заменяет историю плашками или summary и не применяет прежние checkpoints
- **AND** штатная суммаризация OWUI не включается автоматически
- **AND** итоговый формат исторических handoff, единого system и XML-каталога сохраняется независимо от N

### Requirement: Router and selected agent each emit one composed system message

Исходящий API-массив `messages` Router или выбранного агента SHALL начинаться с одного `system`-сообщения, объединяющего собственный промпт, служебные правила и допустимые системные добавления. XML-каталоги Skills SHALL передаваться отдельным служебным Tool result. Исторические Tool results SHALL NOT переноситься в system. Chat template SHALL получать схемы через отдельное API-поле `tools`.

#### Scenario: Prompt and skill catalog were assembled separately

- **WHEN** подготовлены промпт Router, каталог Skills и дополнительные разрешённые системные инструкции
- **THEN** до отправки промпт и правила объединяются в один system, а XML-каталог остаётся отдельным tool-сообщением
- **AND** runtime-шаблон GLM формирует собственные Tools/Reasoning sections без ручного дублирования в промпте

#### Scenario: Agent is selected after Router

- **WHEN** Router передал запрос A
- **THEN** A получает один `system` с промптом карточки, пояснением об истории, инструкциями MCP и терминала в этом порядке с учётом допустимых изменений destination inlet
- **AND** этот `system` объясняет, что история может содержать ответы других агентов и подпись автора указывает, кому принадлежат действия и артефакты
- **AND** при наличии Skills A получает отдельный scoped-каталог и схемы читателей Skills
- **AND** эта норма не требует выдачи `lite_delegate` агенту или изменения его модели
