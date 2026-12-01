# Spec Delta

## MODIFIED Requirements

### Requirement: Routing is part of normal inference

Router SHALL принимать решение в обычном цикле ответа, используя переписку, свои базовые Tools, персональный каталог и актуальные routing-профили. Система SHALL NOT запускать отдельный LLM-классификатор перед каждым сообщением.

#### Scenario: General question needs no specialist

- **WHEN** задачу можно решить средствами Router и подходящая передача не требуется
- **THEN** Router отвечает самостоятельно
- **AND** система не создаёт отдельный запрос к классификатору или агенту

#### Scenario: Router consults a routing skill

- **WHEN** описание профиля подходит к задаче и полные инструкции ещё не загружены
- **THEN** системный промпт требует прочитать профиль через `read_routing_profile` в обычной Tool-цепочке
- **AND** передача выполняется настоящим вызовом `lite_delegate` с тем же точным `agent_id`

### Requirement: Mandatory routing skill reading instructions

Системный промпт Router SHALL требовать успешное чтение полного профиля адресата через `read_routing_profile(agent_id=...)` в текущем запросе перед `lite_delegate` и каждым назначением `delegate_task`. Промпт SHALL запрещать передачу при ошибке чтения и повторное чтение уже прочитанного в текущем запросе профиля без необходимости.

#### Scenario: Router relies on a catalog description or past reading

- **WHEN** профиль кандидата ещё не был успешно прочитан в текущем запросе
- **THEN** промпт требует вызвать `read_routing_profile` и применить полный текст с условиями, ограничениями и примерами
- **AND** описание каталога, общий обзор папки или чтение в прошлом ходе не отменяют это требование

#### Scenario: Reading fails

- **WHEN** источник профиля недоступен либо чтение завершилось ошибкой
- **THEN** промпт требует сообщить об ограничении и воздержаться от передачи этому агенту

#### Scenario: Router consults a profile in the shared skill

- **WHEN** выбранный агент зарегистрирован в общей routing-папке
- **THEN** промпт требует вызвать `read_routing_profile` с `agent_id` из записи и дочитать выбранный профиль
- **AND** просмотр обзора, поиск или чтение профиля другого агента не заменяют эту загрузку

#### Scenario: Selected profile requires more than one page

- **WHEN** чтение вернуло `next_offset` для выбранного агента
- **THEN** промпт требует продолжить с тем же `agent_id` и этим смещением до `next_offset=null`
- **AND** прочитанный профиль можно использовать повторно в том же запросе без нового чтения

#### Scenario: Router compares candidates for a parallel assignment

- **WHEN** по кратким описаниям подходят несколько кандидатов
- **THEN** промпт разрешает прочитать их профили, применить условия выбора и использовать для каждого назначения точный `agent_id` выбранной записи
