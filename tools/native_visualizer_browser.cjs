// Run against the disposable native visualizer gate with Playwright/Chromium.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const { randomUUID } = require('node:crypto');
const path = require('node:path');
const { chromium } = require(process.env.LHR_PLAYWRIGHT_MODULE || 'playwright');

const [base, provider, fixtureFile, evidenceFile] = process.argv.slice(2);
const credentials = JSON.parse(fs.readFileSync(fixtureFile));
const model = 'lhr-parallel';
const evidence = {};

async function api(endpoint, token, data) {
    const response = await fetch(base + endpoint, {
        method: data === undefined ? 'GET' : 'POST',
        headers: { Authorization: `Bearer ${token || ''}`, 'Content-Type': 'application/json' },
        body: data === undefined ? undefined : JSON.stringify(data),
    });
    if (!response.ok) throw new Error(`${endpoint}: ${response.status} ${await response.text()}`);
    return response.json();
}

async function poll(probe, message) {
    const deadline = Date.now() + 25000;
    do {
        const value = await probe();
        if (value) return value;
        await new Promise(resolve => setTimeout(resolve, 150));
    } while (Date.now() < deadline);
    throw new Error(message);
}

async function setSandbox(token, allowScripts, allowSameOrigin = false) {
    const settings = await api('/api/v1/users/user/settings', token) || {};
    await api('/api/v1/users/user/settings/update', token, {
        ...settings,
        ui: { ...settings.ui, iframeSandboxAllowScripts: allowScripts,
            iframeSandboxAllowSameOrigin: allowSameOrigin, title: { auto: false },
            followUpGeneration: false, tagsGeneration: false },
    });
}

async function session(browser, name) {
    const { token } = await api('/api/v1/auths/signin', null, credentials[name]);
    const context = await browser.newContext({ serviceWorkers: 'block' });
    const blocked = new Set();
    await context.route('**/*', route => {
        const url = new URL(route.request().url());
        if (url.origin === base) return route.continue();
        blocked.add(url.hostname);
        return route.abort();
    });
    await context.addInitScript(({ origin, token }) => {
        if (location.origin === origin) localStorage.setItem('token', token);
    }, { origin: base, token });
    return { context, token, blocked };
}

async function start(token, question, page) {
    const id = randomUUID();
    const userId = randomUUID();
    const task = await api('/api/chat/completions', token, {
        model, stream: true, session_id: 'viz-' + id, id, parent_id: null,
        messages: [{ role: 'user', content: question }], background_tasks: {},
        params: { tool_approval_mode: 'full' },
        user_message: { id: userId, parentId: null, childrenIds: [id],
            role: 'user', content: question, models: [model], timestamp: Math.floor(Date.now() / 1000) },
    });
    if (page) await page.goto(base + '/c/' + task.chat_id, { waitUntil: 'domcontentloaded' });
    return { chat: task.chat_id, message: id };
}

async function saved(token, run) {
    return poll(async () => {
        const row = await api('/api/v1/chats/' + run.chat, token);
        const message = row.chat.history.messages[run.message];
        assert(!message?.error, JSON.stringify(message?.error));
        return message?.done && message;
    }, 'The response did not finish');
}

async function frameWith(page, selector, ready = async () => true) {
    return poll(async () => {
        for (const frame of page.frames()) {
            if (frame === page.mainFrame()) continue;
            if (await frame.locator(selector).count().catch(() => 0) && await ready(frame).catch(() => false)) return frame;
        }
    }, 'Could not find iframe content ' + selector);
}

