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
        console.log('The service card was hidden in the ordinary selector');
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
        const parentStop = await start('vanilla delay');
        await page.goto(base + '/c/' + parentStop);
        const [stoppedParent] = await Promise.all([
            page.waitForResponse(response => response.url().endsWith('/api/tasks/chat/' + parentStop + '/stop')),
            page.getByRole('button', { name: 'Stop', exact: true }).click(),
        ]);
        assert(stoppedParent.ok());

        const childStop = await start('BACKGROUND_BROWSER_STOP');
        await page.goto(base + '/c/' + childStop);
        await status.click();
        const [stoppedChild] = await Promise.all([
            page.waitForResponse(response => response.url().includes('/api/tasks/chat/')
                && response.url().endsWith('/stop') && !response.url().includes(childStop)),
            menu.getByText('Stop', { exact: true }).first().click(),
        ]);
        assert(stoppedChild.ok());
        console.log('OWUI sent Stop for the parent generation and a separate Stop for an active child');

        const awaiting = await start('BACKGROUND_PARENT_APPROVAL browser ' + randomUUID(), 'ask');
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
    } finally {
        await browser.close();
    }
}

main().catch(error => {
    console.error(error);
    process.exitCode = 1;
});
