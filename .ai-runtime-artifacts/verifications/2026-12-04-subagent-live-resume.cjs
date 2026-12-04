const { chromium } = require('C:/Users/Huangqh/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright');
const fs = require('node:fs'); const os = require('node:os'); const path = require('node:path');
const cfg = JSON.parse(fs.readFileSync(path.join(os.homedir(), '.nanobot', 'config.json'), 'utf8'));
const secret = cfg.channels.websocket.tokenIssueSecret || cfg.channels.websocket.token;
const out = 'D:/studyspace/project/Zhixu/.ai-runtime-artifacts/verifications/subagent-live';
const chat = process.argv[2];
const url = `http://127.0.0.1:5173/#/chat/websocket%3A${chat}?bootstrapSecret=${encodeURIComponent(secret)}`;
const log = [];
(async () => {
  const browser = await chromium.launch({ channel: 'msedge', headless: true });
  const page = await (await browser.newContext({ viewport: { width: 1440, height: 920 }, locale: 'zh-CN', deviceScaleFactor: 1.5 })).newPage();
  const errors = [];
  page.on('pageerror', e => errors.push('pageerror: ' + e.message));
  await page.goto(url, { waitUntil: 'load' });
  await page.waitForTimeout(9000);
  const entry = page.getByTestId('subagent-execution-entry').first();
  const count = await entry.count();
  log.push({ step: 'entry-count', count });
  if (count > 0) {
    log.push({ step: 'status', status: await entry.getAttribute('data-status') });
    await page.screenshot({ path: `${out}/07-terminal.png` });
    const resultLine = page.getByTestId('subagent-execution-result-line');
    log.push({ step: 'result-line', count: await resultLine.count(), text: await resultLine.count() ? (await resultLine.first().textContent()) : null });
    const timeline = page.getByTestId('subagent-execution-inline-timeline');
    log.push({ step: 'timeline-visible', count: await timeline.count() });
    const toggle = page.getByTestId('subagent-execution-toggle').first();
    await toggle.click();
    await page.waitForTimeout(800);
    await page.screenshot({ path: `${out}/08-terminal-expanded.png` });
    log.push({ step: 'timeline-after-toggle', count: await page.getByTestId('subagent-execution-inline-timeline').count() });
    const chip = page.getByTestId('subagent-execution-chip').first();
    if (await chip.count() > 0) {
      await chip.click();
      await page.waitForTimeout(800);
      await page.screenshot({ path: `${out}/09-chip.png` });
      await page.keyboard.press('Escape');
    }
    await page.getByTestId('subagent-execution-entry').first().click();
    await page.waitForTimeout(3000);
    await page.screenshot({ path: `${out}/10-panel.png` });
  }
  fs.writeFileSync(`${out}/report-resume.json`, JSON.stringify({ url, errors, log }, null, 2));
  console.log(JSON.stringify({ errors, log }, null, 2));
  await browser.close();
})();
