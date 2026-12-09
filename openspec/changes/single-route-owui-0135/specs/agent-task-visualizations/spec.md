# Spec Delta

## MODIFIED Requirements

### Requirement: A supported visualizer belongs to the selected agent

Система SHALL исполнять Inline Visualizer Tool с согласованным Skill версии 2.2.3 как необязательный ресурс выбранной Workspace Model на поддерживаемом релизе OWUI.

#### Scenario: An allowed agent has the supported visualizer
- **WHEN** ход передан агенту с согласованными Tool/Skill 2.2.3, доступными владельцу модели
- **THEN** агент создаёт визуализацию в своём ответе с правами текущего пользователя на чат, а остальные модели получают только свои ресурсы

#### Scenario: The installation still uses the old tool
- **WHEN** администратор использует версию 2.1.1
- **THEN** инструкция указывает совместимую пару для обновления администратором

### Requirement: Visualization inspection preserves existing execution boundaries

Просмотр SHALL подчиняться штатным правам на чат и пользовательскому разрешению iframe same-origin. Скрытая модель, доступная пользователю, SHALL работать по тем же правилам.

#### Scenario: An unrelated user opens a copied execution link
- **WHEN** пользователь открывает ссылку на чат за пределами своих прав
- **THEN** OWUI отклоняет доступ к чату и визуализации

#### Scenario: The owner inspects a hidden agent
- **WHEN** пользователь открывает свой ответ от разрешённой скрытой модели
- **THEN** визуализация доступна с прежними правами на чат и iframe

### Requirement: Visualizer support works with the existing deployment

Поддерживаемая связка SHALL работать на штатной 0.13.5 с заранее установленными двумя Functions и согласованной парой Tool/Skill. Для контрольного HTML/SVG со встроенными ресурсами SHALL быть достаточно локальной установки.

#### Scenario: A prepared installation renders without external services
- **WHEN** выбранный агент создаёт контрольный SVG без внешних зависимостей
- **THEN** SVG открывается в основном чате автономно, остальные агенты работают со своими ресурсами

## REMOVED Requirements

### Requirement: Optional browser language detection cannot block the worker
**Reason**: Выполнение перенесено в основной чат.
**Migration**: Проверять ограниченное ожидание браузера при обычном handoff.

### Requirement: Visualization output is bound to its child execution
**Reason**: У хода один ответ в исходной ветке.
**Migration**: Привязывать embed к этому сообщению.

### Requirement: Opening a completed child displays the interactive visualization
**Reason**: Для новых визуализаций дочерний чат отсутствует.
**Migration**: Проверять отрисовку и интерактивность в основном чате.

### Requirement: Reopening a child preserves the saved visualization
**Reason**: Для новых визуализаций местом хранения служит сообщение основного чата.
**Migration**: Открывать сохранённый ответ штатным интерфейсом.

## ADDED Requirements

### Requirement: Visualizations survive reopening the routed reply

Агент SHALL сохранить визуализацию в выводе своего ответа в исходном чате. Она SHALL открываться и реагировать на взаимодействие в рамках штатных разрешений, включая повторное открытие в другой сессии того же пользователя.

#### Scenario: Interactive reply survives reload
- **WHEN** пользователь открывает чат во время генерации, дожидается SVG, меняет состояние элемента управления и повторно открывает завершённый ответ
- **THEN** тот же сохранённый SVG доступен и интерактивен, счётчики вызовов модели и инструмента при просмотре не растут

#### Scenario: Browser language detection is unavailable
- **WHEN** браузер отключён или не ответил на запрос определения языка
- **THEN** в локальном контрольном сценарии Tool завершает вызов за восемь секунд с языком по умолчанию, а готовый ответ доступен при следующем открытии чата