async function chart(page, marker) {
    const frame = await frameWith(page, `[data-chart-case="${marker}"]`,
        frame => frame.locator('#chart-state').filter({ hasText: 'Drawn' }).count());
    assert(await frame.locator('canvas').evaluate(canvas =>
        canvas.width > 0 && canvas.getContext('2d').getImageData(0, 0, canvas.width, canvas.height)
            .data.some((value, index) => index % 4 === 3 && value > 0)));
    const element = await frame.frameElement();
    assert(!(await element.getAttribute('sandbox')).split(' ').includes('allow-same-origin'));
    await frame.getByRole('button', { name: 'Advance chart' }).click();
    await frame.getByText('Updated', { exact: true }).waitFor();
    return frame;
}

async function runNative(browser) {
    const owner = await session(browser, 'user');
    await setSandbox(owner.token, true);
    const page = await owner.context.newPage();
    const direct = await start(owner.token, 'VIZ_ROUTER', page);
    await page.getByText('VIZ_ROUTER', { exact: true }).first().waitFor();
    await fetch(provider + '/release/begin', { method: 'POST' });
    const preview = await frameWith(page, '[data-preview="VIZ_ROUTER"]');
    assert.equal(await preview.locator('canvas').count(), 0);
    const inFlight = await api('/api/v1/chats/' + direct.chat, owner.token);
    assert(!inFlight.chat.history.messages[direct.message].done);
    await fetch(provider + '/release/finish', { method: 'POST' });
    await saved(owner.token, direct);
    await chart(page, 'VIZ_ROUTER');
    evidence.streamingSvgAndOfflineChart = true;

    const handoff = await start(owner.token, 'VIZ_FIX', page);
    const reply = await saved(owner.token, handoff);
    const calls = reply.output.filter(item => item.name === 'render_visualization');
    assert.equal(calls.length, 2);
    const results = calls.map(call => reply.output.find(item => item.type === 'function_call_output'
        && item.call_id === call.call_id).output[0].text);
    assert.match(results[0], /uses Chart.js.*libraries/);
    assert.match(results[1], /accepted/);
    await chart(page, 'VIZ_FIX');
    evidence.correctedInvalidNativeCall = true;

    const groups = [];
    for (const [mode, markers] of [['AB', ['VIZ_JOB_1_a', 'VIZ_JOB_2_b']], ['AA', ['VIZ_JOB_1_a', 'VIZ_JOB_2_a']]]) {
        const run = await start(owner.token, 'VIZ_PARALLEL_' + mode, page);
        const message = await saved(owner.token, run);
        assert.match(message.content, /Parallel chart jobs complete/);
        assert(!message.output.some(item => item.name === 'render_visualization'));
        const children = await poll(async () => {
            const threads = await api('/api/v1/chats/' + run.chat + '/children', owner.token);
            const matches = markers.map(marker => threads.find(thread => thread.title.includes(marker)));
            return matches.every(thread => thread?.status === 'done')
                && matches.map(thread => '/c/' + thread.id);
        }, 'Both native chart threads did not finish');
        for (const [index, url] of children.entries()) {
            await page.goto(base + url, { waitUntil: 'domcontentloaded' });
            await chart(page, markers[index]);
        }
        await poll(async () => {
            const parent = await api('/api/v1/chats/' + run.chat, owner.token);
            return Object.values(parent.chat.history.messages).filter(item =>
                item.done && item.content === 'Background chart report recorded.').length >= children.length;
        }, 'The parent did not finish processing the native chart reports');
        groups.push({ run, children, markers });
    }
    evidence.independentChildren = ['A+B', 'A+A'];

    const before = await (await fetch(provider + '/stats')).json();
    const second = await session(browser, 'user');
    const reopened = await second.context.newPage();
    await reopened.goto(base + '/c/' + handoff.chat);
    await chart(reopened, 'VIZ_FIX');
    const { children, markers } = groups[0];
    await reopened.goto(base + children[0]);
    await chart(reopened, markers[0]);
    await reopened.reload();
    const childFrame = await chart(reopened, markers[0]);
    const denied = await session(browser, 'user2');
    const deniedPage = await denied.context.newPage();
    await deniedPage.goto(base + children[0]);
    await deniedPage.waitForURL(base + '/');
    assert(!(await deniedPage.locator('body').innerText()).includes(markers[0]));
    const childApi = await denied.context.request.get(base + children[0].replace('/c/', '/api/v1/chats/'),
        { headers: { Authorization: 'Bearer ' + denied.token } });
    assert([401, 403, 404].includes(childApi.status()));
    assert.deepEqual(await (await fetch(provider + '/stats')).json(), before);
    evidence.reopenedWithoutProviderAndDeniedForeignAccess = true;

    // Accept the native widget's follow-up confirmation in the opened child.
    await childFrame.getByRole('button', { name: 'Ask about this chart' }).click();
    await reopened.getByRole('button', { name: /^(send|confirm)$/i }).click();
    await reopened.getByText('Child follow-up confirmed', { exact: true }).waitFor();
    const parent = await api('/api/v1/chats/' + groups[0].run.chat, owner.token);
    assert(!JSON.stringify(parent.chat.history).includes('VIZ_CHILD_FOLLOW'));
    evidence.widgetFollowUpStaysInChild = true;

    const share = await api('/api/v1/chats/' + handoff.chat + '/share', owner.token, {});
    await reopened.goto(base + '/s/' + encodeURIComponent(share.share_id));
    await reopened.getByText('Native chart complete', { exact: true }).waitFor();
    assert.equal(await reopened.locator('iframe').count(), 0);
    await setSandbox(owner.token, false);
    await page.goto(base + '/c/' + handoff.chat);
    const widget = page.locator(`[data-visualization-call="${calls[1].call_id}"]`);
    await widget.getByText('Interactive scripts are disabled.').waitFor();
    const disabled = widget.frameLocator('iframe');
    await disabled.getByText('Initial', { exact: true }).waitFor();
    await disabled.getByRole('button', { name: 'Advance chart' }).dispatchEvent('click');
    assert.equal(await disabled.locator('#chart-state').textContent(), 'Initial');
    assert(await disabled.locator('canvas').evaluate(canvas =>
        !canvas.getContext('2d').getImageData(0, 0, canvas.width, canvas.height).data.some(Boolean)));
    evidence.sharePreviewAndScriptsOff = true;
    evidence.savedAgentBChat = children[1];
    evidence.blockedExternalBrowserHosts = [...new Set([...owner.blocked, ...second.blocked, ...denied.blocked])];
    await Promise.all([owner.context.close(), second.context.close(), denied.context.close()]);
}

