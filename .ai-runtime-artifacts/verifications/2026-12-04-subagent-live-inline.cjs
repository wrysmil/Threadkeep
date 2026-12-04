const { chromium } = require('C:/Users/Huangqh/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright');
const fs = require('node:fs'); const os = require('node:os'); const path = require('node:path');
const cfg = JSON.parse(fs.readFileSync(path.join(os.homedir(), '.nanobot', 'config.json'), 'utf8'));
const secret = cfg.channels.websocket.tokenIssueSecret || cfg.channels.websocket.token;
const out = 'D:/studyspace/project/Zhixu/.ai-runtime-artifacts/verifications/subagent-live';
const chat = '5bda692f-08a6-4184-aa94-8bac1628e15d';
const url = `http://127.0.0.1:5173/#/chat/websocket%3A${chat}?bootstrapSecret=${encodeURIComponent(secret)}`;
const log = [];
(async () => {
  const browser = await chromium.launch({ channel: 'msedge', headless: true });
  const page = await (await browser.newContext({ viewport: { width: 1440, height: 920 }, locale: 'zh-CN', deviceScaleFactor: 1.5 })).newPage();
  const errors = [];
  page.on('pageerror', e => errors.push('pageerror: ' + e.message));
  page.on('console', m => { if (m.type() === 'error') errors.push('console: ' + m.text()); });
  await page.goto(url, { waitUntil: 'load' });
  await page.waitForTimeout(9000);
  log.push({ step: 'entry', count: await page.getByTestId('subagent-execution-entry').count() });
  await page.screenshot({ path: `${out}/12-inline-collapsed.png` });

  const fullBtn = page.getByRole('button', { name: '查看完整' }).first();
  await fullBtn.click();
  await page.waitForTimeout(700);
  log.push({
    step: 'after-view-full',
    fullResult: await page.getByTestId('subagent-execution-full-result').count(),
    timeline: await page.getByTestId('subagent-execution-inline-timeline').count(),
    oldPanel: await page.locator('[data-testid="subagent-execution-panel"], [data-testid="subagent-execution-dialog"]').count(),
  });
  await page.screenshot({ path: `${out}/13-inline-full-result.png` });

  // 点击入口行应只切换展开，不打开任何右侧详情。
  await page
    .getByTestId('subagent-execution-block')
    .first()
    .getByRole('button', { name: '收起', exact: true })
    .click();
  await page.waitForTimeout(400);
  log.push({
    step: 'after-collapse-full',
    fullResult: await page.getByTestId('subagent-execution-full-result').count(),
  });
  await page.getByTestId('subagent-execution-entry').first().click();
  await page.waitForTimeout(600);
  log.push({
    step: 'after-entry-click',
    timeline: await page.getByTestId('subagent-execution-inline-timeline').count(),
    fullResult: await page.getByTestId('subagent-execution-full-result').count(),
    oldPanel: await page.locator('[data-testid="subagent-execution-panel"], [data-testid="subagent-execution-dialog"]').count(),
  });
  await page.screenshot({ path: `${out}/14-inline-toggle.png` });
  fs.writeFileSync(`${out}/report-inline.json`, JSON.stringify({ errors, log }, null, 2));
  console.log(JSON.stringify({ errors, log }, null, 2));
  await browser.close();
})();
