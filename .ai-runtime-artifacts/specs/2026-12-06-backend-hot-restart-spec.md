# 后端代码热重启（边改边用）施工 Spec

- 状态：待执行（交由项目内 Agent 实施）
- 日期：2026-12-06
- 分支建议：`feature/dev-backend-hot-restart`
- 关联痛点：个人 Agent 助手存在 bug，希望「边用边改」——改后端 Python 代码后**无需手动重启**，1~2 秒内自动生效且不丢当前会话。

## 1. 目标与非目标

### 目标（A 层：保存即优雅重启）
- 在 `threadkeep webui --dev` 已提供**前端 Vite 热更新**的基础上，补上**后端 `.py` 变更 → 优雅重启后台 gateway**。
- 重启后：进行中的会话从 `runtime_checkpoint` 恢复（复用现有 `recovery.scan()`），浏览器 WS 自动重连，用户几乎无感。
- 仅监听 `threadkeep/` 包内 `*.py`，避免 tests/scripts/产物误触发。
- 变更去抖（debounce），避免编辑器一次保存触发多次重启。

### 非目标
- **不做**模块级 `importlib` 真·热替换（B 层）。明确排除，避免 asyncio 长任务的不安全状态迁移。
- 不改 agent 核心循环、provider、tool 逻辑。
- 不引入新依赖（`watchfiles` 已在 `pyproject.toml`）。

## 2. 现状事实（已核实，勿重复推断）

- `threadkeep webui --dev`：`threadkeep/cli/webui.py` 内 `run_webui_dev_server(...)` 起 Vite 侧车，同时 gateway 作为**后台进程**由 `GatewayRuntime` 管理；用 `_attach_to_background_gateway(runtime, poll_hook=dev_server.ensure_running)` 挂着镜像日志。见 `webui.py:291-314` 与 `webui.py:336-353`。
- 后台 gateway 支持优雅重启：`GatewayRuntime.restart(options, timeout_s)`，`threadkeep/gateway/runtime.py:394`。它会 stop（带 stop_timeout）再 `_start_background`。**前台模式会拒绝**（返回 `gateway_foreground_restart_required`），故仅在后台进程场景启用。
- 会话不丢：每轮 `sessions.save(session)`；工具密集轮次多次 `save_runtime_checkpoint`（`session/manager.py:1363`、`1977`）。重启后 `recovery.scan()` 提供 Continue。
- 配置热更新已有独立通路：`config/watcher.py` 用 `watchfiles.awatch` 监听 config 文件，`gateway_runtime.py` 内 `watch_config_file(...)`。**本方案复用同一 watchfiles 依赖，但另建模块，不改 config watcher 行为。**
- 已存在的手动提示文案：`webui.py:274-279`「Restart the gateway if you need it to pick up local source changes」——本方案落地后此提示在 `--dev` 时应改为自动。

## 3. 改动清单（最小面）

### 新增：`threadkeep/cli/dev_reload.py`（唯一新文件）
职责：提供异步后端变更监听器，检测到 `threadkeep/**/*.py` 稳定变更后调用回调（回调里做 restart）。

要求实现要点：
- 用 `from watchfiles import awatch, Change` 异步监听仓库根下 `threadkeep/` 目录，`recursive=True`。
- 过滤：仅 `Path(changed).suffix == ".py"` 且路径位于 `threadkeep/` 下；忽略 `__pycache__`、`.pyc`。
- 去抖：收到首批变更后 `await asyncio.sleep(debounce_s)`（默认 0.6s），再读一次是否有新变更；若持续变更则重置窗口（简单实现：收集后 sleep 一次，取最后一次事件时间判断，或直接「变更→sleep→触发」以收敛连续保存）。debounce 默认 0.6s，可通过环境变量 `THREADKEEP_DEV_RELOAD_DEBOUNCE` 覆盖。
- 暴露形如：
  ```python
  async def watch_backend_sources(
      root: Path,
      on_reload: Callable[[set[str]], None],
      *,
      debounce_s: float = 0.6,
      stop_event: asyncio.Event | None = None,
  ) -> None: ...
  ```
  变更收敛后调用 `on_reload(changed_relpaths)`；`stop_event` 置位时退出。
- 全部日志走项目既有 logger（loguru），输出「检测到后端变更：<n> 个文件，准备重启 gateway」。

### 修改 1：`threadkeep/cli/webui.py`（两处 `--dev` 分支）
在 `webui.py:291-314` 与 `webui.py:336-353` 两个 `with run_webui_dev_server(...) as dev_server:` 块内，当 `dev=True` 且 gateway 后台运行时，启动一个后台 task 监听 `watch_backend_sources`；`on_reload` 里调用 `runtime.restart(<start_options>, timeout_s=...)`。
- 复用 `GatewayInstance.start_options(port=..., verbose=...)` 生成 restart 所需 options（与 `gateway restart` 命令同源，见 `cli/gateway.py:301`）。
- 重启失败（如 `gateway_foreground_restart_required` 或 stop 超时）要打印黄色提示并**保留当前进程**，不 crash 整个 launcher；记录错误日志。
- 该 task 与 `_attach_to_background_gateway` 生命周期一致：attach 退出（Ctrl+C）时 cancel task。
- 建议抽一个小 helper：`_start_backend_reload_task(runtime, options, console) -> asyncio.Task`，避免两处重复。

