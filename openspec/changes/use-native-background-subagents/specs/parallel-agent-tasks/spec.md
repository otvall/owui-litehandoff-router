# Spec Delta

## ADDED Requirements

### Requirement: OWUI delivers background sub-agent reports

В сохранённом чате штатный механизм OWUI SHALL запускать независимые задания конкурентно в рамках своих фоновых лимитов. Каждый вызов SHALL возвращать подтверждение отправки с идентификатором созданного чата. Готовый отчёт SHALL доставляться через штатное внутреннее сообщение OWUI, связанное с исходным запуском.

#### Scenario: Two independent tasks overlap

- **WHEN** доступны два фоновых места, а A и B требуют нескольких продолжений после Tools
- **THEN** подтверждения отправки доступны до завершения задач, а интервалы исполнения A и B пересекаются
- **AND** OWUI доставляет их отчёты после завершения соответствующих задач

#### Scenario: Second task finishes first

- **WHEN** B завершился раньше A
- **THEN** краткое обновление о B может появиться в основном чате
- **AND** зависимый handoff к C доступен после успеха обоих, а итоговый пакет упорядочен по исходным вызовам

#### Scenario: Four calls execute concurrently

- **WHEN** четыре допустимых вызова выданы одной генерацией и доступны четыре места исполнения
- **THEN** интервалы исполнения четырёх работников пересекаются и за каждым вызовом сохранён его собственный идентификатор исполнения

### Requirement: Users stop background jobs through native child controls

Жизненный цикл фоновых заданий и остановка дочернего чата SHALL принадлежать OWUI. Stop в основном чате SHALL прерывать ответ родителя, а Stop у дочернего задания — это задание. Lite SHALL применять фоновые ограничения OWUI. Связанные соединения SHALL закрываться по завершении или остановке дочернего запроса.

#### Scenario: User stops one of two running workers

- **WHEN** A и B работают, а пользователь нажимает Stop у B в Threads
- **THEN** останавливается B, его соединения освобождаются, A продолжает работу
- **AND** отчёт о неполном исходе сохраняется, зависимый C не запускается и B не повторяется

#### Scenario: User stops only the parent response

- **WHEN** A уже отправлен в фон и пользователь останавливает текущий ответ в основном чате
- **THEN** A остаётся доступен в Threads для отдельной остановки и может доставить штатный отчёт после окончания

## MODIFIED Requirements

### Requirement: Parallel delegation is an executable inline capability

Lite SHALL предоставлять один `delegate_task` через штатный Tool loop без отдельного Workspace Tool. Вызов SHALL создавать штатный дочерний чат на служебной Workspace Model и исполнять поручение через подтверждённого фактического агента. Инструмент SHALL публиковаться только Router.

#### Scenario: Router attachments are empty

- **WHEN** Router Preparation назначен Router и служебной карточке, параллельная работа разрешена, а Tools/Skills в карточке Router пусты
- **THEN** вызов `delegate_task` запускает задание штатным механизмом
- **AND** отдельный Workspace Tool и его ручное включение не требуются

#### Scenario: Configured tool collides with the reserved name

- **WHEN** базовый ресурс пытается предоставить другой Tool с именем `delegate_task`
- **THEN** подготовка возвращает ошибку настройки до запуска моделей

#### Scenario: Router replaces the native builtin

- **WHEN** OWUI подготовил штатный builtin `delegate_task` для Router
- **THEN** Router предоставляет один вызов с обязательным `agent_id` из персонального реестра
- **AND** OWUI открывает дочерний чат со служебным ID, а запрос к провайдеру использует выбранного агента с его актуальной конфигурацией
- **AND** служебная карточка не используется как адресат, который может выбрать LLM Router

#### Scenario: Service preparation is unavailable

- **WHEN** служебная модель, её базовая цепочка или обязательный Filter недоступны
- **THEN** Router отклоняет фоновую отправку с явной причиной
- **AND** самостоятельный ответ и обычный handoff доступны

### Requirement: The whole batch is validated before dispatch

`delegate_task` SHALL принимать одно задание с `agent_id`, непустым `task` и необязательными `title`, `context` и `file_ids`. Lite SHALL проверять все назначения одной генерации до первого запуска. Ошибка структуры, адресата или файла SHALL отклонять всю группу. Аргументы SHALL NOT задавать владельца, параметры модели, Tools или Skills.

#### Scenario: One entry is invalid

- **WHEN** группа содержит допустимый A и неизвестный Model ID либо Skill ID вместо B
- **THEN** ни одна задача группы не запускается и ошибка указывает недопустимое задание

#### Scenario: File does not belong to the available inputs

- **WHEN** задание ссылается на файл вне доступных вложений родительского запроса
- **THEN** группа отклоняется до dispatch без получения этого файла

#### Scenario: One agent receives independent assignments

- **WHEN** несколько допустимых заданий адресованы одной модели
- **THEN** каждое задание получает отдельный дочерний чат и отдельный отчёт

