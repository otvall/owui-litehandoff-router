# Spec Delta

## MODIFIED Requirements

### Requirement: Aligned manifest and delegate schema

Манифест и схемы `agent_id` в `read_routing_profile`, `lite_delegate` и доступном `delegate_task` SHALL формироваться из одного персонального реестра. Видимая запись SHALL содержать точный Workspace Model ID, название модели с резервом на её ID и краткое описание соответствующего профиля. Соответствие между агентом и источником профиля SHALL разрешаться сервером.

#### Scenario: Skill id differs from agent id

- **WHEN** зарегистрировано `agent-a: route-agent-a` и агент доступен пользователю
- **THEN** манифест показывает `agent_id=agent-a`, название модели A и краткое описание routing Skill
- **AND** схемы предлагают `agent-a`, а `read_routing_profile(agent_id="agent-a")` возвращает инструкции отдельного Skill

#### Scenario: Two agents share one skill

- **WHEN** два разрешённых агента используют одну папку и имеют близкие названия
- **THEN** каждый виден отдельной записью со своим точным `agent_id` и описанием из реестра
- **AND** оба опознаются по ID, даже если названия совпадают

#### Scenario: No agent is currently available

- **WHEN** после проверок персональный реестр пуст
- **THEN** routing-каталог пуст и инструменты чтения профиля и передачи не предлагаются модели
- **AND** схема с пустым `enum` не отправляется провайдеру
- **AND** Router сохраняет возможность отвечать своими средствами
