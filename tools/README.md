Build the two independent Functions for Open WebUI 0.13.5 with
`python3 tools/build_functions.py`. See [acceptance results](../docs/acceptance.md)
for the cases checked on each release.

The optional routing Skill author has its own build:
`python3 tools/build_authoring_agent.py`. It produces a standalone Workspace
Tool and two ZIP packages; do not install its Python file as a Function.
See [setup and permissions](../docs/routing-author-agent.md) and
[build and test contracts](../docs/development.md#комплект-автора-routing-skills).

## Проверка миграции истории 0.13.3 → 0.13.5

С уже скачанными официальными образами `v0.13.3-slim` и `v0.13.5-slim` запустите
`sh tools/run_owui_migration_gate.sh`. Скрипт создаёт временную SQLite-базу с
обычным чатом, разветвлённым ответом, handoff, двумя дочерними чатами и файлом.
Затем он проверяет чтение восстановленной копии на 0.13.3 и запускает штатную
миграцию отдельной копии на 0.13.5. После миграции скрипт правит боковую
ветку, устанавливает обе Functions Lite и отправляет через API OWUI
запросы регенерации и следующего хода. Локальный синтетический провайдер
позволяет сверить, какую историю Router передал модели. Контейнеры изолированы
от внешней сети и используют только тестовые данные.

Для рабочего обновления остановите все серверы и воркеры. Сделайте
согласованную резервную копию базы и связанных данных, включая хранилище
вложений, ключ `WEBUI_SECRET_KEY`, настройки, Valves и экспорты Functions.
Сначала проверьте переход на копии. После миграции запускайте серверы и
воркеры на одной версии с согласованной парой экспортов. Для возврата
остановите 0.13.5, восстановите снимок и запускайте 0.13.3 с его экспортами.
[Порядок миграции в релизе OWUI](https://github.com/open-webui/open-webui/blob/v0.13.5/CHANGELOG.md#L139-L147)

## Selective terminal acceptance

The original OWUI 0.13.0 run used `owui-router-test`. Use only this disposable fixture setup. Copy `terminal_acceptance.py`,
`terminal_gate_provider.py`, `parallel_gate.py` and current `dist/` into
`/tmp/lhr-terminal-gate/`. The provider binds container loopback 8770 and also
provides a terminal-compatible backend: it actually executes subprocess shell
commands and reads their files. It is a disposable test backend, not a stock
Open Terminal installation. Only its `work/` files are removed by cleanup.

```sh
docker exec -e TERMINAL_DISPOSABLE=owui-router-test -e PYTHONPATH=/app/backend -w /app/backend owui-router-test python /tmp/lhr-terminal-gate/terminal_acceptance.py bootstrap
docker exec -d owui-router-test python /tmp/lhr-terminal-gate/terminal_gate_provider.py
docker exec -e TERMINAL_DISPOSABLE=owui-router-test -e PYTHONPATH=/app/backend -w /app/backend owui-router-test python /tmp/lhr-terminal-gate/terminal_acceptance.py install
docker exec -e TERMINAL_DISPOSABLE=owui-router-test -e PYTHONPATH=/app/backend -w /app/backend owui-router-test python /tmp/lhr-terminal-gate/terminal_acceptance.py check
docker exec -e TERMINAL_DISPOSABLE=owui-router-test -e PYTHONPATH=/app/backend -w /app/backend owui-router-test python /tmp/lhr-terminal-gate/terminal_acceptance.py controls
docker exec -e TERMINAL_DISPOSABLE=owui-router-test -e PYTHONPATH=/app/backend -w /app/backend owui-router-test python /tmp/lhr-terminal-gate/terminal_acceptance.py revocation
```

The gate installs separate `tgate` models and the two exports with only `AGENTS`
configured. Two actors have model access and no direct grants on the agents'
terminals, working Skills or ordinary Tool. A third fixture connection is
directly selectable and checks that parent selection does not override model
bindings. Private credentials and configuration snapshots stay in a mode-0600
state file inside the container. `check` records actual marker/file reads,
handoff, mixed/same-agent groups and concurrent users. `controls` covers a
disabled resource, Stop/deadline and late subprocess results. Browser inspection
uses the saved report chat IDs and does not require a terminal pane.

For the Inline Visualizer regression, also copy the pinned `tools/fixtures/`
directory beside the scripts and run the `visualizer` action. It verifies the
2.2.3 Tool/Skill checksums and attaches them only to the ordinary B fixture,
then checks a real saved child embed. Open the recorded child in the browser
and verify its SVG and toggle. The `revocation` action removes the fixture
owner's terminal grant temporarily, verifies no command is dispatched and
restores the connection in `finally`.

After collecting evidence and closing fixture browser sessions, restore shared
settings and delete only these fixture users/resources and their test files:

```sh
docker exec -e TERMINAL_DISPOSABLE=owui-router-test -e PYTHONPATH=/app/backend -w /app/backend owui-router-test python /tmp/lhr-terminal-gate/terminal_acceptance.py restore
docker exec -e TERMINAL_DISPOSABLE=owui-router-test -e PYTHONPATH=/app/backend -w /app/backend owui-router-test python /tmp/lhr-terminal-gate/terminal_acceptance.py cleanup
```

Stop the fixture provider process after cleanup. Keep sanitized evidence in the
repository; never copy the private state or admin token into it. A repeated
installation needs a fresh fixture directory after the previous cleanup.
No build-time downloads are performed.

## Inline Visualizer native/browser gate

The original run used disposable `owui-router-test`, OWUI **0.13.0**. Prepare its existing
OWUI dependencies and `fixtures/inline_visualizer/` before the offline run.
The manifest records upstream URLs, commits, versions and SHA-256; every asset
is checked before any HTTP request. A changed hash is rejected. The two current
exports are independent Functions; the checkout package is not installed.

```sh
python3 tools/visualizer_acceptance.py verify-assets
docker exec owui-router-test mkdir -p /tmp/lhr-visualizer-gate
docker cp tools/. owui-router-test:/tmp/lhr-visualizer-gate/
docker cp dist owui-router-test:/tmp/lhr-visualizer-gate/dist
docker exec -e VISUALIZER_DISPOSABLE=owui-router-test -e PYTHONPATH=/app/backend -w /app/backend owui-router-test python /tmp/lhr-visualizer-gate/visualizer_acceptance.py bootstrap
docker exec -d owui-router-test sh -c 'echo $$ > /tmp/lhr-visualizer-gate/provider.pid; exec python /tmp/lhr-visualizer-gate/visualizer_gate_provider.py > /tmp/lhr-visualizer-gate/provider.log 2>&1'
docker exec -e VISUALIZER_DISPOSABLE=owui-router-test -e PYTHONPATH=/app/backend -w /app/backend owui-router-test python /tmp/lhr-visualizer-gate/visualizer_acceptance.py install --version 2.2.3
```

Bootstrap signs a temporary session for the existing disposable admin, without
printing tokens. Credentials/settings stay in mode-0600 files inside that
directory. Install creates only `vg_*`/`vg-*` resources and three synthetic
users, snapshots shared provider/config and viewer settings, and enables the
declared iframe same-origin/scripts condition **only for the fixture viewer**.
The viewer receives model grants; the owner keeps private Tools/Skills. Router
and the simple worker have no Visualizer attachments. The audit Filter observes
connections/tickets. A measurement suffix calls the byte-identical upstream
implementation once and forwards native callbacks; it adds no renderer or RPC.

Sign in at `http://127.0.0.1:8765` as `lhr-visualizer-viewer@example.com` using
the password from private fixture state. Do not print session tokens or save
the password in the browser. Choose **Visualizer acceptance Router**. Submit
`VG_SINGLE: Create an interactive local SVG visualization with a button`.
Keep the main chat open until completion; do not open a child beforehand.

```sh
docker exec -e VISUALIZER_DISPOSABLE=owui-router-test owui-router-test python /tmp/lhr-visualizer-gate/visualizer_acceptance.py latest
docker exec -e VISUALIZER_DISPOSABLE=owui-router-test owui-router-test python /tmp/lhr-visualizer-gate/visualizer_acceptance.py verify
```

`verify --chat <main-id>` checks a specific saved run. Backend success stays
separate from rendering. In Sources → agent A → **Открыть выполнение**, check
SVG/unique marker, disappearance of loader, and Toggle (`STATE=0` → `STATE=1`,
blue → green). Capture AX/screenshot, reload using the browser's toolbar button
(OWUI may intercept Cmd+R as regeneration), and repeat. Compare provider
`/stats` and `tool-trace.jsonl` before/after viewing; counters must not grow.

For negative control install `--version 2.1.1` in the same fixture IDs (the
installer resets its incompatible `offline` Valve). Submit fresh
`VG_SINGLE NEGATIVE211` in the real browser, keep the main chat open and promptly
run `negative --chat <main-id>`. It confirms a real session pending on `execute`
for six seconds, then stops native tasks. Submit `VG_INSPECT_ONLY` and check the
audit record has zero tickets. Reinstall **2.2.3** afterwards. An invented
session ID is not a valid negative control.

For disconnection submit fresh `VG_DISCONNECT`, then navigate the original tab
to `about:blank` **without Stop**. The provider holds the Tool-call stream for
12 seconds so the real socket disconnects before language detection. Verify
the saved main ID afterwards, then open its child in a new session. A native
disconnected-caller error is distinct from browser acknowledgement.

Use `VG_PAIR` for A+B, `VG_REPEAT` for two A assignments, `VG_LIVE` for viewing
while generation after Tool is held. Before LIVE remove any old
`continue-generation` file, open its child, then release:

```sh
docker exec owui-router-test touch /tmp/lhr-visualizer-gate/continue-generation
```

The live hold is bounded to 120 seconds. `VG_DIRECT` checks ordinary handoff
with Visualizer in the main chat. Fragments use local SVG/JavaScript, no CDN,
fetch or images. Preserve local browser/backend transport during offline tests
and record browser network evidence separately.

For the existing pgate A+B→C/A+A→C fixtures prepared by the preceding sections,
repeat the ordinary group/handoff control. This refreshes only synthetic fixture
credentials and temporarily selects their local provider, restoring it in
`finally`:

```sh
docker exec -e VISUALIZER_DISPOSABLE=owui-router-test -e PYTHONPATH=/app/backend -w /app/backend owui-router-test python /tmp/lhr-visualizer-gate/visualizer_existing_control.py
```

After preserving screenshots/AX and signing out/closing test browser sessions,
run the process audit, export sanitized evidence, and restore:

```sh
docker exec -e VISUALIZER_DISPOSABLE=owui-router-test owui-router-test python /tmp/lhr-visualizer-gate/visualizer_acceptance.py audit
docker exec -e VISUALIZER_DISPOSABLE=owui-router-test owui-router-test python /tmp/lhr-visualizer-gate/visualizer_acceptance.py export-evidence
docker exec -e VISUALIZER_DISPOSABLE=owui-router-test owui-router-test python /tmp/lhr-visualizer-gate/visualizer_acceptance.py restore
docker exec -e VISUALIZER_DISPOSABLE=owui-router-test owui-router-test python /tmp/lhr-visualizer-gate/visualizer_acceptance.py cleanup
```

Copy `visualizer-evidence.json` out before cleanup. Restore returns shared
provider/config and the viewer's original UI fields, including resetting new
fields. It preserves children and production resources. The separate `cleanup`
action requires exported evidence, restore and an audit with zero viewer sockets
and tickets; it deletes only this gate's new models/functions/resources/users
and their fixture chats. It does not delete previous pgate installations.
Optional manual control reports are included when present; absent ones are
listed in `controls_not_recorded`, never converted to a passed result. Browser
observations/screenshots remain a separate record from backend verification.
Stop only the fixture provider via its saved PID after checking its command line.
Delete only named fixture resources/chats after exporting evidence. Actual
backend and browser results belong in `docs/acceptance.md`.

`acceptance_provider.py` is a deterministic provider, not an LLM evaluation.
`acceptance_server.py` adds a real local MCP Streamable HTTP endpoint and binds
only `127.0.0.1:8766`. Both use the libraries already installed with OWUI.

For the disposable Docker instance `owui-router-test`, copy these three scripts,
`acceptance_checks.py` and `dist/` into `/tmp/lhr-acceptance/`. Supply its temporary
admin session token in `/tmp/lhr-acceptance/admin-token` with mode 0600. Start
`acceptance_server.py` inside that container, then run:

```sh
docker exec owui-router-test python /tmp/lhr-acceptance/acceptance_setup.py setup
docker exec owui-router-test python /tmp/lhr-acceptance/acceptance_checks.py
docker exec owui-router-test python /tmp/lhr-acceptance/acceptance_setup.py snapshot
docker exec owui-router-test python /tmp/lhr-acceptance/acceptance_setup.py restore
```

Setup is restricted to the fixed LHR fixture names and configures the local
provider, two users/groups, models, Skills, Tools and MCP connections. It saves
the original provider/configuration and test credentials in private files in
that directory. Use only a disposable test instance. Checks drive real HTTP
requests and native saved-chat processing, including parallel users, new turns,
provider/context/resource errors and revocation between discovery and handoff.
They briefly replace a test Valve/grant and restore it in `finally`.
Setup removes the obsolete `lhr_delegate` fixture Tool and sets empty base Tool
Valves. Snapshot the old installation before setup when testing an upgrade;
snapshot/restore supports both versions, including the optional legacy Tool.
Checks verify the inline callable's actual result and an explicit `tools: []`
request, in addition to confirming that the separate delegate Tool is absent.

To repeat offline acceptance, disconnect the container from its Docker network,
run setup/checks, and reconnect it afterwards. The provider and MCP stay on
loopback inside the same container. No project source package is installed there.
See `docs/acceptance.md` for actual results and boundaries.

## Parallel native gate

Run only in the disposable `owui-router-test` with the preceding local MCP
server already running on 8766. Copy `parallel_gate.py`, `parallel_gate_pipe.py`,
`parallel_gate_filter.py`, `parallel_gate_provider.py` and the current `dist/`
directory into `/tmp/lhr-parallel-gate/`. The gate installs separate pgate
Functions/models; it does not replace the LHR installation. `setup` snapshots
the original provider/settings/connections to a mode-0600 private state file.
An existing temporary admin token can be supplied in `admin-token` (0600), or
`bootstrap` can mint a short-lived session for the existing disposable admin.

```sh
docker exec -e PYTHONPATH=/app/backend -w /app/backend owui-router-test python /tmp/lhr-parallel-gate/parallel_gate.py bootstrap
docker exec -d owui-router-test python /tmp/lhr-parallel-gate/parallel_gate_provider.py
docker exec owui-router-test python /tmp/lhr-parallel-gate/parallel_gate.py setup
docker exec owui-router-test python /tmp/lhr-parallel-gate/parallel_gate.py install
docker exec owui-router-test python /tmp/lhr-parallel-gate/parallel_gate.py run
docker exec owui-router-test python /tmp/lhr-parallel-gate/parallel_gate.py verify
docker exec owui-router-test python /tmp/lhr-parallel-gate/parallel_gate.py stop
docker exec owui-router-test python /tmp/lhr-parallel-gate/parallel_gate.py dispatch-stop
docker exec owui-router-test python /tmp/lhr-parallel-gate/parallel_gate.py timeout
docker exec owui-router-test python /tmp/lhr-parallel-gate/parallel_gate.py dispatch-timeout
docker exec owui-router-test python /tmp/lhr-parallel-gate/parallel_gate.py approvals
```

Provider binds container loopback only, emits deterministic streaming Tool calls
and checks prompts, temperatures and capabilities. `verify` checks the actual
saved output, downloads owner files, and measures overlapping local Tool intervals.
Stop/deadline checks inspect native task cleanup and MCP session completion.
These are integration fixtures, not production APIs or routing quality tests.

## Product parallel acceptance

Для нового изолированного контейнера 0.13.5 запустите
`sh tools/run_owui_parallel_gate.sh`. Чтобы выполнить тот же сценарий на
мигрированной базе, запустите `LHR_MIGRATION_PARALLEL=1 sh tools/run_owui_migration_gate.sh`.
Оба прогона используют два экспорта Functions, синтетические данные и
loopback-провайдер.

### Native Visualizations browser acceptance

Подготовьте официальный образ `ghcr.io/open-webui/open-webui:v0.13.5-slim`,
Node.js, Playwright и его Chromium. Укажите абсолютный путь к модулю
Playwright в `LHR_PLAYWRIGHT_MODULE`, если он установлен вне checkout.
Стенд использует временную БД, тестовые модели и публикует порты на loopback.

В первом терминале запустите:

```sh
python3 tools/build_functions.py
LHR_VISUAL_GATE_CONTAINER=owui-native-viz-test sh tools/run_owui_parallel_gate.sh
```

После сообщения `Native visualizer gate ready` выполните во втором терминале:

```sh
umask 077
container=owui-native-viz-test
run_dir=$(mktemp -d)
owui="http://$(docker port "$container" 8080/tcp)"
provider="http://$(docker port "$container" 8768/tcp)"
docker exec "$container" cat /tmp/lhr-parallel-gate/browser-accounts.json > "$run_dir/accounts.json"
node tools/native_visualizer_browser.cjs "$owui" "$provider" "$run_dir/accounts.json" "$run_dir/native.json"
docker exec "$container" python /tmp/lhr-parallel-gate/native_visualizer_gate.py inline
LHR_VIZ_INLINE=1 LHR_VIZ_NATIVE_EVIDENCE="$run_dir/native.json" \
    node tools/native_visualizer_browser.cjs "$owui" "$provider" "$run_dir/accounts.json" "$run_dir/inline.json"
docker exec "$container" touch /tmp/lhr-parallel-gate/browser.finished
```

Два JSON-отчёта останутся в `$run_dir`. Второй прогон выключает Visualizations
у B, открывает ранее сохранённый график B и проверяет Inline Visualizer 2.2.3
на той же карточке. Для полного повторного прогона используйте свежий контейнер.

### Historical synchronous transport

After the gate setup, copy `parallel_acceptance.py` to the same private directory
and copy the rollback exports from commit `8f905585` to
`/tmp/lhr-parallel-gate/dist` in the test container.
Use the current `parallel_gate_provider.py` (Router/A/B/C) on loopback 8768.
The product installer uploads the two exports directly, configures only AGENTS,
adds C's presentation fixture and two groups with different model grants.

```sh
docker exec owui-router-test python /tmp/lhr-parallel-gate/parallel_acceptance.py install
docker exec owui-router-test python /tmp/lhr-parallel-gate/parallel_acceptance.py check
docker exec owui-router-test python /tmp/lhr-parallel-gate/parallel_acceptance.py lifecycle
docker exec owui-router-test python /tmp/lhr-parallel-gate/parallel_acceptance.py controls
```

`check` verifies full A+B→C and A+A→C, native file downloads, denied foreign
access and a fresh Router follow-up. `lifecycle` creates and deletes disposable
chats to check Stop/deadline/native cascade. `controls` temporarily changes a
test Valve or required B resource, restores it in `finally`, and checks errors
and same-chat A→B→Router with parallel disabled. C's fixture reads both authorized
CSV files and creates an HTML presentation. Browser verification is recorded
separately in `docs/acceptance.md`.

## Tool labels browser acceptance

Соберите [дополнение](../docs/owui-tool-labels-addon.md) и текущие экспорты
(`python3 tools/build_functions.py`). Для контроля штатного образа:

```sh
LHR_LABELS_GATE_CONTAINER=lhr-labels-stock sh tools/run_owui_parallel_gate.sh
```

Для проверки дополнения:

```sh
LHR_LABELS_GATE_CONTAINER=lhr-labels-patched LHR_LABELS_GATE_IMAGE=owui-local:0.13.5-lhr-labels \
    sh tools/run_owui_parallel_gate.sh
```

После `Tool labels gate ready` выполните в другом терминале. Укажите
`container=lhr-labels-stock` и `mode=stock` для проверки штатного образа.
Для дополнения используйте `container=lhr-labels-patched` и `mode=patched`.

```sh
umask 077
container=lhr-labels-patched
mode=patched
run_dir=$(mktemp -d)
owui="http://$(docker port "$container" 8080/tcp)"
provider="http://$(docker port "$container" 8768/tcp)"
docker exec "$container" cat /tmp/lhr-parallel-gate/label-account.json > "$run_dir/account.json"
node tools/labels_browser.cjs "$owui" "$provider" "$run_dir/account.json" "$mode" "$run_dir/evidence.json"
```

Для дополнения повторно откройте сохранённый чат после изменения подписи:

```sh
docker exec "$container" python /tmp/lhr-parallel-gate/labels_gate.py rename
node tools/labels_browser.cjs "$owui" "$provider" "$run_dir/account.json" renamed "$run_dir/evidence.json"
```

Команда `docker exec "$container" touch /tmp/lhr-parallel-gate/browser.finished`
останавливает временный стенд. `LHR_PLAYWRIGHT_MODULE` задаёт абсолютный путь
к Playwright, если модуль установлен вне checkout.

## Model-bound private resources

`resource_access_gate.py` runs against a separate `.native-data/resource-access-gate`
database with non-admin owners and two execution users without resource grants.
It starts an ephemeral loopback MCP endpoint, checks all three private Skill
readers after native refresh, execution-user UserValves/OAuth/forwarded headers,
and missing-user-OAuth rejection. It needs permission to bind a loopback socket:

```sh
.venv/bin/python tools/resource_access_gate.py
```

For the existing disposable Docker fixture, copy `resource_acceptance.py` into
`/tmp/lhr-parallel-gate/`, current `acceptance_server.py` into `/tmp/lhr-acceptance/`,
and rebuild/copy both exports. Restart only the local acceptance MCP/provider
fixtures with the updated scripts before running:

```sh
docker exec -e PYTHONPATH=/app/backend -w /app/backend owui-router-test python /tmp/lhr-parallel-gate/resource_acceptance.py install
docker exec owui-router-test python /tmp/lhr-parallel-gate/resource_acceptance.py exports
docker exec owui-router-test python /tmp/lhr-parallel-gate/resource_acceptance.py check
docker exec owui-router-test python /tmp/lhr-parallel-gate/resource_acceptance.py lifecycle
docker exec owui-router-test python /tmp/lhr-parallel-gate/resource_acceptance.py controls
```

Install makes only the fixed pgate resources private, assigns a non-admin agent
owner, configures distinct UserValves and seeds synthetic per-user OAuth sessions
for the two loopback MCP connections. It preserves model grants for both groups.
Credentials, synthetic OAuth sessions and evidence stay in the disposable
container; no real external OAuth flow or authorization server is tested.
`check` verifies native private API denial before/after model execution,
A+B→C/A+A→C, same-chat reselection, own files, UserValves and execution-user MCP
identity. Browser evidence remains a separate acceptance record.

### Регрессия прежних product fixtures 0.13.0

`compatibility_regression.py` запускается только из
`/tmp/lhr-0123-compat-regression` с `ROUTER_COMPAT_DISPOSABLE=owui-router-test`.
Требует прежние подготовленные `/tmp/lhr-parallel-gate`, loopback 8766/8768,
два новых exports в своей `dist/` и временный mode-0600 `admin-token`.
Копию существующего fixture state и все snapshots хранит только внутри своего
каталога. Временно обновляет Functions, actor login и истёкшие synthetic MCP
OAuth sessions, проверяет A+B→C/A+A→C/files/fresh Router, затем в `finally`
восстанавливает точные Functions/Valves/provider и прежние encrypted OAuth rows.
Новые собственные parent chats и записанные OWUI file IDs удаляются native API.
Повторный `cleanup` допускает 404 только для уже удалённых собственных IDs.
Прежние модели/Tools/Skills/users и baseline services не удаляются.

```sh
docker exec -e PYTHONPATH=/app/backend -e ROUTER_COMPAT_DISPOSABLE=owui-router-test \
  owui-router-test python /tmp/lhr-0123-compat-regression/compatibility_regression.py
```

## Stock Open Terminal on 0.13.0

The `stock` terminal action reuses the installed tgate models and routes their
connections through a recording HTTP proxy to a real Open Terminal. Start a
separate disposable Open Terminal first, pin its image digest, and set
`OPEN_TERMINAL_API_KEY` to a disposable key. Do not mount production files or a
Docker socket. This run used Open Terminal 0.17.6, slim image digest
`sha256:379139c5e1860797b98362cf51c2d3c592a4764581f7c2ee41e02e381c5e96d3`.

After the regular `check`, `controls` and `revocation`, stop only the fixture
provider process. Restart `terminal_gate_provider.py` with
`TG_STOCK_TERMINAL_URL` pointing to the real backend and
`TG_STOCK_TERMINAL_KEY` containing its disposable key. Pass these as environment
variables, keeping keys out of reports. The provider still binds loopback 8770.
Run `terminal_acceptance.py stock`, followed by `controls` and `revocation`.
It records `stock-terminal-evidence.json` separately from the subprocess fixture.
`stock` changes only tgate connections; `restore` restores the original snapshot.
Do not run other fixtures that replace OpenAI configuration concurrently.

For the new disposable container `owui-router-0130-test`, replace the Docker
container name in the commands above; retain `TERMINAL_DISPOSABLE=owui-router-test`
as the fixture's fixed opt-in marker, and use `/tmp/lhr-terminal-gate` as before.
A fresh instance needs a disposable admin and a mode-0600 `admin-token` issued
by that instance. The old `bootstrap` is for the earlier prepared fixture owner;
it does not create an admin on a fresh instance.

The stock test uses absolute `/home/user/` paths, waits for asynchronous commands
with `get_process_status`, reads the unique file, and calls `display_file`.
Raw Open Terminal retains its shared runtime: the distinct A/C connection IDs
are not separate filesystems. The recording proxy forwards real requests and
results without replacing OpenAPI schemas, command execution or file reads.
Session/user headers are recorded without auth tokens. Stock bearer auth is
applied by the proxy; the separate native suite checks OWUI's bearer/session/
system-OAuth header contracts. Do not claim a real external OAuth flow from this gate.
For a text file, native `display_file` can return `displayed: false`; inspect
its saved metadata and `read_file` contents rather than claiming an inline preview.

OWUI release metadata is informational. Fixtures keep disposable-directory and
admin safeguards, but do not reject a server by version number. The dependency
pin in `requirements-native.txt` reproduces the tested environment only.

## Native context HTTP gate

Текущая пара Functions в режиме **Full** проверяется через локальный LiteLLM Proxy:

```sh
LHR_LITELLM_IMAGE=<локальный-образ-или-digest> sh tools/run_owui_litellm_gate.sh
```

Предварительно загрузите `pgvector/pgvector:0.8.7-pg17` или задайте
`LHR_PGVECTOR_IMAGE` с другим локальным образом совместимой версии.
Изолированные контейнеры используют локального провайдера и штатное
хранилище памяти OWUI через pgvector. Сценарий сверяет реальные запросы
провайдера и полный результат в истории. Маршрут LiteLLM использует
[pass-through](https://docs.litellm.ai/docs/proxy/pass_through), чтобы сохранить
явное поле `content: null` в запросе к провайдеру.

Для старых экспортов синхронного транспорта используйте отдельную команду
`LHR_LEGACY_CONTEXT_GATE=1 LHR_LEGACY_DIST=<каталог-старых-экспортов> sh tools/run_owui_parallel_gate.sh`.

### Историческая проверка на 0.13.3

`native_context_http.py` requires the existing isolated tgate fixtures in
`lhr-0133-checks-20261109`, current exports in `/tmp/lhr-terminal-gate/dist/`,
and the loopback terminal provider. It refuses other directories and requires
`NATIVE_CONTEXT_DISPOSABLE=lhr-0133-checks-20261109` plus
`TERMINAL_DISPOSABLE=owui-router-test`. Run from `/app/backend` with its PYTHONPATH.
It snapshots Functions/config, measures actual provider payloads, uses a
synthetic server memory reader, runs ten provenance/lifecycle scenarios and
terminal check/controls/revocation with the current exports, then restores the
reader, Functions and config. Raw tokens/payloads remain private in the fixture;
export only sanitized evidence. It is not a real LLM or embeddings evaluation.


### Single-assignment delegate_task

Текущий product gate использует четыре отдельных `delegate_task` одной генерации,
штатный конкурентный dispatch OWUI 0.13.3 и индивидуальные Tool outputs.
`parallel_acceptance.py install`, затем `run` и `check` проверяют экспортированный
комплект на изолированных fixtures; `lifecycle` и `controls` проверяют отмену и ошибки.
Старый `parallel_gate_pipe.py` — исторический самостоятельный batch-эксперимент,
он не проверяет текущий product-контракт и не должен использоваться как его приёмка.

## Релизная проверка Open WebUI 0.13.5

Загрузите официальный образ по digest и соберите согласованную пару Functions.

```sh
docker pull ghcr.io/open-webui/open-webui@sha256:f5c36d2d6c39fa6dac100ef6907d741b9571ab3d7be2368a06fa6fc13c35e25f
python3 tools/build_functions.py
PYTHONPATH=src python3 -m unittest discover -s tests -q
sh tools/run_native_matrix.sh
sh tools/run_owui_parallel_gate.sh
```

Контейнеры используют новую SQLite-базу и локального тестового провайдера.
HTTP runner печатает digest, установленную версию и SHA-256 обоих экспортов.
В режиме **Full** проверяются обычный ответ, передача с Tool-продолжением,
A+B и A+A, артефакты, Stop, текущие права и восстановление передачи.
Миграция 0.13.3 → 0.13.5 запускается отдельно через
`sh tools/run_owui_migration_gate.sh`.

### Браузерная проверка

Запустите `LHR_BACKGROUND_GATE_CONTAINER=lhr-stock-browser sh tools/run_owui_parallel_gate.sh`.
После сообщения о завершении четырёх заданий скопируйте
`/tmp/lhr-parallel-gate/background-browser.json` в закрытый локальный каталог.
Узнайте адрес через `docker port lhr-stock-browser 8080/tcp` и передайте его с
префиксом `http://` и путь к JSON в `node tools/parallel_background_browser.cjs`.
Если Playwright установлен отдельно, задайте `LHR_PLAYWRIGHT_MODULE` с путём
к нему. Сценарий открывает публичную карточку Router, Threads и сохранённый
дочерний график, перезагружает страницу и проверяет Stop основного и дочернего
исполнения. Чтобы завершить стенд, выполните
`docker exec lhr-stock-browser touch /tmp/lhr-parallel-gate/browser.finished`.

Для проверки исторических ссылок при замене пары задайте `LHR_LEGACY_DIST`
с каталогом предыдущих экспортов. Исторический сценарий подписей в заголовке
описан в [документации дополнения](../docs/owui-tool-labels-addon.md).

### Живой прогон GLM-5.3-Flash

Укажите путь к закрытому файлу с ключом Z.ai. Стенд использует свежий
контейнер OWUI и отправляет синтетические запросы в Z.ai Chat Completions.

```sh
LHR_ZAI_KEY_FILE=/path/to/private/zai-key sh tools/run_owui_parallel_gate.sh
```

Сценарий проверяет общий ответ, routing profile, same-chat handoff с Tool
и A+B → C. Локальный наблюдатель записывает ID вызовов, наличие явного
`content: null` и хеши размышлений. Последняя строка содержит параметры
подключения, счётчики запросов, число доступных файлов и результат
регенерации после контролируемого сбоя.