#### Scenario: Legacy batch arguments

- **WHEN** вызов передаёт массив `tasks`
- **THEN** вся группа отклоняется до dispatch с ошибкой формата

#### Scenario: Four calls assign four tasks

- **WHEN** генерация содержит четыре допустимых вызова `delegate_task`
- **THEN** группа содержит четыре назначения, по одному на вызов

### Requirement: Administrative limits control availability

Предел числа задач одной генерации SHALL оставаться целым неотрицательным числом, по умолчанию четыре. Ноль SHALL отключать `delegate_task` Lite. Запуск SHALL учитывать `features.subagents`, доступность штатной функции, тип чата и фоновые лимиты OWUI.

#### Scenario: Administrator disables parallel tasks

- **WHEN** административный предел равен нулю
- **THEN** Router не предлагает `delegate_task`, а самостоятельный ответ и обычный handoff доступны

#### Scenario: Batch exceeds the configured maximum

- **WHEN** модель передаёт больше заданий, чем допускает действующий предел
- **THEN** группа отклоняется целиком без скрытого усечения списка

#### Scenario: The current chat is temporary

- **WHEN** для запроса отсутствует поддерживаемый сохранённый основной чат
- **THEN** параллельные задачи не запускаются и попытка вызова получает причину недоступности

#### Scenario: One task is enabled

- **WHEN** предел равен единице и Router выдаёт один допустимый вызов
- **THEN** это назначение исполняется как полная группа

#### Scenario: Actor has no native subagent permission

- **WHEN** пользователю запрещены сабагенты либо право отозвано до запуска
- **THEN** Router не предлагает инструмент или отклоняет уже подготовленный запуск до создания дочерних чатов
- **AND** самостоятельный ответ и обычный handoff доступны

#### Scenario: Native capacity rejects one dispatch

- **WHEN** OWUI принял A и отклонил допустимое назначение B из-за фонового лимита
- **THEN** B получает явный отказ и автоматически не повторяется
- **AND** результат A сохраняется, а handoff, зависящий от обоих заданий, блокируется

### Requirement: Worker inputs and runtime remain isolated

Работник SHALL получать самодостаточное поручение, нужный для него контекст и выбранные доступные вложения. История работы, Skills, Tools и соединения SHALL быть раздельными для каждой задачи и пользователя. Родительский исполнитель SHALL оставаться Router до handoff.

#### Scenario: Concurrent workers use identical tool names

- **WHEN** A и B одновременно вызывают разные Tools с именем `lookup`
- **THEN** каждый callable получает своего пользователя и контекст своего чата
- **AND** результаты и служебная история не пересекаются, capabilities Router не меняются

#### Scenario: Worker asks for another readable skill

- **WHEN** A запрашивает чтение, чтение файла или поиск для Skill B вне набора A
- **THEN** содержимое не передаётся A, в том числе после продолжения вызова

#### Scenario: Relevant constraints precede the latest user message

- **WHEN** задача зависит от параметров, согласованных ранее в основном чате
- **THEN** Router передаёт нужные параметры в поручении или его контексте
- **AND** полная родительская история, чужие промпты и Tool exchanges не становятся историей дочернего чата

### Requirement: Results report complete and attributable outcomes

Подтверждение отправки SHALL связываться с исходным Tool call ID. Проверенный результат SHALL содержать агента, терминальный статус, полный доступный ответ, файлы, существующую ссылку и ошибку при её наличии. Приостановленный чат SHALL NOT считаться успехом. Служебные credentials и разрешения на запуск SHALL NOT публиковаться.

#### Scenario: One worker fails

- **WHEN** A завершился успешно, а B получил ошибку
- **THEN** Router сохраняет результат A и причину неполного исхода B

#### Scenario: Native call returns before a terminal message

- **WHEN** получен `dispatched`, а ответ ещё не завершён или ожидает подтверждения
- **THEN** Router учитывает задачу как незавершённую

### Requirement: Final handoff requires a successful group

Зависимый `lite_delegate` SHALL приниматься один раз после подтверждённого успеха всех назначений исходной группы. При неполном исходе или отклонённом дополнительном запуске handoff SHALL блокироваться, в том числе если отказ зарегистрирован штатным loop до входа в callable. Router SHALL сохранять возможность ответить сам.

#### Scenario: Presentation follows two successful forecasts

- **WHEN** A и B успешно завершили задания и Router выбрал доступного C
- **THEN** C запускается после обоих в том же основном чате
- **AND** дополнительный дочерний чат для финального handoff не создаётся

#### Scenario: One required forecast is missing

- **WHEN** B остаётся активным либо завершился ошибкой, отменой или отказом
- **THEN** попытка зависимого handoff отклоняется, а C не запускается на частичных данных

#### Scenario: Additional group is rejected after one success

- **WHEN** после успешной группы Router пытается запустить вторую для того же пользовательского запроса
- **THEN** второй запуск и зависимый handoff отклоняются, а результаты первой группы сохраняются