### 修改 2（可选、推荐）：`threadkeep/cli/webui_support.py`
`_attach_to_background_gateway` 已有 `poll_hook`。为减少侵入，可靠做法是**不改** attach，而在 webui.py 里用独立 task + `asyncio.create_task`，attach 的 `poll_hook` 继续只跑 `dev_server.ensure_running`。若实现上选择把 reload 轮询并入 poll_hook，需保证 poll_hook 同步、轻量——因此推荐独立 task（watchfiles 是 async）。**默认不改 webui_support。**

### 文案调整：`threadkeep/cli/webui.py`
- `dev=True` 时不再提示「Restart the gateway...」，改为「后端源码热重启已启用：保存 threadkeep/ 下任意 .py 将自动重启 gateway」。
- 非 dev 路径（`webui.py:274-279`）保留原提示不变。

## 4. 关键约束

1. **仅后台 gateway**：`runtime.status().launch_mode == "background"` 才启用自动重启；前台进程（另一终端跑的 `threadkeep gateway --foreground`）不接管，打印说明并跳过。
2. **重启需落在 asyncio 环境**：`GatewayRuntime.restart` 是同步阻塞的（subprocess + wait）。watchfiles 监听在 event loop 内，直接同步调用会阻塞 loop。**必须用 `await asyncio.get_running_loop().run_in_executor(None, lambda: runtime.restart(options, timeout_s=...))`** 或 `await asyncio.to_thread(...)`。
3. **防抖抖动**：编辑器保存常产生多次写事件；debounce 必须生效，避免「一个 Ctrl+S 重启三遍」。
4. **重启风暴保护**：若 5 秒内已重启过 ≥3 次，追加冷却（例如丢弃或延后），避免文件监听自触发（如日志写入监控目录）造成的循环。注意不要把 `~/.threadkeep` 运行数据目录纳入监听（本方案只监听仓库 `threadkeep/` 包目录，天然规避）。
5. **无效语法保护**：若改出的代码语法错误，restart 会在子进程启动阶段失败。`restart` 失败后应回滚为「保留旧进程」——但旧进程已被 stop。因此实现上应：restart 前可先做一次 `python -m py_compile` 快速校验变更文件（可选增强），校验失败则打印错误**且不 stop**，保持当前进程存活。**推荐实现此预检**，这是「边用边改不出坑」的关键。

## 5. 验收标准

- [ ] `threadkeep webui --dev` 启动后，改 `threadkeep/` 下任意 `.py` 保存 → 约 1~2s 后控制台出现「检测到后端变更→重启 gateway」→ gateway 重启成功 → 浏览器 WS 自动重连。
- [ ] 一个进行中的多轮对话，在中途改代码触发重启后，刷新/重连能通过 Continue 从 checkpoint 继续，历史消息不丢。
- [ ] 一次 Ctrl+S 只触发一次重启（debounce 生效）。
- [ ] 改出语法错误的文件保存 → 控制台报「语法错误，跳过重启，gateway 保持运行」→ 现有进程不受影响。
- [ ] 前台 gateway 场景（另一个终端 `--foreground`）：`webui --dev` 不接管，给出提示，不崩。
- [ ] 非 `--dev` 的 `webui` 行为完全不变（回归）。
- [ ] `ruff check threadkeep/cli/dev_reload.py threadkeep/cli/webui.py` 通过；`basedpyright` 对新文件无报错。
- [ ] 新增单测 `tests/cli/test_dev_reload.py`：用假 awatch / 直接测 debounce 过滤逻辑（把 awatch 做成可注入），覆盖过滤、去抖、stop_event 退出。

## 6. 给实施 Agent 的执行顺序

1. 切分支 `feature/dev-backend-hot-restart`。
2. 新建 `threadkeep/cli/dev_reload.py`（含可注入的 `awatch` 便于测试），先写单测 `tests/cli/test_dev_reload.py` 覆盖过滤/去抖/退出（TDD）。
3. 在 `webui.py` 两处 `--dev` 分支接入 helper（后台 task + `run_in_executor` 调 restart + 预检 py_compile + 失败保留进程）。
4. 调整 dev 文案。
5. 本地手动验证：真实 `threadkeep webui --dev` 跑一遍 §5 全部场景。
6. `ruff` + `basedpyright` + 相关单测全绿。
7. 提交前对照 §5 逐条勾选，附验证记录到 `.ai-runtime-artifacts/verifications/`。

## 7. 风险与回退

- 风险：重启阻塞 event loop → 已用 `run_in_executor` 规避。
- 风险：语法错误导致 gateway 起不来 → 已用 py_compile 预检 + 保留进程规避。
- **风险（审查补充，必修）**：`webui()` 是同步命令，`_attach_to_background_gateway` 是同步阻塞循环，**全程无运行中的 event loop**。监听器不能在同步栈里 `asyncio.ensure_future`（会 `RuntimeError: no current event loop`）。必须让监听跑在**独立后台线程 + `asyncio.run` 自持 loop**，用 `threading.Event` 做跨线程停止信号，退出时 join 短超时。
- 回退：整个能力仅挂在 `--dev` 分支，删除 `dev_reload.py` 与两处接入即可；对生产路径零影响。
