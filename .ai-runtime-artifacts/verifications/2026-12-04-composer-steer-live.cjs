const { chromium } = require('C:/Users/Huangqh/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');

const cfg = JSON.parse(fs.readFileSync(path.join(os.homedir(), '.nanobot', 'config.json'), 'utf8'));
const secret = cfg.channels.websocket.tokenIssueSecret || cfg.channels.websocket.token;
const out = 'D:/studyspace/project/Zhixu/.ai-runtime-artifacts/verifications/composer-steer-live';
fs.mkdirSync(out, { recursive: true });

const url = `http://127.0.0.1:5173/#/?bootstrapSecret=${encodeURIComponent(secret)}`;
const primaryPrompt = [
  '请执行一个较长的验证任务：',
  '1. 用 exec 工具运行 Python 命令 python -c "import time; print(\'start\', flush=True); time.sleep(30); print(\'done\', flush=True)"；',
  '2. 等待命令结束；',
  '3. 结束时用一句话告诉我验证完成。',
  '请严格按步骤执行，不要提前结束。',
].join('\n');
const firstFollowUp = '先说明一下你现在正在执行哪一步，然后继续当前任务。';
const secondFollowUp = '收到，请按原计划继续，结束时只给一句总结。';
const log = [];

async function visibleTextCount(page, text) {
  return page.getByText(text, { exact: true }).count();
}

(async () => {
  const browser = await chromium.launch({ channel: 'msedge', headless: true });
  const context = await browser.newContext({
    viewport: { width: 1440, height: 920 },
    locale: 'zh-CN',
    deviceScaleFactor: 1.5,
  });
  const page = await context.newPage();
  const errors = [];
  page.on('pageerror', (error) => errors.push(`pageerror: ${error.message}`));
  page.on('console', (message) => {
    if (message.type() === 'error' && !message.text().includes('favicon')) {
      errors.push(`console: ${message.text()}`);
    }
  });

  try {
    await page.goto(url, { waitUntil: 'load' });
    const input = page.locator('textarea').first();
    await input.waitFor({ state: 'visible', timeout: 30_000 });
    await page.waitForTimeout(6_000);

    await input.click();
    await input.fill(primaryPrompt);
    await input.press('Enter');
    log.push({ step: 'primary-sent' });

    await page.waitForFunction(
      () => {
        const el = document.querySelector('textarea');
        return !!el?.getAttribute('placeholder')?.includes('再按 Enter 立即引导');
      },
      undefined,
      { timeout: 120_000 },
    );
    log.push({
      step: 'streaming-detected',
      placeholder: await input.getAttribute('placeholder'),
      stopVisible: await page.getByRole('button', { name: '停止响应' }).count(),
    });

    await input.fill(firstFollowUp);
    await input.press('Enter');
    const queueRegion = page.getByRole('group', { name: '排队中的引导消息' });
    await queueRegion.waitFor({ timeout: 10_000 });
    const queuePlacement = await queueRegion.evaluate((element) => {
      const closestSurface = element.closest('.thread-composer-surface');
      const surface = document.querySelector('.thread-composer-surface');
      const surfaceRect = surface?.getBoundingClientRect();
      const queueRect = element.getBoundingClientRect();
      return {
        insideComposer: !!closestSurface,
        aboveComposer: !!surfaceRect && queueRect.bottom <= surfaceRect.top + 1,
      };
    });
    log.push({
      step: 'queued-first-follow-up',
      queuedRowCount: await page.locator('[data-queued-prompt-row="true"]').count(),
      firstFollowUpCount: await visibleTextCount(page, firstFollowUp),
      ...queuePlacement,
    });
    await page.screenshot({ path: `${out}/01-queued.png` });

    await input.press('Enter');
    await page.waitForFunction(
      (text) => document.body.innerText.includes(text),
      firstFollowUp,
      { timeout: 15_000 },
    );
    log.push({
      step: 'steered-by-second-enter',
      queuedRowCount: await page.locator('[data-queued-prompt-row="true"]').count(),
      firstFollowUpCount: await visibleTextCount(page, firstFollowUp),
      stillStreaming: await page.getByRole('button', { name: '停止响应' }).count(),
    });
    await page.screenshot({ path: `${out}/02-steered-by-enter.png` });

    await input.fill(secondFollowUp);
    const steerButton = page.getByTestId('composer-guide-now');
    await steerButton.waitFor({ state: 'visible', timeout: 10_000 });
    log.push({
      step: 'steer-button-visible',
      steerButtonCount: await steerButton.count(),
      accessibleName: await steerButton.getAttribute('aria-label'),
    });
    await page.screenshot({ path: `${out}/03-steer-button-visible.png` });

    await steerButton.click();
    await page.waitForFunction(
      (text) => document.body.innerText.includes(text),
      secondFollowUp,
      { timeout: 15_000 },
    );
    log.push({
      step: 'steered-by-button',
      secondFollowUpCount: await visibleTextCount(page, secondFollowUp),
      steerButtonCount: await page.getByTestId('composer-guide-now').count(),
      stillStreaming: await page.getByRole('button', { name: '停止响应' }).count(),
    });
    await page.screenshot({ path: `${out}/04-steered-by-button.png` });

    await page.waitForFunction(
      () => {
        const el = document.querySelector('textarea');
        return !!el?.getAttribute('placeholder')?.includes('输入消息');
      },
      undefined,
      { timeout: 180_000 },
    );
    await page.waitForTimeout(1_200);
    log.push({
      step: 'completed',
      placeholder: await input.getAttribute('placeholder'),
      stopVisible: await page.getByRole('button', { name: '停止响应' }).count(),
      firstFollowUpCount: await visibleTextCount(page, firstFollowUp),
      secondFollowUpCount: await visibleTextCount(page, secondFollowUp),
    });
    await page.screenshot({ path: `${out}/05-completed.png` });
  } catch (error) {
    errors.push(`script: ${error && error.stack ? error.stack : String(error)}`);
    await page.screenshot({ path: `${out}/99-failure.png` }).catch(() => {});
  } finally {
    fs.writeFileSync(`${out}/report.json`, JSON.stringify({ errors, log }, null, 2));
    console.log(JSON.stringify({ errors, log }, null, 2));
    await browser.close();
  }
})();