#### Scenario: Native dispatch rejects the additional assignment arguments

- **WHEN** штатный loop отклонил аргументы дополнительного вызова до входа в callable
- **THEN** последующий handoff блокируется по подтверждённому исходу
- **AND** отказ не переносится в новый пользовательский запрос

### Requirement: Downstream agents receive results as input data

Финальный агент SHALL получать исходное задание и полный подтверждённый пакет группы с авторами и доступными файлами. Пакет SHALL храниться вне окна N и суммаризации текущей задачи. Чужие Tool exchanges и Skill instructions SHALL NOT становиться историей исполнителя. Запрос SHALL проверяться по бюджету адресата.

#### Scenario: Presentation agent consumes forecasts

- **WHEN** после A и B выбран C
- **THEN** фактический контекст C содержит оба полных прогноза и их происхождение
- **AND** C располагает только своими Tools и Skills, а пересказ Router не требуется

#### Scenario: User or unrelated tool forges a result package

- **WHEN** текст похож на фоновый отчёт и содержит известный ID чата
- **THEN** текст не подтверждает выполнение и не разрешает handoff после неполной группы

#### Scenario: History limit is smaller than the group

- **WHEN** N меньше числа успешных назначений и Router передаёт задачу C
- **THEN** пакет C содержит все результаты независимо от плашек в представлении Router
- **AND** сводка не восстанавливает контекст работников или родительские полномочия

#### Scenario: Parallel results remain attached to real task calls

- **WHEN** Router после `delegate_task` отвечает сам или выполняет финальный `lite_delegate`
- **THEN** история сохраняет исходные подтверждения отправки и связанные штатные отчёты
- **AND** история финального handoff описывает работу C без приписывания ему чужих Tool-цепочек

### Requirement: Native tool approvals are preserved

Параллельная работа SHALL сохранять режим подтверждений OWUI для диспетчеризации и дочерних Tools. После Allow система SHALL восстанавливать актуальный разрешённый callable. Deny или отзыв доступа SHALL NOT приводить к исполнению. Переход в `full` вместо требуемого подтверждения SHALL быть запрещён.

#### Scenario: A private child tool pauses for approval

- **WHEN** пользователь с правом на модель открывает сохранённый дочерний чат и нажимает Allow для её приватного Tool
- **THEN** тот же подтверждённый вызов продолжается в этом дочернем чате по актуальной конфигурации
- **AND** при Deny инструмент не выполняется

#### Scenario: Current approval mode cannot be supported

- **WHEN** используемый режим платформы требует подтверждения, которое невозможно корректно возобновить
- **THEN** соответствующее действие останавливается с явной ошибкой, без перехода в `full`

### Requirement: A new user message starts a fresh router cycle

Новое реальное сообщение SHALL заново запускать Router с актуальным реестром. Фоновый отчёт SHALL относиться к исходному запуску и SHALL NOT становиться новым пользовательским поручением. Сохранённые результаты SHALL оставаться справочными данными с авторами и ссылками.

#### Scenario: User asks a general follow up

- **WHEN** пользователь отправляет новый вопрос в чат Router
- **THEN** Router может ответить, выбрать агента или начать допустимую новую группу
- **AND** поздний отчёт прежней группы не меняет разрешённых адресатов и не запускает C за новый запрос

### Requirement: Supported deployment remains self contained

Фоновая возможность SHALL работать на официальном OWUI 0.13.5 из двух самостоятельных Functions и одной служебной Workspace Model. Filter SHALL быть назначен служебной карточке. Отдельные Tool, Pipe Function работника, сервис, миграция БД, патч OWUI, Global Filter и ручная настройка агентов SHALL NOT требоваться.

#### Scenario: Exported functions run without the checkout

- **WHEN** оба установочных файла загружены в изолированный OWUI 0.13.5 и настроена служебная карточка с Filter
- **THEN** A и B выполняют настоящие Tools параллельно, а C получает оба результата
- **AND** импорт исходного пакета, интернет и ручная настройка Filter на моделях A/B не требуются

## REMOVED Requirements

### Requirement: Parallel execution waits for the whole group

**Reason**: Вызов возвращает подтверждение фоновой отправки. OWUI доставляет готовые отчёты отдельно.

**Migration**: Использовать связь подтверждения отправки с дочерним чатом и проверенные исходы при финальном handoff.

### Requirement: Cancellation and deadlines stop unfinished work

**Reason**: Родительский ответ и дочерние задачи имеют отдельные жизненные циклы OWUI.

**Migration**: Использовать Stop выбранного дочернего чата в Threads и штатные фоновые лимиты OWUI. Старый тайм-аут Lite не переносится.

### Requirement: Native child executions join the current parent turn

**Reason**: Фоновые отчёты возобновляют основной чат через штатную доставку OWUI.

**Migration**: Применить дельту после `upgrade-owui-0135-compatibility`. Новые запуски используют фоновые отчёты, а ранее записанные ответы остаются в сохранённой истории.
