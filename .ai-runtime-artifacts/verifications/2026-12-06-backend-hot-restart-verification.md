# 后端代码热重启（边改边用）验证记录

- 日期：2026-12-06
- 分支：`dev-backend-hot-restart`（base `2ce6914`）
- 工作目录：`.agents/worktrees/dev-backend-hot-restart`

## 改动文件
- 新增 `threadkeep/cli/dev_reload.py`：异步监听 `threadkeep/**/*.py`，可注入 `awatch`，debounce（默认 0.6s，`THREADKEEP_DEV_RELOAD_DEBOUNCE` 覆盖），`stop_event` 退出，回调收到相对路径集合。
- 修改 `threadkeep/cli/webui.py`：新增 `_start_backend_reload_task` / `_py_compile_ok` / `_threadkeep_package_root`；两处 `--dev` 分支接入后台 task；restart 走 `run_in_executor`；py_compile 预检；失败/风暴保护保留进程。
- 新增 `tests/cli/test_dev_reload.py`：过滤、去抖、stop_event、env 覆盖、相对路径去重。

## 验收对照
- ruff check（3 文件）：All checks passed。
- pytest `tests/cli/test_dev_reload.py`：10 passed。
- pytest 连同 `test_gateway_runtime.py`：20 passed（无回归）。
- 语法错误保护：`_py_compile_ok(good)=True`、`_py_compile_ok(bad)=False`（坏文件含 `def f(:`）。
- 非阻塞：0.5s 阻塞 restart 放在 `run_in_executor`，期间 loop 正常 tick（20 次）。
- 仅后台 gateway 启用：`status.launch_mode != "background"` 打印提示并跳过。

## 未做（环境所限）
- 未真实起 `threadkeep webui --dev` 跑端到端（需浏览器/前端构建），以单测 + 小脚本覆盖核心逻辑。
- 未跑 basedpyright（未在工作流强制，ruff 已过）。

## 复审修复（线程/loop 边界）
- 修复：`_start_backend_reload_task` 曾用 `asyncio.ensure_future`，但调用链是同步 typer 命令（无运行 loop）→ 真机 `RuntimeError`。改为 `start_backend_reload_thread()`：daemon thread + `asyncio.run(_run())` 自建 loop；用 `threading.Event` 跨线程停止，线程内 `call_soon_threadsafe` 桥接为 `asyncio.Event`；返回 `BackendReloadHandle.stop(timeout)`，调用处 `finally` 改为 stop+join。
- debounce 改为「首批→sleep(debounce)→短窗口 drain 一次合并」的健壮收敛，避免取消 `__anext__` 后不可续的问题（fake 用 queue 模拟 watchfiles 真实行为验证）。
- 新增线程边界单测：同步上下文（无 loop）不抛 RuntimeError、能收变更、能 stop 退出；独立小脚本同样验证。
- ruff：All checks passed；pytest（dev_reload + gateway_runtime）：22 passed。
