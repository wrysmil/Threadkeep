const { chromium } = require('C:/Users/Huangqh/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const cfg = JSON.parse(fs.readFileSync(path.join(os.homedir(), '.nanobot', 'config.json'), 'utf8'));
const secret = cfg.channels.websocket.tokenIssueSecret || cfg.channels.websocket.token;
const out = 'D:/studyspace/project/Zhixu/.ai-runtime-artifacts/verifications/subagent-live';
fs.mkdirSync(out, { recursive: true });
const url = `http://127.0.0.1:5173/#/?bootstrapSecret=${encodeURIComponent(secret)}`;
(async () => {
  const browser = await chromium.launch({ channel: 'msedge', headless: true });
  const context = await browser.newContext({ viewport: { width: 1440, height: 920 }, locale: 'zh-CN', deviceScaleFactor: 1.5 });
  const page = await context.newPage();
  const errors = [];
  page.on('pageerror', e => errors.push('pageerror: ' + e.message));
  page.on('console', m => { if (m.type() === 'error') errors.push('console: ' + m.text()); });
  await page.goto(url, { waitUntil: 'load' });
  await page.waitForTimeout(8000);
  await page.screenshot({ path: `${out}/00-initial.png` });
  const info = await page.evaluate(() => ({
    title: document.title,
    textareas: document.querySelectorAll('textarea').length,
    buttons: Array.from(document.querySelectorAll('button')).slice(0, 25).map(b => (b.getAttribute('aria-label') || b.textContent || '').trim().slice(0, 40)),
    bodyText: document.body.innerText.slice(0, 600),
  }));
  console.log(JSON.stringify({ errors, info }, null, 2));
  fs.writeFileSync(`${out}/00-initial.json`, JSON.stringify({ errors, info }, null, 2));
  await browser.close();
})();
