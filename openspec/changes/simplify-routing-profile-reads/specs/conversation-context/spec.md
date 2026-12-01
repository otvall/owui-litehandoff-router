# Spec Delta

## MODIFIED Requirements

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
- **AND** агент и работник не получают их в собственном контексте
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

- **WHEN** агент или worker получает текущий вопрос или поручение после передачи
- **THEN** скрытый `list_available_skills` при наличии Skills содержит только собственный блок `available_skills`
- **AND** у Router один скрытый результат может содержать оба блока, а текущее чтение профиля следует за ним обычным Tool exchange
