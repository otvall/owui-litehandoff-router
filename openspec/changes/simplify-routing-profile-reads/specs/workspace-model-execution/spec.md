# Spec Delta

## MODIFIED Requirements

### Requirement: Skill reads enforce the configured scope

Чтение через `view_skill`, `read_skill_file` и `grep_skill_files` SHALL проверять принадлежность рабочего Skill текущему набору перед штатной проверкой прав OWUI. Для Router эти операции SHALL NOT раскрывать общий routing Skill или отдельные routing Skills из выбранного реестра. Проверки SHALL действовать при реальном исполнении, включая штатное обновление callable и продолжения.

#### Scenario: Model requests another readable skill by known id

- **WHEN** A вызывает любую операцию чтения для доступного пользователю Skill B, не входящего в набор A
- **THEN** операция возвращает ошибку ограничения модели
- **AND** содержимое B не передаётся A

#### Scenario: Skill file is read after callable refresh

- **WHEN** OWUI обновляет вызываемую функцию между `view_skill` и чтением файла
- **THEN** проверка допустимого рабочего Skill сохраняется
- **AND** разрешённый Skill читается со штатными ограничениями файлов и страниц

#### Scenario: Router tries to read its routing folder with an ordinary reader

- **WHEN** Router передаёт общий routing Skill ID либо ID отдельного профиля из выбранного источника в штатный читатель
- **THEN** читатель отклоняет вызов без выдачи обзора, файла, результатов поиска или сведений о других профилях
- **AND** явный выбор routing Skill в чате не добавляет его в обычный каталог Router

#### Scenario: Router tries to access a profile outside its catalog

- **WHEN** Router использует неизвестный или закрытый `agent_id`, пытается передать произвольный путь либо выполнить поиск по общей routing-папке
- **THEN** чтение ограничивается разрешённой записью из персонального реестра, а недопустимый обход отклоняется без раскрытия файлов или метаданных
- **AND** сервер повторно проверяет права перед каждой страницей

#### Scenario: Another input refers to the shared skill

- **WHEN** общий Skill появляется в пользовательском выборе, упоминании, обычных attachments Router или агента либо базовом списке
- **THEN** общий Skill остаётся маршрутизационным источником с серверной областью доступа
- **AND** агент не получает его каталог или инструкции от такого упоминания либо при передаче

## ADDED Requirements

### Requirement: Router reads one selected routing profile by agent id

При включённой маршрутизации и непустом персональном реестре `read_routing_profile` SHALL быть встроенным Tool Router. Вызов SHALL принимать точный `agent_id` и необязательное неотрицательное целое `offset` с умолчанием 0. Успешный результат SHALL содержать только `agent_id`, страницу `content` и `next_offset`.

#### Scenario: Router reads a shared or separate profile

- **WHEN** Router вызывает читатель с допустимым `agent_id`
- **THEN** общий источник возвращает выбранный профиль из версии, сформировавшей реестр
- **AND** источник `AGENTS` возвращает `SKILL.md` соответствующего отдельного Skill из одного снимка в течение текущего запроса
- **AND** страница ограничивается лимитом чтения OWUI, а `next_offset` равен следующему смещению в символах либо `null` в конце

#### Scenario: Agent id or pagination argument is invalid

- **WHEN** модель передаёт неизвестный ID, Skill ID вместо `agent_id`, путь вместо обязательного `agent_id` или некорректное смещение
- **THEN** читатель возвращает понятную ошибку без текста профиля, списка файлов и служебных путей
- **AND** дополнительные поля, исключённые штатной обработкой OWUI или дошедшие до callable, не влияют на выбор профиля и объём страницы

#### Scenario: Access changes between two pages

- **WHEN** пользователь утратил доступ к модели либо routing Skill стал недоступен владельцу Router до чтения следующей страницы
- **THEN** продолжение завершается доступной модели ошибкой без выдачи содержимого или переключения на другой профиль
- **AND** проверка выполняется и после штатного обновления callable

#### Scenario: Destination model or filter attempts to publish the reader

- **WHEN** Router передаёт ход агенту или запускает worker
- **THEN** новый читатель не передаётся адресату, а подмена его зарезервированного имени фильтром или прикреплённым Tool отклоняется
