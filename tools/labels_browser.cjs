// Run against the disposable OWUI labels gate with Chromium and Playwright.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const { randomUUID } = require('node:crypto');
const { chromium } = require(process.env.LHR_PLAYWRIGHT_MODULE || 'playwright');

const [base, provider, accountPath, mode, evidencePath] = process.argv.slice(2);
const model = 'lhr-parallel';
const specialist = 'Hidden Labels Specialist';
const evidence = {};

async function api(endpoint, token, payload) {
    const response = await fetch(base + endpoint, {
        method: payload === undefined ? 'GET' : 'POST',
        headers: { Authorization: 'Bearer ' + (token || ''), 'Content-Type': 'application/json' },
        body: payload === undefined ? undefined : JSON.stringify(payload),
    });
    if (!response.ok) throw new Error(endpoint + ': ' + response.status + ' ' + await response.text());
    return response.json();
}

async function poll(probe, label) {
    const deadline = Date.now() + 25000;
    do {
        const result = await probe();
        if (result) return result;
        await new Promise(resolve => setTimeout(resolve, 150));
    } while (Date.now() < deadline);
    throw new Error(label);
}

async function start(page, token, content, { approval = 'full', selected = model } = {}) {
    const id = randomUUID();
    const userId = randomUUID();
    const run = await api('/api/chat/completions', token, {
        model: selected, stream: true, session_id: 'labels-' + id, id, parent_id: null,
        messages: [{ role: 'user', content }], background_tasks: {},
        params: { tool_approval_mode: approval },
        user_message: { id: userId, parentId: null, childrenIds: [id], role: 'user',
            content, models: [selected], timestamp: Math.floor(Date.now() / 1000) },
    });
    await page.goto(base + '/c/' + run.chat_id, { waitUntil: 'domcontentloaded' });
    return { id, chat: run.chat_id };
}

async function history(token, run) {
    const response = await api('/api/v1/chats/' + run.chat, token);
    return response.chat.history;
}

async function done(token, run) {
    return poll(async () => {
        const message = (await history(token, run)).messages[run.id];
        if (message?.error) throw new Error(JSON.stringify(message.error));
        return message?.done && message;
    }, 'Response did not finish');
}

function call(message, name) {
    const found = message.output.find(item => item.type === 'function_call' && item.name === name);
    assert(found, JSON.stringify(message.output));
    return found;
}

function heading(page, label) {
    return page.locator('#response-message-model-name').locator('xpath=../..')
        .getByText(label, { exact: true });
}

function visibleText(page, label, exact = true) {
    return page.getByText(label, { exact }).filter({ visible: true }).first();
}

async function launchHandoff(page, token, stock) {
    const run = await start(page, token, 'LABEL_HANDOFF');
    if (!stock) await visibleText(page, 'Передаю задачу агенту', false).waitFor();
    await fetch(provider + '/release-handoff', { method: 'POST' });
    const reply = await done(token, run);
    const delegate = call(reply, 'lite_delegate');
    assert.equal(reply.model, model);
    assert(!reply.selectedModelId);
    const status = reply.statusHistory.find(entry => entry.action === 'handoff');
    assert.equal(status.call_id, delegate.call_id);
    assert.equal(status.agent_name, specialist);
    await page.getByText('Specialist reply', { exact: true }).waitFor();
    if (stock) {
        assert(!delegate.display_labels);
        assert.equal(await heading(page, specialist).count(), 0);
        await page.getByText('Передача: ' + specialist, { exact: true }).waitFor();
    } else {
        assert.deepEqual(delegate.display_labels, { running: 'Передаю задачу агенту', completed: 'Задача передана агенту' });
        await visibleText(page, 'Задача передана агенту', false).waitFor();
        await heading(page, specialist).waitFor();
    }
    return run;
}

async function runStock(page, token) {
    await launchHandoff(page, token, true);
    const run = await start(page, token, 'LABEL_SUCCESS');
    const probe = call(await done(token, run), 'label_probe');
    assert.equal(probe.status, 'completed');
    assert(!probe.display_labels);
    await page.getByText(/View Result from label_probe/).filter({ visible: true }).first().waitFor();
    evidence.stockStatusAndToolCards = true;
}

