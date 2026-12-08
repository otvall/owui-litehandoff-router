# Spec Delta

## MODIFIED Requirements

### Requirement: Terminal access is an explicit optional agent binding

Система SHALL читать штатный выбор машины из `meta.machineId`, при его отсутствии из `meta.terminalId`, затем из `meta.lite_handoff.terminal_id`. Пустой штатный выбор SHALL отключать привязку без восстановления прежнего значения. Выключенная capability Terminal или отсутствие выбранной машины SHALL оставлять агента без терминальных Tools. Router SHALL использовать собственную привязку, а при явном выборе машины в своём чате SHALL проверять этот выбор по правам пользователя чата.

#### Scenario: Only selected agents have a terminal

- **WHEN** A привязан к машине T, а у B, C и Router нет своего выбора
- **THEN** только A получает терминальные Tools T

#### Scenario: Existing models have no new configuration

- **WHEN** установлен обновлённый комплект, но привязки ни у одного агента не заданы
- **THEN** существующие Tools, MCP и Skills продолжают работать без терминала

#### Scenario: Native terminal capability conflicts with a binding

- **WHEN** у A выбрана машина, но capability Terminal явно выключена
- **THEN** A запускается без терминальных Tools
- **AND** ранее подготовленные callable этого терминала больше не исполняются

#### Scenario: A model card still has the former field

- **WHEN** после обновления карточка содержит `meta.terminalId` или только `meta.lite_handoff.terminal_id` и Terminal разрешён
- **THEN** её существующая машина доступна при действующих правах без пересохранения карточки

#### Scenario: The editor clears a machine selection

- **WHEN** `meta.machineId` явно пуст, а в старом поле остался прежний ID
- **THEN** агент выполняется без терминальных Tools

#### Scenario: Router has its own chat selection

- **WHEN** Terminal у Router доступен и в чате выбрана серверная машина R, на которую у пользователя есть право
- **THEN** R доступна Router, в том числе когда у Router отсутствует Default Machine
- **AND** агент после handoff получает только свою допустимую привязку

### Requirement: Bound agents execute server terminal tools through the native loop

В Open WebUI 0.13.5 агент с допустимой привязкой SHALL выполнять серверные терминальные Tools и получать инструкции сервера в обычном handoff, параллельной работе и финальном handoff через штатный Tool loop. Продолжения SHALL сохранять привязку без накопления инструкций. Интерактивная панель пользователя и автоматическая загрузка Skills, AGENTS.md или CLAUDE.md с машины SHALL оставаться вне этой привязки.

#### Scenario: Handoff executes a command and reads its result

- **WHEN** A получает handoff и просит машину T создать тестовый файл, затем читает его
- **THEN** оба вызова выполняются на T
- **AND** последующая генерация A получает результаты и сохраняет свои настройки модели

#### Scenario: Mixed parallel group leads to a final agent

- **WHEN** A с терминалом и B без терминала выполняют задания, после чего выбран C с собственной привязкой
- **THEN** A использует терминальные Tools в дочернем чате, B использует свои ресурсы, а C получает свою привязку в основном чате
- **AND** дочернему агенту доступен терминал без открытой панели браузера

#### Scenario: Terminal file result survives native continuation

- **WHEN** агент выполняет команду создания файла, читает его и вызывает доступный `display_file`
- **THEN** прочитанное содержимое совпадает с созданным файлом, а сохранённый результат файла указывает на машину агента и контекст исполнения
- **AND** следующая генерация получает результат без повторного исполнения завершённой команды

#### Scenario: Terminal execution needs no browser terminal pane

- **WHEN** привязанный агент выполняет задание в основном или дочернем чате с закрытой интерактивной панелью
- **THEN** серверная команда исполняется и её результат доступен в сохранённом выполнении
- **AND** браузерный терминал и управление пользовательским shell недоступны агенту через эту привязку

### Requirement: Existing terminal session policy is preserved

Система SHALL применять штатную политику машины и фактическую область исполнителя. Несколько агентов SHALL иметь возможность выбрать одно подключение. Если штатный контекст машины несовместим с областью текущего агента, терминальная подготовка SHALL завершаться явной ошибкой до первого вызова. Различие chat IDs SHALL NOT считаться гарантией изоляции файловой системы.

#### Scenario: Parallel assignments use child chat context

- **WHEN** два задания A используют подключение с контекстом по chat ID
- **THEN** терминальные запросы используют разные фактические дочерние chat IDs
- **AND** обычный и финальный handoff используют контекст основного чата

#### Scenario: Connection uses a shared backend

- **WHEN** подключение настроено на общую среду
- **THEN** Router сохраняет эту политику без создания дополнительной среды и очистки файлов
- **AND** документация отдельно описывает область инструментов и общую файловую систему

#### Scenario: Native resolution selects the parent instance

- **WHEN** текущий вызов требует собственного контекста дочернего чата, а штатное разрешение машины подставляет родительский инстанс
- **THEN** вызывающий получает явную ошибку, если задание нельзя выполнить в своей разрешённой области
- **AND** команда в инстанс родителя не отправляется
