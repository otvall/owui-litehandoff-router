# Проверка одиночного маршрута

Соберите обе Functions и пакеты помощника из корня репозитория.

```sh
python3 tools/build_functions.py
python3 tools/build_authoring_agent.py
python3 tools/build_review_skill.py
PYTHONPATH=src .venv/bin/python -m unittest discover -s tests -q
.venv/bin/python tools/run_native_tests.py
python3 tools/visualizer_acceptance.py verify-assets
```

Native runner требует Open WebUI 0.14.0 и создаёт отдельную тестовую БД. Для отдельной проверки model-bound ACL и MCP есть `resource_access_gate.py`.

## HTTP и терминал

В одноразовый контейнер OWUI 0.14.0 скопируйте `acceptance_http.py`, `single_route_provider.py`, `single_route_terminal_http.py` и каталог `dist` в `/tmp/lhr-terminal-gate`. Поместите токен администратора этой тестовой БД в файл `admin-token` с режимом 0600. Запустите сценарный провайдер внутри контейнера через `python -m uvicorn single_route_provider:app --host 127.0.0.1 --port 8770`. Штатный backend Open Terminal должен быть доступен контейнеру по адресу из `LHR_TERMINAL_URL`.

В каталоге стенда задайте `LHR_DISPOSABLE_INSTANCE=lhr-single-route-0140-test`, `LHR_TERMINAL_URL` и `LHR_TERMINAL_KEY`. Для уже установленной managed Machine задайте `LHR_MACHINE_ID` и `LHR_DISPOSABLE_INSTANCE=lhr-single-route-managed-0140`. Установка создаёт тестовые модели и меняет настройки провайдеров на этом стенде.

```sh
python single_route_terminal_http.py setup
python single_route_terminal_http.py direct
python single_route_terminal_http.py handoff
python single_route_terminal_http.py approval
```

Для шаблона укажите его ID в `LHR_MACHINE_ID`. Пустой `LHR_CHAT_MACHINE_ID` оставляет выбор машине модели. Команда `followup <chat_id>` продолжает существующую ветку. Команды `direct`, `handoff`, `approval`, `reject-route`, `reject-command` и `stop` создают сохранённый чат. При передаче проверяются один вызов команды, чтение уникального маркера, отображение файла, финальный ответ агента и пустой список дочерних чатов. Сценарий `chain` проводит два назначения с одобрением. `stop-pending` проверяет Stop до исполнения и запоздалый resolve, `cli-files` загружает контрольное вложение и сверяет вывод `owui files list`. Для обычного пользователя задайте `LHR_ACTOR=user` и запишите его токен в `actor-token`. Второй пользователь использует `LHR_ACTOR=second-user` и `second-actor-token`. Сценарий `migrated-handoff <chat_id>` выполняет команду в существующей ветке после миграции. Счётчик `/fixture/counts` локального провайдера позволяет сверить число запросов до и после перезагрузки. Для повторной установки экспортов на тот же стенд используйте `update-exports`.

Для визуализации скопируйте также `visualizer_acceptance.py` и `fixtures/`. На managed-стенде запустите `python visualizer_acceptance.py install`, затем `python single_route_terminal_http.py visualizer`. В тестовом контейнере Chromium с Selenium и ChromeDriver откройте сохранённый результат через `python3 visualizer_browser.py <chat_id>`. Скрипт использует loopback OWUI и токен этой БД в `/tmp/lhr-browser-token`. Активы и контрольные суммы записаны в `fixtures/inline_visualizer/manifest.json`.

Идентификаторы фактически проверенных чатов и ограничения указаны в [отчёте](../docs/owui-0140-acceptance.md).

Для HTTP-стенда используйте Open Terminal 0.19.0, образ `ghcr.io/open-webui/open-terminal@sha256:7573ee1240e3d175b768beeb5d93cd9448e55a3533739a3f12777d32e7b23fd3`. При настройке managed local/SSH укажите точную версию пакета `0.19.0` в параметрах bootstrap.
