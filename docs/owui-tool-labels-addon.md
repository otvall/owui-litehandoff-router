# Подписи Tools и имя агента в Open WebUI 0.13.5

Две Functions загружаются из `dist/`. На официальном образе 0.13.5
они используют обычные карточки Tools и статус «Передача: …».
[Дополнение](../patches/owui-0.13.5-tool-labels.patch) добавляет сохранённые
подписи и снимок имени агента в заголовок конкретного ответа.

## Сборка образа

Из корня checkout сохраните абсолютный путь к патчу и подготовьте чистый тег
upstream. Используйте Node.js 22, как в сборке OWUI.

```sh
labels_patch="$PWD/patches/owui-0.13.5-tool-labels.patch"
git clone --depth 1 --branch v0.13.5 https://github.com/open-webui/open-webui.git owui-0.13.5
cd owui-0.13.5
git apply --check "$labels_patch"
git apply "$labels_patch"
ONNXRUNTIME_NODE_INSTALL_CUDA=skip npm ci --force --ignore-scripts
npm run crypto:verify
APP_BUILD_HASH="$(git rev-parse HEAD)" node --max-old-space-size=12288 node_modules/vite/bin/vite.js build
docker build -t owui-local:0.13.5-lhr-labels -f - . <<'DOCKER'
FROM ghcr.io/open-webui/open-webui:v0.13.5-slim
COPY build/_app/ /app/build/_app/
COPY build/index.html /app/build/index.html
COPY backend/open_webui/utils/middleware.py backend/open_webui/utils/tool_calling.py /app/backend/open_webui/utils/
DOCKER
```

Сборка накладывает фронтенд и два файла backend на официальный slim-образ
той же версии. Остальные ресурсы берутся из базового образа.

При штатном подтверждении Open WebUI заново разрешает вызов в отдельном
запросе. Tool, доступный только владельцу модели и зарегистрированный
внутри Pipe, может вернуться с ошибкой `Tool not found`. Снимок подписи
сохраняется вместе с этим результатом. Дополнение использует прежние права
доступа к Tools.

## Установка и откат

1. Пересоберите и импортируйте обе Functions по [инструкции установки](setup.md).
2. Укажите `owui-local:0.13.5-lhr-labels` в конфигурации контейнера и
   пересоздайте контейнер с прежним томом данных.
3. Добавьте поля в [метаданные нужных Tools](setup.md#подписи-tools-и-имя-агента-в-ответе).
   Новые вызовы сохранят текущие подписи. Старые сообщения без снимка продолжат
   показывать обычные карточки.

Для отката верните `ghcr.io/open-webui/open-webui:v0.13.5-slim` и пересоздайте
контейнер с тем же томом. Миграция базы не нужна. Выбранная модель чата и
штатный handoff продолжают работать. Если используется reverse proxy или
кэш браузера, перезагрузите вкладку после замены образа.

[Браузерная проверка](../tools/README.md#tool-labels-browser-acceptance)
