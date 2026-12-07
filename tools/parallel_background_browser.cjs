const assert = require('node:assert/strict');
const { randomUUID } = require('node:crypto');
const fs = require('node:fs');
const { chromium } = require(process.env.LHR_PLAYWRIGHT_MODULE || 'playwright');

async function main() {
    const [base, evidence] = process.argv.slice(2);
    const { token, chat_id: chatId } = JSON.parse(fs.readFileSync(evidence));
    const browser = await chromium.launch();
    try {
        const context = await browser.newContext({ locale: 'en-US', serviceWorkers: 'block' });
        await context.addInitScript(({ origin, token }) => {
            if (location.origin === origin) localStorage.setItem('token', token);
        }, { origin: base, token });
        const page = await context.newPage();
        const headers = { Authorization: 'Bearer ' + token };
        const children = await (await context.request.get(base + '/api/v1/chats/' + chatId + '/children', { headers })).json();
        const chatList = await (await context.request.get(base + '/api/v1/chats/', { headers })).json();
        assert(chatList.some(chat => chat.id === chatId), 'Missing the parent from the regular list');
        assert(!chatList.some(chat => children.some(child => child.id === chat.id)),
            'An internal chat appeared in the regular list');
        await page.goto(base + '/');
        await page.locator('[id^="model-selector-"][id$="-button"]').first().click();
        const selector = page.getByLabel('Search In Models');
        await selector.fill('Background execution');
        assert.equal(await page.getByRole('option', { name: /Background execution/ }).count(), 0);
        await selector.fill('lhr-parallel');
        await page.getByText('lhr-parallel', { exact: true }).last().waitFor();
        console.log('The ordinary selector exposed the public Router card');
        await page.goto(base + '/c/' + chatId);
        const status = page.getByRole('button', { name: 'Status', exact: true });
        await status.click();
        await page.getByText('Threads', { exact: true }).waitFor();
        const menu = page.locator('.app-dropdown-menu').filter({ hasText: 'Threads' });
        await menu.locator('button[aria-expanded="false"]').last().click();
        const child = menu.getByText(/^agent-a-pgate.*Forecast/).first();
        const title = (await child.innerText()).trim();
        const expected = children.find(row => row.title === title);
        assert(expected, 'The agent tab did not match a saved child: ' + title);
        await child.click();
        await page.getByRole('tab', { name: /agent-a-pgate.*Forecast/ }).waitFor({ timeout: 5000 });
        await page.goto(base + '/c/' + expected.id);
        await page.getByText(/FORECAST_A:/).first().waitFor();
        await page.reload();
        await page.getByText(/FORECAST_A:/).first().waitFor();
        await page.locator('[data-visualization-call]').frameLocator('iframe').locator('canvas#forecast').waitFor();
        console.log('Threads opened an agent-named tab and the saved chart reappeared after reload');

        const start = async (question, approvalMode = 'full') => {
            const userId = randomUUID();
            const id = randomUUID();
            const model = 'lhr-parallel';
            const response = await context.request.post(base + '/api/chat/completions', { headers, data: {
                model, id, parent_id: null, stream: true, session_id: randomUUID(), tools: [],
                params: { tool_approval_mode: approvalMode },
                messages: [{ role: 'user', content: question }],
                user_message: { id: userId, parentId: null, childrenIds: [id], role: 'user',
                    content: question, models: [model], timestamp: Math.floor(Date.now() / 1000) },
            } });
            assert(response.ok(), await response.text());
            return (await response.json()).chat_id;
        };
        const waitForChild = async (parent, predicate) => {
            for (let attempt = 0; attempt < 120; attempt++) {
                const response = await context.request.get(base + '/api/v1/chats/' + parent + '/children', { headers });
                assert(response.ok(), await response.text());
                const found = (await response.json()).find(predicate);
                if (found) return found;
                await new Promise(resolve => setTimeout(resolve, 250));
            }
            assert.fail('The expected child state was not saved');
        };
        const parentStop = await start('vanilla delay');
        await page.goto(base + '/c/' + parentStop);
        const [stoppedParent] = await Promise.all([
            page.waitForResponse(response => response.url().endsWith('/api/tasks/chat/' + parentStop + '/stop')),
            page.getByRole('button', { name: 'Stop', exact: true }).click(),
        ]);
        assert(stoppedParent.ok());

        const childStop = await start('BACKGROUND_BROWSER_STOP');
        const stopping = await waitForChild(childStop, row => row.status === 'running' && row.title.startsWith('agent-a-pgate'));
        await page.goto(base + '/c/' + childStop);
        await status.click();
        await menu.getByText(stopping.title, { exact: true }).waitFor({ timeout: 10000 });
        const [stoppedChild] = await Promise.all([
            page.waitForResponse(response => response.url().endsWith('/api/tasks/chat/' + stopping.id + '/stop')),
            menu.getByText('Stop', { exact: true }).click({ timeout: 10000 }),
        ]);
        assert(stoppedChild.ok());
        await waitForChild(childStop, row => row.id === stopping.id && row.status === 'done');
        console.log('OWUI sent Stop for the parent generation and a separate Stop for an active child');

        const awaiting = await start('BACKGROUND_PARENT_APPROVAL browser-wait ' + randomUUID(), 'ask');
        await page.goto(base + '/c/' + awaiting);
        const allow = page.getByText('Allow', { exact: true }).first();
        await allow.waitFor();
        await page.reload();
        const [approved] = await Promise.all([
            page.waitForResponse(response => response.url().includes('/chats/' + awaiting)
                && response.url().endsWith('/resolve')),
            allow.click(),
        ]);
        assert(approved.ok());
        console.log('The native Allow action survived a reload and resumed delegation');
        const waiting = await waitForChild(awaiting, row => row.status === 'waiting');
        await page.goto(base + '/c/' + awaiting);
        await status.click();
        const waitingChild = menu.getByText(waiting.title, { exact: true });
        await waitingChild.waitFor({ timeout: 10000 });
        const waitingIndicator = waitingChild.locator('xpath=..').locator('[aria-label]').first();
        await waitingIndicator.waitFor({ timeout: 10000 });
        assert.match(await waitingIndicator.getAttribute('aria-label'), /waiting/i);
        await waitingChild.click();
        await page.getByRole('tab', { name: /agent-a-pgate/ }).waitFor();
        await page.goto(base + '/c/' + waiting.id);
        await page.getByText('Allow', { exact: true }).first().click();
        await page.getByText('Approval decision recorded.', { exact: true }).first().waitFor();
        console.log('Threads exposed a waiting child and Allow resumed its original call');
    } finally {
        await browser.close();
    }
}

main().catch(error => {
    console.error(error);
    process.exitCode = 1;
});
