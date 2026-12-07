# Spec Delta

## MODIFIED Requirements

### Requirement: Parallel delegation is an executable inline capability

Lite SHALL предоставлять один `delegate_task` через штатный Tool loop без отдельного Workspace Tool. Вызов SHALL создавать штатный дочерний чат на карточке родительского Router и исполнять поручение через подтверждённого фактического агента. Инструмент SHALL публиковаться только Router.

#### Scenario: Router attachments are empty

- **WHEN** Router Preparation назначен Router, параллельная работа разрешена, а Tools/Skills в карточке Router пусты
- **THEN** вызов `delegate_task` запускает задание штатным механизмом
- **AND** отдельный Workspace Tool и его ручное включение не требуются

#### Scenario: Configured tool collides with the reserved name

- **WHEN** базовый ресурс пытается предоставить другой Tool с именем `delegate_task`
- **THEN** подготовка возвращает ошибку настройки до запуска моделей

#### Scenario: Router replaces the native builtin

- **WHEN** OWUI подготовил штатный builtin `delegate_task` для Router
- **THEN** Router предоставляет один вызов с обязательным `agent_id` из персонального реестра
- **AND** OWUI открывает дочерний чат с ID родительского Router, а запрос к провайдеру использует выбранного агента с его актуальной конфигурацией

#### Scenario: Background preparation is unavailable

- **WHEN** недоступны обязательная подготовка дочернего запуска или связанные права
- **THEN** Router отклоняет фоновую отправку с явной причиной
- **AND** самостоятельный ответ и обычный handoff доступны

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

#### Scenario: An accessible image is attached to a message

- **WHEN** выбранное вложение — доступное пользователю изображение из исходной ветки
- **THEN** задание получает изображение в штатном формате OWUI
- **AND** отозванный, чужой или не выбранный файл не передаётся

### Requirement: Results report complete and attributable outcomes

Подтверждение отправки SHALL связываться с исходным Tool call ID. Проверенный результат SHALL содержать агента, терминальный статус, полный доступный ответ, файлы, существующую ссылку и ошибку при её наличии. Приостановленный чат SHALL NOT считаться успехом. Служебные credentials и разрешения на запуск SHALL NOT публиковаться.

#### Scenario: One worker fails

- **WHEN** A завершился успешно, а B получил ошибку
- **THEN** Router сохраняет результат A и причину неполного исхода B

#### Scenario: Native call returns before a terminal message

- **WHEN** получен `dispatched`, а ответ ещё не завершён или ожидает подтверждения
- **THEN** Router учитывает задачу как незавершённую

#### Scenario: A worker gets a new follow-up message

- **WHEN** пользователь уже продолжил дочерний чат новым сообщением
- **THEN** исходной группе засчитывается только подтверждённый результат исходного задания
- **AND** новый ответ не подменяет исходный пакет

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

#### Scenario: Delivery is interrupted or duplicated

- **WHEN** сбой происходит между готовностью пакета и принятием итогового handoff, либо отчёт доставлен повторно
- **THEN** незавершённое продолжение можно восстановить по исходному запуску
- **AND** уже принятый handoff не запускается повторно
- **AND** новый пользовательский ход или другая ветка не присваивают готовую группу

### Requirement: Downstream agents receive results as input data

Router при самостоятельном итоговом ответе и финальный агент при handoff SHALL получать исходное задание и полный подтверждённый пакет группы с авторами и доступными файлами. Пакет SHALL храниться вне окна N и суммаризации текущей задачи. Чужие Tool exchanges и Skill instructions SHALL NOT становиться историей исполнителя. Запрос SHALL проверяться по бюджету текущего исполнителя.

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

#### Scenario: Router writes the final answer itself

- **WHEN** группа завершилась успешно и Router отвечает без итогового handoff
- **THEN** Router получает полный проверенный пакет с авторами и доступными файлами независимо от длины нативного отчёта

### Requirement: Native tool approvals are preserved

Параллельная работа SHALL сохранять режим подтверждений OWUI для диспетчеризации и дочерних Tools. После Allow система SHALL восстанавливать актуальный разрешённый callable. Deny или отзыв доступа SHALL NOT приводить к исполнению. Переход в `full` вместо требуемого подтверждения SHALL быть запрещён.

#### Scenario: A private child tool pauses for approval

- **WHEN** пользователь с правом на модель открывает сохранённый дочерний чат и нажимает Allow для её приватного Tool
- **THEN** тот же подтверждённый вызов продолжается в этом дочернем чате по актуальной конфигурации
- **AND** при Deny инструмент не выполняется

#### Scenario: Current approval mode cannot be supported

- **WHEN** используемый режим платформы требует подтверждения, которое невозможно корректно возобновить
- **THEN** соответствующее действие останавливается с явной ошибкой, без перехода в `full`

#### Scenario: A batch waits for two sequential decisions

- **WHEN** два вызова одной группы требуют подтверждения и пользователь нажимает Allow последовательно
- **THEN** каждый подтверждённый Tool call ID запускает ровно один чат с привязкой к своему фактическому агенту
- **AND** если второй вызов отклонён или его доступ отозван, соответствующий чат не создаётся
- **AND** отсутствующая подтверждённая привязка вызывает явный отказ без запуска обычного Router

### Requirement: Supported deployment remains self contained

Фоновая возможность SHALL работать на официальном OWUI 0.13.5 из двух самостоятельных Functions и одной карточки Router с назначенным Filter. Отдельные Tool, Pipe Function работника, сервис, миграция БД, патч OWUI, Global Filter и ручная настройка агентов SHALL NOT требоваться.

#### Scenario: Exported functions run without the checkout

- **WHEN** оба установочных файла загружены в изолированный OWUI 0.13.5 и настроена одна карточка Router с Filter
- **THEN** A и B выполняют настоящие Tools параллельно, а C получает оба результата
- **AND** импорт исходного пакета, интернет и ручная настройка Filter на моделях A/B не требуются

#### Scenario: Existing deployment has legacy child chats

- **WHEN** пользователь обновляет установку, где уже есть дочерние чаты на прежней служебной модели
- **THEN** для новых назначений отдельная карточка и её параметры не требуются
- **AND** при сохранённой прежней карточке авторизованное старое задание можно возобновить по существующей привязке
