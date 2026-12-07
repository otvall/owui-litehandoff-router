# Образ OWUI 0.13.5 с доработками дочерних чатов

Образ `owui-local:0.13.5-lhr-background` показывает имя фактического агента над ответом в дочернем чате Lite Router. Пользователь пишет новые сообщения в основной беседе. В **Status → Threads** доступны просмотр истории, подтверждения Tools и Stop.

## Сборка

На машине с Docker, Git и Node.js 22 запустите команды из корня репозитория Router. Для загрузки исходников и зависимостей требуется сеть.

```sh
router_repo="$PWD"
git clone --depth 1 --branch v0.13.5 https://github.com/open-webui/open-webui.git ../owui-background-upstream
cd ../owui-background-upstream
git apply "$router_repo/patches/owui-0.13.5-background-agent-author.patch"
git apply "$router_repo/patches/owui-0.13.5-background-chats-read-only.patch"
ONNXRUNTIME_NODE_INSTALL_CUDA=skip npm ci --force --ignore-scripts
npm run crypto:verify
npm run build
sh "$router_repo/tools/build_owui_background_image.sh" "$PWD"
```

Установочные Functions лежат в `dist/` репозитория Router. Их можно пересобрать командой `python3 tools/build_functions.py` из корня репозитория.

## Запуск

Для отдельной локальной установки используйте новый том данных:

```sh
docker run -d --name owui-background \
  -p 127.0.0.1:8080:8080 \
  -v owui-background:/app/backend/data \
  owui-local:0.13.5-lhr-background
```

Откройте `http://127.0.0.1:8080` и создайте первый аккаунт администратора. При обновлении существующей установки сохраните резервную копию данных, затем замените образ в конфигурации контейнера, сохранив текущие том и настройки.

## Настройка Router

1. В настройках администратора добавьте OpenAI-совместимое подключение. Для Z.ai укажите `https://api.z.ai/api/paas/v4`, свой API-ключ и `glm-5.3-flash`. Проверьте ответ модели в отдельном чате.
2. Импортируйте и активируйте две Functions из `dist/`: `lite_handoff_router.py` и `router_preparation.py`. В Valves Pipe задайте `orchestrator_model_id` по точному ID базовой LLM в OWUI, включая префикс провайдера, если он задан.
3. Создайте одну публичную Workspace Model Router на базе Pipe. Подключите к ней Router Preparation как обязательный Filter, установите [системный промпт Router](templates/router-system-prompt.md) и сохраните карточку. Рабочие Tools и Skills прикрепляйте к карточкам соответствующих агентов.
4. Импортируйте Skill с `agents.json` и отдельным Markdown-профилем каждого агента. Укажите его ID в `routing_skill_id` фильтра. Включите `subagents.enable` и задайте `max_parallel_tasks`, например `4`. Предоставьте пользователю доступ к Router, базовой модели и нужным агентам. [Подробная настройка профилей](setup.md#первый-агент-и-routing-skill)
5. Проверьте новый сохранённый чат Router в режиме **Full**. Попросите выполнить два независимых поручения и передать результаты итоговому агенту. В **Status → Threads** откройте дочерние чаты и сверьте имена над ответами. Для режима **Ask** проверьте отдельно чтение routing-профиля после **Allow**: на проверенном стенде OWUI 0.13.5 этот вызов вернул `Tool not found`.
