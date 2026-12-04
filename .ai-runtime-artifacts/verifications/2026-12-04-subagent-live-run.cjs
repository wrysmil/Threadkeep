const { chromium } = require('C:/Users/Huangqh/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const cfg = JSON.parse(fs.readFileSync(path.join(os.homedir(), '.nanobot', 'config.json'), 'utf8'));
const secret = cfg.channels.websocket.tokenIssueSecret || cfg.channels.websocket.token;
const out = 'D:/studyspace/project/Zhixu/.ai-runtime-artifacts/verifications/subagent-live';
fs.mkdirSync(out, { recursive: true });
const url = `http://127.0.0.1:5173/#/?bootstrapSecret=${encodeURIComponent(secret)}`;
const prompt = '请使用 spawn 工具派一个子 Agent 去查询纳斯达克综合指数今天的收盘涨幅，等它返回结果后你再用一句话总结。';
const log = [];
(async () => {
  const browser = await chromium.launch({ channel: 'msedge', headless: true });
  const context = await browser.newContext({ viewport: { width: 1440, height: 920 }, locale: 'zh-CN', deviceScaleFactor: 1.5 });
  const page = await context.newPage();
  const errors = [];
  page.on('pageerror', e => errors.push('pageerror: ' + e.message));
  page.on('console', m => { if (m.type() === 'error') errors.push('console: ' + m.text()); });
  await page.goto(url, { waitUntil: 'load' });
  await page.waitForTimeout(6000);

  const box = page.locator('textarea').first();
  await box.click();
  await box.fill(prompt);
  await page.waitForTimeout(300);
  await page.screenshot({ path: `${out}/01-typed.png` });
  await box.press('Enter');
  log.push({ t: Date.now(), step: 'sent' });
  await page.waitForTimeout(3000);
  await page.screenshot({ path: `${out}/02-after-send.png` });

  // 等子 Agent 入口出现
  let appeared = false;
  for (let i = 0; i < 90; i += 1) {
    const count = await page.getByTestId('subagent-execution-entry').count();
    if (count > 0) { appeared = true; break; }
    await page.waitForTimeout(1000);
  }
  log.push({ t: Date.now(), step: 'entry-appeared', appeared });
  if (appeared) {
    let running = false;
    for (let i = 0; i < 30; i += 1) {
      const status = await page.getByTestId('subagent-execution-entry').first().getAttribute('data-status');
      const spinner = await page.getByTestId('subagent-execution-running-spinner').count();
      if (status === 'running' && spinner > 0) {
        running = true;
        break;
      }
      await page.waitForTimeout(1000);
    }
    log.push({
      t: Date.now(),
      step: 'running-spinner',
      running,
      count: await page.getByTestId('subagent-execution-running-spinner').count(),
    });
    await page.screenshot({ path: `${out}/03-running-spinner.png`, fullPage: false });
    // 等终态
    let status = 'running';
    for (let i = 0; i < 180; i += 1) {
      status = await page.getByTestId('subagent-execution-entry').first().getAttribute('data-status');
      if (status && status !== 'running' && status !== 'queued') break;
      await page.waitForTimeout(1000);
    }
    log.push({ t: Date.now(), step: 'terminal', status });
    await page.waitForTimeout(2500);
    await page.screenshot({ path: `${out}/04-done.png`, fullPage: false });
    // 手动展开终态块
    const toggles = page.getByTestId('subagent-execution-toggle');
    if (await toggles.count() > 0) {
      await toggles.first().click();
      await page.waitForTimeout(600);
      await page.screenshot({ path: `${out}/05-expanded.png`, fullPage: false });
    }
    // chip
    const chip = page.getByTestId('subagent-execution-chip');
    if (await chip.count() > 0) {
      await chip.first().click();
      await page.waitForTimeout(600);
      await page.screenshot({ path: `${out}/06-chip.png`, fullPage: false });
      await page.keyboard.press('Escape');
    }
  }
  const bodyTail = await page.evaluate(() => document.body.innerText.slice(-1200));
  fs.writeFileSync(`${out}/report.json`, JSON.stringify({ errors, log, appeared, bodyTail }, null, 2));
  console.log(JSON.stringify({ errors, log, appeared }, null, 2));
  await browser.close();
})();
