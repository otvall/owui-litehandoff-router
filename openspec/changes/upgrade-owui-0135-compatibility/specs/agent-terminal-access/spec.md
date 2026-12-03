# Spec Delta

## MODIFIED Requirements

### Requirement: Terminal access is an explicit optional agent binding

Система SHALL читать привязку Machine из `meta.machineId` модели, затем прежние `meta.terminalId` и `meta.lite_handoff.terminal_id` при отсутствии более нового поля. Пустой штатный выбор SHALL отключать привязку. При отключённом capability Terminal терминал через штатную привязку SHALL быть выключен. Без привязки и у публичного Router терминал SHALL отсутствовать.

#### Scenario: Only selected agents have a terminal

- **WHEN** A привязан к терминалу T, а B и C не имеют привязки
- **THEN** A получает терминальные Tools T, а B, C и Router их не получают
- **AND** настройка терминала для B и C не требуется

#### Scenario: Existing models have no new configuration

- **WHEN** установлен обновлённый комплект, но привязки ни у одного агента не заданы
- **THEN** их существующие Tools, MCP и Skills продолжают работать без терминала

#### Scenario: Native terminal capability conflicts with a binding

- **WHEN** у A выбран штатный Machine или прежний штатный Default terminal, но capability Terminal явно выключен
- **THEN** A запускается без терминальных Tools
- **AND** ранее подготовленные callable этого терминала больше не исполняются

#### Scenario: New and old model settings overlap

- **WHEN** у модели сохранён прежний терминал, а администратор выбирает для неё Machine M
- **THEN** используется M
- **AND** после очистки штатного поля прежнее подключение не восстанавливается

#### Scenario: Upgraded model still has a legacy binding

- **WHEN** штатное новое поле отсутствует, а прежняя привязка указывает на доступное перенесённое подключение
- **THEN** агент использует это подключение
- **AND** если осталась только конфликтующая legacy-настройка `meta.lite_handoff.terminal_id` при выключенном capability Terminal, подготовка возвращает ошибку конфигурации
