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
const profile = await mkdtemp(path.join(os.tmpdir(), "zhixu-docs-motion-chrome-"));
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
      return {
        x: bounds.x + bounds.width / 2,
        y: bounds.y + bounds.height / 2,
      };
    })()`), label);
    await send("Input.dispatchMouseEvent", { ...point, type: "mousePressed", button: "left", clickCount: 1 });
    await send("Input.dispatchMouseEvent", { ...point, type: "mouseReleased", button: "left", clickCount: 1 });
  }
  async function forceHover(selector, index = 0) {
    const { root } = await send("DOM.getDocument", { depth: -1 });
    const { nodeIds } = await send("DOM.querySelectorAll", { nodeId: root.nodeId, selector });
    assert.ok(nodeIds[index], `Missing hover target ${selector}[${index}]`);
    await send("CSS.forcePseudoState", { nodeId: nodeIds[index], forcedPseudoClasses: ["hover"] });
  }

  const panel = `document.querySelector('[data-testid="project-documents-view"]')`;
  const detail = `document.querySelector('[data-testid="project-document-details"]')`;
  const items = `[...(${panel})?.querySelectorAll('[data-testid="project-document-list-item"]') ?? []]`;
  const tab = `[...document.querySelectorAll('button')].find(b => b.textContent.trim() === "项目文档")`;

  await Promise.all([send("Page.enable"), send("Runtime.enable"), send("DOM.enable"), send("CSS.enable")]);
  await send("Emulation.setDeviceMetricsOverride", {
    width: 1440, height: 960, deviceScaleFactor: 1, mobile: false,
  });
  await send("Page.navigate", { url });
  await click(tab, "项目文档");
  await until(() => evaluate(`!!(${panel})`), "project documents panel");
  await until(() => evaluate(`[...(${panel}).querySelectorAll('select option')].some(option => option.textContent === "Zhixu 示例工作区")`), "demo workspace");
  await evaluate(`(() => {
    const select = (${panel}).querySelector("select");
    select.value = [...select.options].find(option => option.textContent === "Zhixu 示例工作区").value;
    select.dispatchEvent(new Event("change", { bubbles: true }));
  })()`);
  await until(() => evaluate(`${items}.length >= 2`), "demo document items");

  const entrance = await evaluate(`(() => {
    const panel = ${panel};
    const first = panel.firstElementChild;
    return {
      panelMotion: panel.classList.contains("motion-stagger"),
      firstAnimation: getComputedStyle(first).animationName,
      firstDuration: getComputedStyle(first).animationDuration,
      documentAnimations: document.getAnimations().map(animation => ({
        name: animation.animationName,
        state: animation.playState,
      })),
    };
  })()`);
  assert.equal(entrance.panelMotion, true);
  assert.equal(entrance.firstAnimation, "motion-fade-in-up");
  assert.equal(entrance.firstDuration, "0.22s");

  const item = `${items}[1]`;
  const beforeHover = await evaluate(`new DOMMatrixReadOnly(getComputedStyle(${item}).transform).m41`);
  await forceHover('[data-testid="project-document-list-item"]', 1);
  await delay(260);
  const afterHover = await evaluate(`new DOMMatrixReadOnly(getComputedStyle(${item}).transform).m41`);
  const hoverStyle = await evaluate(`(() => {
    const element = ${item};
    const style = getComputedStyle(element);
    return {
      className: element.className,
      matchesHover: element.matches(":hover"),
      reducedMotion: matchMedia("(prefers-reduced-motion: reduce)").matches,
      backgroundColor: style.backgroundColor,
      borderColor: style.borderColor,
      transform: style.transform,
      translate: style.translate,
      transitionProperty: style.transitionProperty,
      transitionDuration: style.transitionDuration,
    };
  })()`);
  console.log(JSON.stringify({ beforeHover, afterHover, hoverStyle }, null, 2));
  assert.equal(beforeHover, 0);
  assert.equal(afterHover, 2);

  await click(`${items}[0]`, "open first document");
  await until(() => evaluate(`!!(${detail})`), "document detail");
  const detailAnimation = await evaluate(`(() => ({
    name: getComputedStyle(${detail}).animationName,
    duration: getComputedStyle(${detail}).animationDuration,
  }))()`);
  assert.equal(detailAnimation.name, "motion-fade-in-up");
  assert.equal(detailAnimation.duration, "0.2s");

  await send("Emulation.setEmulatedMedia", {
    media: "",
    features: [{ name: "prefers-reduced-motion", value: "reduce" }],
  });
  await delay(80);
  const reduced = await evaluate(`(() => ({
    reducedMotion: matchMedia("(prefers-reduced-motion: reduce)").matches,
    panelAnimation: getComputedStyle((${panel}).firstElementChild).animationName,
    detailAnimation: getComputedStyle(${detail}).animationName,
    itemTransitionProperty: getComputedStyle(${item}).transitionProperty,
    itemTransitionDuration: getComputedStyle(${item}).transitionDuration,
    itemOffset: new DOMMatrixReadOnly(getComputedStyle(${item}).transform).m41,
  }))()`);
  assert.equal(reduced.reducedMotion, true);
  assert.equal(reduced.panelAnimation, "none");
  assert.equal(reduced.detailAnimation, "none");
  assert.equal(reduced.itemTransitionProperty, "none");
  assert.equal(reduced.itemOffset, 0);

  await send("Emulation.setEmulatedMedia", {
    media: "",
    features: [{ name: "prefers-reduced-motion", value: "no-preference" }],
  });
  await delay(300);
  const { data } = await send("Page.captureScreenshot", { format: "png" });
  await writeFile(path.join(output, "project-documents-motion.png"), Buffer.from(data, "base64"));

  assert.deepEqual(exceptions, []);
  console.log(JSON.stringify({ entrance, beforeHover, afterHover, detailAnimation, reduced, exceptions }, null, 2));
} finally {
  socket?.close();
  browser.kill();
  await shutdown;
  await rm(profile, { recursive: true, force: true });
}
