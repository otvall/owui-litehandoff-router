# Spec Delta

## ADDED Requirements

### Requirement: Native Visualizations follow the active Workspace Model

Lite SHALL предоставлять встроенный `render_visualization` по штатной настройке Visualizations эффективной Workspace Model. Правило SHALL действовать для Router, агента после handoff и каждого параллельного работника. Рендерер SHALL оставаться необязательной возможностью.

#### Scenario: Only the selected agent enables native Visualizations

- **WHEN** Router передаёт задачу агенту A с включёнными Visualizations, а у Router и агента B настройка выключена
- **THEN** только A может создать новую встроенную визуализацию
- **AND** пользователь видит её в сообщении этого хода в основном чате с теми же правами доступа к чату

#### Scenario: Native Visualizations are switched off after a chart is saved

- **WHEN** администратор выключает Visualizations или использует существующую конфигурацию Inline Visualizer 2.2.3
- **THEN** новые встроенные вызовы больше не выдаются этой модели
- **AND** сохранённые виджеты читаются по существующим правилам доступа и настроенный Inline Visualizer остаётся доступен

### Requirement: Native charts render with the bundled browser runtime

В обычном интерактивном просмотре чат SHALL показывать штатное HTML/SVG-превью после поступления достаточных данных. После принятия корректного вызова локальная интерактивность SHALL работать с разрешением выполнения скриптов OWUI, включая встроенный Chart.js без CDN.

#### Scenario: A chart streams and becomes interactive

- **WHEN** модель постепенно передаёт корректное HTML/SVG, использующее `libraries: ["chartjs"]`
- **THEN** доступная часть показывается в превью до завершения вызова
- **AND** после принятия вызова график рисуется и элемент управления меняет его состояние без внешней загрузки и без включения iframe same-origin

#### Scenario: Invalid chart input is corrected within the native loop

- **WHEN** модель отправляет вызов с `new Chart(...)` без обязательного объявления Chart.js
- **THEN** пользователь не получает работающий виджет из отклонённого вызова
- **AND** штатная ошибка доступна модели, а следующий корректный вызов может отрисоваться в том же ходе

#### Scenario: A user opens a share preview or has scripts disabled

- **WHEN** режим просмотра OWUI скрывает виджеты или запрещает запуск их скриптов
- **THEN** Lite сохраняет это ограничение и продолжает показывать доступный текст ответа

### Requirement: Native visualizations persist in their originating execution

Встроенный виджет SHALL оставаться в том сообщении, где был создан. Для дочерних чатов действуют существующие ограничения доступа и принадлежности исполнения. Повторное открытие завершённого сообщения SHALL восстанавливать виджет из сохранённой истории.

#### Scenario: Two assignments finish with independent charts

- **WHEN** параллельная группа из двух разных агентов либо из двух заданий одной модели создаёт два графика
- **THEN** каждый график доступен в своём дочернем чате с правильными данными
- **AND** основной чат показывает ссылки и итог группы без встраивания виджетов работников

#### Scenario: Owner reloads a saved visualization

- **WHEN** владелец открывает сохранённый handoff или дочерний чат с визуализацией, в том числе в другой своей сессии
- **THEN** виджет отображается из истории без повторного запроса к модели или Tool
- **AND** чужой пользователь без доступа к чату виджет не получает
