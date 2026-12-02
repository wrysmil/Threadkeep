import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import { setTimeout as delay } from "node:timers/promises";
import { fileURLToPath } from "node:url";

const output = path.dirname(fileURLToPath(import.meta.url));
const url = process.env.PROJECT_DOCUMENTS_BROWSER_URL;
assert(url && new URL(url).hostname === "127.0.0.1", "Run against the isolated local Gateway");
const chrome = process.env.PROJECT_DOCUMENTS_CHROME
  ?? "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome";
const profile = await mkdtemp(path.join(os.tmpdir(), "zhixu-docs-chrome-"));
const browser = spawn(chrome, [
  "--headless=new", "--disable-gpu", "--disable-background-networking", "--lang=zh-CN",
  `--user-data-dir=${profile}`, "--remote-debugging-port=0", "about:blank",
], { stdio: "ignore" });
const shutdown = new Promise((resolve) => browser.once("close", resolve));

async function until(check, label, timeout = 8000) {
  const deadline = Date.now() + timeout;
  while (Date.now() < deadline) {
    const result = await check();
    if (result) return result;
    await delay(70);
  }
  throw new Error(`Timed out: ${label}`);
}

let socket;
let diagnostics;
try {
  const port = await until(async () => {
    try { return (await readFile(path.join(profile, "DevToolsActivePort"), "utf8")).split("\n")[0]; }
    catch { return null; }
  }, "Chrome DevTools endpoint");
  const pages = await (await fetch(`http://127.0.0.1:${port}/json/list`)).json();
  socket = new WebSocket(pages.find(({ type }) => type === "page").webSocketDebuggerUrl);
  await new Promise((resolve, reject) => {
    socket.addEventListener("open", resolve, { once: true });
    socket.addEventListener("error", reject, { once: true });
  });

  const pending = new Map();
  const exceptions = [];
  const http = [];
  const writes = new Map();
  const writeReceipts = [];
  let sequence = 0;
  socket.addEventListener("message", ({ data }) => {
    const message = JSON.parse(data);
    if (message.id) {
      const callback = pending.get(message.id);
      pending.delete(message.id);
      if (message.error) callback.reject(new Error(message.error.message));
      else callback.resolve(message.result);
    }
    if (message.method === "Runtime.exceptionThrown") {
      exceptions.push(message.params.exceptionDetails.text);
    }
    if (message.method === "Network.responseReceived") {
      const { url: responseUrl, status } = message.params.response;
      if (new URL(responseUrl).pathname.includes("/project-documents")) http.push(status);
    }
    if (message.method === "Network.webSocketFrameSent" || message.method === "Network.webSocketFrameReceived") {
      let frame;
      try { frame = JSON.parse(message.params.response.payloadData); }
      catch { return; }
      if (frame.action?.startsWith("memory.project_document_")) writes.set(frame.request_id, frame.action);
      if (frame.event === "webui_response" && writes.has(frame.request_id)) {
        writeReceipts.push({ action: writes.get(frame.request_id), ok: frame.ok && frame.result?.ok,
          outcome: frame.result?.result?.outcome });
      }
    }
  });
  const send = (method, params = {}) => new Promise((resolve, reject) => {
    const id = ++sequence;
    pending.set(id, { resolve, reject });
    socket.send(JSON.stringify({ id, method, params }));
  });
  async function evaluate(expression) {
    const response = await send("Runtime.evaluate", { expression, returnByValue: true });
    if (response.exceptionDetails) throw new Error(response.exceptionDetails.text);
    return response.result.value;
  }
  async function click(locator, label) {
    const point = await until(() => evaluate(`(() => {
      const element = ${locator};
      if (!element || element.disabled || !element.getClientRects().length) return null;
      element.scrollIntoView({ block: "nearest" });
      const bounds = element.getBoundingClientRect();
      const x = bounds.x + bounds.width / 2;
      const y = bounds.y + bounds.height / 2;
      const hit = document.elementFromPoint(x, y);
      return element.contains(hit) ? { x, y } : null;
    })()`), label);
    await send("Input.dispatchMouseEvent", { ...point, type: "mousePressed", button: "left", clickCount: 1 });
    await send("Input.dispatchMouseEvent", { ...point, type: "mouseReleased", button: "left", clickCount: 1 });
  }
  const panel = `document.querySelector('[data-testid="project-documents-view"]')`;
  const detail = `document.querySelector('[data-testid="project-document-details"]')`;
  const dialog = `document.querySelector('[role="alertdialog"][data-state="open"]')`;
  const editor = `document.querySelector('[role="dialog"][data-state="open"]')`;
  const version = (value) => until(() => evaluate(`!!(${detail})?.querySelector('[aria-label="版本 ${value}"]')`), `revision ${value}`);
  diagnostics = async () => ({
    sent: [...writes.values()],
    receipts: writeReceipts,
    dialog: await evaluate(`(${dialog})?.innerText`),
    page: await evaluate(`(${panel})?.innerText`),
    exceptions,
  });
  const button = (label, root = "document") => click(
    `[...(${root})?.querySelectorAll('button') ?? []].find(b => b.textContent.trim() === ${JSON.stringify(label)})`, label,
  );
  const present = (content, root = "document.body") => until(
    () => evaluate(`(${root})?.innerText.includes(${JSON.stringify(content)})`), content,
  );
  async function fill(selector, text) {
    await click(`document.querySelector(${JSON.stringify(selector)})`, selector);
    await send("Input.dispatchKeyEvent", {
      type: "rawKeyDown", key: "a", code: "KeyA", modifiers: 4, commands: ["selectAll"],
    });
    await send("Input.dispatchKeyEvent", { type: "keyUp", key: "a", code: "KeyA" });
    await send("Input.insertText", { text });
  }
  async function choose(name) {
    await until(() => evaluate(`[...(${panel})?.querySelectorAll('select option') ?? []].some(option => option.textContent === ${JSON.stringify(name)})`), name);
    await evaluate(`(() => {
      const select = (${panel}).querySelector("select");
      select.value = [...select.options].find(option => option.textContent === ${JSON.stringify(name)}).value;
      select.dispatchEvent(new Event("change", { bubbles: true }));
    })()`);
  }
  async function viewport(width, height) {
    await send("Emulation.setDeviceMetricsOverride", { width, height, deviceScaleFactor: 1, mobile: false });
  }
  async function screenshot(name) {
    const { data } = await send("Page.captureScreenshot", { format: "png" });
    await writeFile(path.join(output, name), Buffer.from(data, "base64"));
  }

  await Promise.all([send("Page.enable"), send("Runtime.enable"), send("Network.enable")]);
  await viewport(1280, 900);
  await send("Page.navigate", { url });
  await button("项目文档");
  await choose("Project A");
  await button("新建文档", panel);
  await fill('[role="dialog"] form input', "联调操作手册");
  await fill('[role="dialog"] textarea[aria-label="来源路径"]', "docs/guide.md");
  await fill('[role="dialog"] textarea[aria-label="Markdown 正文"]', "# 启动网关\n\n先选择项目再操作。");
  await button("预览", editor);
  await present("先选择项目再操作。", editor);
  await button("保存", editor);
  await present("项目文档已保存。", panel);
  await version(1);
  await present("启动网关", detail);
  await present("docs/guide.md", detail);

  const search = '[data-testid="project-documents-view"] input[aria-label="搜索标题或简介"]';
  await fill(search, "未匹配");
  await present("没有匹配的文档。", panel);
  await fill(search, "操作手册");
  await click(`[...(${panel}).querySelectorAll('button')].find(b => b.textContent.includes('联调操作手册'))`, "search result");
  await present("启动网关", detail);
  await choose("Project B");
  await present("这个项目还没有文档。", panel);
  assert.equal(await evaluate(`(${panel}).innerText.includes("联调操作手册")`), false);

  await choose("Project A");
  await click(`[...(${panel})?.querySelectorAll('button') ?? []].find(b => b.textContent.includes('联调操作手册'))`, "open document");
  await button("编辑", detail);
  await fill('[role="dialog"] textarea[aria-label="Markdown 正文"]', "# 更新后的步骤\n\n保存后确认版本。");
  await button("保存", editor);
  await version(2);
  await present("更新后的步骤", detail);
  await screenshot("project-documents-crud-desktop.png");
  await viewport(360, 820);
  await delay(150);
  const mobile = await evaluate("({ viewport: innerWidth, content: document.documentElement.scrollWidth })");
  assert.equal(mobile.viewport, 360);
  assert.equal(mobile.content, 360);
  await screenshot("project-documents-crud-360.png");

  await viewport(1280, 900);
  await button("归档", detail);
  await button("归档", dialog);
  await present("项目文档已保存。", panel);
  assert.equal(await evaluate(`[...(${detail})?.querySelectorAll('button') ?? []].some(b => b.textContent.trim() === "编辑")`), false);
  assert.equal(await evaluate(`(${detail})?.innerText.includes("已归档")`), true);

  await button("删除", detail);
  await button("取消", dialog);
  await until(() => evaluate(`!(${dialog})`), "delete cancellation closed");
  assert.equal(writeReceipts.filter(({ outcome }) => outcome === "deleted").length, 0);
  await version(3);
  await button("删除", detail);
  await button("删除", dialog);
  await present("项目文档已删除。", panel);
  await present("暂无归档文档。", panel);
  await send("Page.reload");
  await button("项目文档");
  await choose("Project A");
  await present("这个项目还没有文档。", panel);

  if (process.env.PROJECT_DOCUMENTS_CAPTURE_REFERENCE === "1") {
    await viewport(1536, 960);
    await choose("Zhixu 示例工作区");
    await click(`[...(${panel})?.querySelectorAll('button') ?? []].find(b => b.textContent.includes('项目工作区联调手册'))`, "open seeded document");
    await present("托管路径", detail);
    await present("nanobot/webui/gateway_services.py", detail);
    assert.equal(await evaluate(`(${panel}).innerText.includes("数据迁移记录")`), false);
    await screenshot("project-documents-reference-desktop.png");
    await button("编辑", detail);
    await present("来源路径", editor);
    await delay(250);
    assert.equal(await evaluate(`(() => {
      const modal = ${editor};
      const close = modal.querySelector('button.absolute');
      const bounds = modal.getBoundingClientRect();
      const button = close.getBoundingClientRect();
      return button.right <= bounds.right && button.top >= bounds.top;
    })()`), true, "Editor close control sits inside the dialog");
    await screenshot("project-documents-reference-editor.png");
    await button("取消", editor);
    await viewport(360, 820);
    await delay(200);
    assert.equal(await evaluate("document.documentElement.scrollWidth"), 360);
    await screenshot("project-documents-reference-360.png");
    await button("返回列表", panel);
    await click(`[...(${panel}).querySelectorAll('button[aria-pressed]')].find(b => b.textContent.includes('已归档'))`, "archive filter");
    await present("数据迁移记录", panel);
  }

  assert.deepEqual(writeReceipts.map(({ outcome }) => outcome), ["created", "updated", "archived", "deleted"]);
  assert(writeReceipts.every(({ ok }) => ok), "All WS writes have a successful receipt");
  assert(http.length > 0 && http.every((status) => status === 200), "All scoped HTTP reads succeeded");
  assert.deepEqual(exceptions, [], "No browser runtime exceptions");
  console.log(JSON.stringify({ httpReads: http.length, writes: writeReceipts, mobile, exceptions }, null, 2));
} catch (error) {
  if (diagnostics) console.error(JSON.stringify(await diagnostics(), null, 2));
  throw error;
} finally {
  socket?.close();
  browser.kill();
  await shutdown;
  await rm(profile, { recursive: true, force: true });
}