async function runInline(browser) {
    const owner = await session(browser, 'user');
    const page = await owner.context.newPage();
    const prior = JSON.parse(fs.readFileSync(process.env.LHR_VIZ_NATIVE_EVIDENCE));
    await setSandbox(owner.token, true);
    await page.goto(base + prior.savedAgentBChat);
    await chart(page, 'VIZ_JOB_2_b');
    evidence.persistedAfterDisabling = true;
    await setSandbox(owner.token, true, true);
    const run = await start(owner.token, 'VIZ_INLINE', page);
    const message = await saved(owner.token, run);
    assert(message.output.some(item => item.name === 'visualize'));
    const frame = await frameWith(page, '[data-marker="VIZ_INLINE_CONTROL"]');
    await frame.locator('#vg-toggle').click();
    await frame.getByText('STATE=1', { exact: true }).waitFor();
    evidence.inlineVisualizer223 = true;
    await owner.context.close();
}

(async () => {
    const browser = await chromium.launch({
        headless: true, executablePath: process.env.LHR_CHROMIUM_PATH || undefined,
    });
    try {
        if (process.env.LHR_VIZ_INLINE === '1') await runInline(browser);
        else await runNative(browser);
        fs.writeFileSync(path.resolve(evidenceFile), JSON.stringify(evidence, null, 2) + '\n');
    } finally {
        await browser.close();
    }
})().catch(error => {
    console.error(error);
    process.exitCode = 1;
});
