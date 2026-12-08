"use strict";

// Launch electron with the right env per mode: node scripts/run.cjs [start|dev|smoke]
const { spawnSync } = require("child_process");
const path = require("path");

const mode = process.argv[2] || "start";
const env = { ...process.env };
if (mode === "dev") env.MIRA_DESKTOP_DEV = "1";
if (mode === "smoke") env.MIRA_SMOKE = "1";

// 必须清掉 ELECTRON_RUN_AS_NODE：宿主（如 Electron 系的 IDE/Agent 宿主）常注入该变量，
// 一旦继承下来，Electron 会以纯 Node 模式启动，require("electron") 只返回二进制路径字符串，
// app 变成 undefined，桌面壳在 requestSingleInstanceLock 处直接崩。
delete env.ELECTRON_RUN_AS_NODE;

const electronBin = path.join(
  __dirname,
  "..",
  "node_modules",
  ".bin",
  process.platform === "win32" ? "electron.cmd" : "electron",
);

const r = spawnSync(electronBin, [path.join(__dirname, "..")], {
  stdio: "inherit",
  env,
  shell: process.platform === "win32",
});
process.exit(r.status == null ? 1 : r.status);