async function runPatched(page, token) {
    const run = await launchHandoff(page, token, false);
    await page.reload();
    await heading(page, specialist).waitFor();
    await visibleText(page, 'Задача передана агенту', false).waitFor();
    evidence.handoffLiveAndPersisted = true;

    const isCompletion = request => request.method() === 'POST' && new URL(request.url()).pathname === '/api/chat/completions';
    const continuedRequest = page.waitForRequest(isCompletion);
    await page.getByRole('button', { name: 'Continue Response' }).click();
    const continued = (await continuedRequest).postDataJSON();
    assert.equal(continued.model, model);
    assert.equal(continued.assistant_message_id, run.id);
    await page.getByText(/Lite continuation reply/).first().waitFor();
    await heading(page, specialist).waitFor();

    const regeneratedRequest = page.waitForRequest(isCompletion);
    await page.locator('.regenerate-response-button:visible').last().click();
    assert.equal((await regeneratedRequest).postDataJSON().model, model);
    const regenerated = await poll(async () => {
        const chat = await history(token, run);
        const id = chat.currentId;
        return id !== run.id && chat.messages[id]?.done && chat.messages[id];
    }, 'Regenerated response did not finish');
    assert.equal(regenerated.statusHistory.find(entry => entry.action === 'handoff').call_id,
        call(regenerated, 'lite_delegate').call_id);
    await heading(page, specialist).waitFor();

    const nextRequest = page.waitForRequest(isCompletion);
    await page.locator('#chat-input[contenteditable="true"], #chat-input [contenteditable="true"]').first().fill('LABEL_NEXT');
    await page.locator('#send-message-button').click();
    assert.equal((await nextRequest).postDataJSON().model, model);
    await page.getByText('Direct Router reply', { exact: true }).waitFor();
    assert.equal(await heading(page, specialist).count(), 1);
    evidence.nextTurnRegenerateAndContinue = true;

    const nativeRun = await start(page, token, 'LABEL_NATIVE', { selected: 'native-labels-router' });
    const nativeReply = await done(token, nativeRun);
    assert.equal(nativeReply.selectedModelId, 'native-labels-route');
    await heading(page, 'Native Route Worker').waitFor();
    evidence.nativeRouterHeading = true;

    const ask = await start(page, token, 'LABEL_ASK', { approval: 'ask' });
    const pending = await poll(async () => {
        const message = (await history(token, ask)).messages[ask.id];
        return message?.output?.find(item => item.name === 'view_skill' && item.status === 'pending');
    }, 'Native approval was not shown');
    assert.equal(pending.display_labels.name, 'Читаю скилл');
    await page.getByText('Allow Читаю скилл?', { exact: true }).waitFor();
    await page.getByRole('button', { name: 'Allow', exact: true }).click();
    const approved = call(await done(token, ask), 'view_skill');
    assert.equal(approved.call_id, pending.call_id);
    assert.deepEqual(approved.display_labels, pending.display_labels);
    assert.equal(approved.status, 'completed');
    await visibleText(page, 'Читаю скилл').waitFor();
    evidence.nativeApprovalAndStableCallId = true;

    const error = await start(page, token, 'LABEL_ERROR');
    const failed = call(await done(token, error), 'label_probe');
    assert.equal(failed.status, 'failed');
    await visibleText(page, '<b>Fixture tool</b>').waitFor();
    assert.equal(await visibleText(page, 'Checked fixture').count(), 0);
    evidence.failedLabelIsPlainText = true;

    const stop = await start(page, token, 'LABEL_STOP');
    await visibleText(page, 'Checking fixture').waitFor();
    await page.getByRole('button', { name: 'Stop', exact: true }).click();
    const stopped = await done(token, stop);
    const stoppedCall = call(stopped, 'label_probe');
    assert.equal(stoppedCall.status, 'incomplete');
    assert(!stopped.output.some(item => item.type === 'function_call_output'
        && item.call_id === stoppedCall.call_id && item.status === 'completed'));
    assert.equal(await visibleText(page, 'Checked fixture').count(), 0);
    evidence.stopNeverDisplaysCompletedLabel = true;

    const completed = await start(page, token, 'LABEL_SUCCESS');
    const probe = call(await done(token, completed), 'label_probe');
    assert.equal(probe.status, 'completed');
    await visibleText(page, 'Checked fixture').waitFor();
    evidence.completedChat = completed;
}

async function verifyRenamed(page, token) {
    const previous = JSON.parse(fs.readFileSync(evidencePath));
    await page.goto(base + '/c/' + previous.completedChat.chat);
    await visibleText(page, 'Checked fixture').waitFor();
    const next = await start(page, token, 'LABEL_SUCCESS');
    const probe = call(await done(token, next), 'label_probe');
    assert.equal(probe.display_labels.completed, 'Updated fixture label');
    await visibleText(page, 'Updated fixture label').waitFor();
    Object.assign(evidence, previous, { oldAndNewLabelsAfterRename: true });
}

(async () => {
    const account = JSON.parse(fs.readFileSync(accountPath));
    const { token } = await api('/api/v1/auths/signin', null, account);
    const settings = await api('/api/v1/users/user/settings', token) || {};
    await api('/api/v1/users/user/settings/update', token, { ...settings, ui: { ...settings.ui,
        regenerateMenu: false, title: { auto: false }, followUpGeneration: false, tagsGeneration: false } });
    const browser = await chromium.launch({ executablePath: process.env.LHR_CHROMIUM_PATH || undefined });
    try {
        const context = await browser.newContext({ serviceWorkers: 'block' });
        await context.route('**/*', route => new URL(route.request().url()).origin === base ? route.continue() : route.abort());
        await context.addInitScript(({ origin, token }) => {
            if (location.origin === origin) localStorage.setItem('token', token);
        }, { origin: base, token });
        const page = await context.newPage();
        try {
            if (mode === 'stock') await runStock(page, token);
            else if (mode === 'renamed') await verifyRenamed(page, token);
            else await runPatched(page, token);
            fs.writeFileSync(evidencePath, JSON.stringify(evidence, null, 2) + '\n');
        } catch (error) {
            if (process.env.LHR_LABELS_DEBUG_DIR) {
                await page.screenshot({ path: process.env.LHR_LABELS_DEBUG_DIR + '/labels.png' });
                fs.writeFileSync(process.env.LHR_LABELS_DEBUG_DIR + '/labels.html', await page.content());
            }
            throw error;
        }
    } finally {
        await browser.close();
    }
})().catch(error => { console.error(error); process.exitCode = 1; });
