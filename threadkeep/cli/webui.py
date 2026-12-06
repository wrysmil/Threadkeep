"""WebUI CLI command."""

from __future__ import annotations

import asyncio
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING

import typer
from pydantic import ValidationError
from rich.console import Console

from threadkeep.cli import terminal as cli_terminal
from threadkeep.cli.runtime_config import (
    _load_runtime_config,
    _print_config_error,
    _print_runtime_config_validation_error,
    _provider_setup_error,
)
from threadkeep.cli.webui_support import (
    _attach_to_background_gateway,
    _confirm_webui_action,
    _ensure_local_webui_channel,
    _gateway_health_bind_note,
    _gateway_health_ready,
    _gateway_health_url,
    _gateway_instance_command,
    _host_for_local_browser,
    _load_webui_setup_config,
    _open_webui_browser,
    _prepare_webui_bundle_for_gateway,
    _print_foreground_port_conflict,
    _resolve_webui_config_path,
    _tcp_endpoint_reachable,
    _warn_webui_bind_scope,
    _webui_browser_url,
    _webui_build_mode_for_interactive,
    _webui_display_url,
    _webui_endpoint_reachable,
)
from threadkeep.config.paths import get_workspace_path
from threadkeep.utils.helpers import sync_workspace_templates
from threadkeep.webui.dev import (
    WebUIDevError,
    WebUIDevServer,
    run_webui_dev_server,
    webui_dev_browser_url,
    webui_dev_proxy_target,
)

if TYPE_CHECKING:
    from threadkeep.gateway import GatewayRuntime, GatewayStartOptions

console = Console()

# Restart storm protection: if more than _STORM_MAX restarts land within
# _STORM_WINDOW_S seconds, reloads are throttled with an extra cooldown.
_STORM_WINDOW_S = 5.0
_STORM_MAX = 3


def _threadkeep_package_root() -> Path:
    """Return the on-disk ``threadkeep/`` package directory to watch."""
    import threadkeep

    return Path(threadkeep.__file__).resolve(strict=False).parent


def _py_compile_ok(path: Path) -> tuple[bool, str]:
    """Return ``(ok, stderr)`` for a ``python -m py_compile`` precheck."""
    try:
        proc = subprocess.run(
            [sys.executable, "-m", "py_compile", str(path)],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return False, str(exc)
    return proc.returncode == 0, proc.stderr.strip()


def _start_backend_reload_task(
    runtime: GatewayRuntime,
    options: GatewayStartOptions,
    console: Console,
) -> asyncio.Task[None] | None:
    """Start a background task that reloads the gateway on backend source changes.

    Only active when the gateway is a managed background process. Foreground
    gateways are owned elsewhere and are left untouched.
    """
    from threadkeep.cli.dev_reload import watch_backend_sources

    status = runtime.status()
    if status.launch_mode != "background":
        console.print(
            "[yellow]后端源码热重启未启用：当前 gateway 不是后台进程"
            "（launch_mode={}）。[/yellow]".format(status.launch_mode)
        )
        return None

    root = _threadkeep_package_root()
    stop_event = asyncio.Event()
    restart_times: list[float] = []

    async def _run() -> None:
        loop = asyncio.get_running_loop()

        async def _restart(relpaths: set[str]) -> None:
            # Syntax-error guard: never stop the running gateway for broken code.
            bad: list[str] = []
            for rel in sorted(relpaths):
                full = root / rel
                if not full.exists():
                    continue
                ok, stderr = _py_compile_ok(full)
                if not ok:
                    bad.append(rel)
                    console.print(f"[red]语法错误：{rel} 编译失败，跳过本次重启。[/red]")
                    if stderr:
                        console.print(f"[dim]{stderr}[/dim]")
            if bad:
                console.print("[yellow]语法错误，跳过重启，gateway 保持运行。[/yellow]")
                return

            # Restart storm protection: throttle bursts within a short window.
            now = loop.time()
            restart_times[:] = [t for t in restart_times if now - t < _STORM_WINDOW_S]
            if len(restart_times) >= _STORM_MAX:
                console.print(
                    "[yellow]短时间内重启过于频繁，已跳过本次以冷却（文件可能仍在写入）。[/yellow]"
                )
                return
            restart_times.append(now)

            if not runtime.status().running:
                console.print("[yellow]gateway 未在运行，跳过本次重启。[/yellow]")
                return
            console.print("[cyan]正在重启 gateway 以加载后端变更…[/cyan]")
            try:
                result = await loop.run_in_executor(
                    None,
                    lambda: runtime.restart(options, timeout_s=20),
                )
            except Exception as exc:  # noqa: BLE001 - keep launcher alive
                console.print(f"[yellow]重启 gateway 时出错：{exc}[/yellow]")
                return
            if result.ok:
                console.print("[green]✓[/green] gateway 已重启，后端变更已生效。")
            else:
                console.print(
                    f"[yellow]gateway 重启未成功：{result.message}。"
                    "已保留当前进程，不做进一步操作。[/yellow]"
                )

        def on_reload(relpaths: set[str]) -> None:
            task = asyncio.ensure_future(_restart(relpaths))
            reload_tasks.add(task)
            task.add_done_callback(reload_tasks.discard)

        reload_tasks: set[asyncio.Task[None]] = set()
        try:
            await watch_backend_sources(root, on_reload, stop_event=stop_event)
        except asyncio.CancelledError:
            raise
        finally:
            stop_event.set()
            for t in list(reload_tasks):
                t.cancel()

    console.print(
        "[cyan]后端源码热重启已启用：保存 threadkeep/ 下任意 .py 将自动重启 gateway。[/cyan]"
    )
    return asyncio.ensure_future(_run())



def _wait_with_existing_foreground_gateway(
    gateway_host: str,
    gateway_port: int,
    dev_server: WebUIDevServer,
) -> None:
    """Keep a Vite sidecar alive without taking ownership of an external gateway."""
    import time

    console.print(
        "[dim]Vite is attached to the existing foreground gateway. "
        "Press Ctrl+C to stop Vite; the gateway will keep running.[/dim]"
    )
    try:
        while True:
            dev_server.ensure_running()
            if not _gateway_health_ready(gateway_host, gateway_port):
                break
            time.sleep(0.5)
    except KeyboardInterrupt:
        console.print("\n[yellow]Stopping the WebUI dev server.[/yellow]")


def webui(
    port: int | None = typer.Option(None, "--port", "-p", help="WebUI port"),
    gateway_port: int | None = typer.Option(
        None,
        "--gateway-port",
        help="Gateway health port",
    ),
    workspace: str | None = typer.Option(None, "--workspace", "-w", help="Workspace directory"),
    config: str | None = typer.Option(None, "--config", "-c", help="Path to config file"),
    background: bool = typer.Option(
        False,
        "--background",
        help="Deprecated; use `threadkeep gateway --background`",
    ),
    dev: bool = typer.Option(
        False,
        "--dev",
        help="Run the Vite development server with live frontend updates",
    ),
    no_open: bool = typer.Option(False, "--no-open", help="Do not open a browser"),
    yes: bool = typer.Option(
        False,
        "--yes",
        "-y",
        help="Apply safe local WebUI defaults without prompting",
    ),
) -> None:
    """Prepare the local WebUI, start the gateway, and open the browser workbench."""
    from threadkeep.config.loader import resolve_config_env_vars, save_config
    from threadkeep.gateway import (
        GatewayClientLease,
        GatewayInstance,
        GatewayRuntime,
    )

    cli_terminal._ensure_interactive_tty_mode()
    config_path = _resolve_webui_config_path(config)
    if background:
        import shlex

        command = ["threadkeep", "gateway", "--background", "--config", str(config_path)]
        if workspace:
            command.extend(
                ["--workspace", str(Path(workspace).expanduser().resolve(strict=False))]
            )
        console.print(
            "[red]`threadkeep webui --background` no longer owns gateway lifecycle.[/red]"
        )
        console.print("Start the persistent gateway explicitly, then open the WebUI:")
        console.print("  [cyan]" + " ".join(shlex.quote(part) for part in command) + "[/cyan]")
        console.print(
            "  [cyan]threadkeep webui --config " + shlex.quote(str(config_path)) + "[/cyan]"
        )
        raise typer.Exit(1)
    created_config = not config_path.exists()
    if created_config:
        console.print(f"[yellow]No config found at {config_path}.[/yellow]")
        _confirm_webui_action("Create a threadkeep config and workspace now?", yes=yes)

    setup_config = _load_webui_setup_config(config_path)
    if workspace:
        setup_config.agents.defaults.workspace = workspace

    try:
        resolved_setup_config = resolve_config_env_vars(
            setup_config.model_copy(deep=True),
            config_path=config_path,
        )
    except ValueError as exc:
        _print_config_error(exc)
        raise typer.Exit(1) from exc

    provider_error = _provider_setup_error(resolved_setup_config)
    if provider_error:
        console.print(f"[yellow]Model setup is incomplete: {provider_error}[/yellow]")
        console.print("Configure a provider and model in WebUI Settings → Models.")

    try:
        changed_webui, generated_bootstrap_secret = _ensure_local_webui_channel(
            setup_config,
            port=port,
            yes=yes,
        )
        _warn_webui_bind_scope(setup_config)
        webui_url = _webui_browser_url(setup_config)
    except ValidationError as exc:
        retry_command = f'threadkeep webui --config "{config_path}"'
        _print_runtime_config_validation_error(
            exc,
            config_path=config_path,
            summary="WebUI configuration is invalid.",
            path_prefix=("channels", "websocket"),
            retry_command=retry_command,
        )
        raise typer.Exit(1) from exc
    except ValueError as exc:
        console.print(f"[red]Error: invalid WebUI channel config: {exc}[/red]")
        raise typer.Exit(1) from exc

    if created_config or provider_error or changed_webui or workspace:
        save_config(setup_config, config_path)
        console.print(f"[green]✓[/green] Saved config: {config_path}")

    workspace_path = get_workspace_path(setup_config.workspace_path)
    workspace_path.mkdir(parents=True, exist_ok=True)
    sync_workspace_templates(workspace_path)

    runtime_config = _load_runtime_config(str(config_path), workspace)
    effective_gateway_port = gateway_port if gateway_port is not None else runtime_config.gateway.port

    dev_browser_url = webui_dev_browser_url(webui_url) if dev else None
    console.print()
    if dev_browser_url:
        console.print(f"WebUI dev: [cyan]{_webui_display_url(dev_browser_url)}[/cyan]")
        console.print(f"WebUI gateway: [cyan]{_webui_display_url(webui_url)}[/cyan]")
    else:
        console.print(f"WebUI: [cyan]{_webui_display_url(webui_url)}[/cyan]")
    gateway_health_url = _gateway_health_url(
        runtime_config.gateway.host,
        effective_gateway_port,
    )
    console.print(
        f"Gateway health: [cyan]{gateway_health_url}[/cyan]"
        f"{_gateway_health_bind_note(runtime_config.gateway.host)}"
    )
    if no_open:
        console.print("[dim]Browser opening disabled by --no-open.[/dim]")
        if generated_bootstrap_secret:
            console.print(
                "[yellow]A WebUI bootstrap secret was generated and saved in this config.[/yellow]"
            )
            console.print(
                "[dim]Open the WebUI and enter channels.websocket.tokenIssueSecret from "
                f"{config_path}, or rerun without --no-open to open the authenticated URL.[/dim]"
            )

    if not dev:
        webui_bundle_mode = _webui_build_mode_for_interactive(yes=yes)
        _prepare_webui_bundle_for_gateway(runtime_config, mode=webui_bundle_mode)

    instance = GatewayInstance.resolve(
        config_path=config_path,
        workspace=workspace,
    )
    runtime = GatewayRuntime(paths=instance.paths)
    start_options = instance.start_options(port=effective_gateway_port)

    def ensure_shared_gateway(*, client_lease: GatewayClientLease) -> None:
        """Start or refresh the one managed gateway shared by local clients."""
        result = client_lease.ensure_on_demand_gateway(start_options)
        restarted = False
        restart_attempted = False
        if not result.ok and result.message == "gateway_already_running" and changed_webui:
            restart_attempted = True
            console.print("[yellow]WebUI config changed; restarting the background gateway.[/yellow]")
            result = runtime.restart(start_options, timeout_s=20)
            restarted = result.ok
        if not result.ok and (restart_attempted or result.message != "gateway_already_running"):
            action = "restarted" if restart_attempted else "started"
            console.print(f"[yellow]Gateway was not {action}: {result.message}[/yellow]")
            console.print(f"Logs: {result.status.log_path}")
            raise typer.Exit(1)
        if restarted:
            console.print("[green]Gateway restarted in the background.[/green]")
        elif result.ok:
            console.print("[green]Gateway started in the background.[/green]")
        else:
            console.print("[yellow]Gateway is already running in the background.[/yellow]")

    def print_shared_gateway_controls() -> None:
        console.print(
            "Manage this instance: "
            f"[cyan]{_gateway_instance_command('status', config_path=config_path, workspace=workspace)}[/cyan]"
        )
        console.print(
            "View logs: "
            f"[cyan]{_gateway_instance_command('logs', config_path=config_path, workspace=workspace)}[/cyan]"
        )
        console.print("[dim]Closing the browser does not stop channels or automations.[/dim]")
        console.print(
            "Stop threadkeep: "
            f"[cyan]{_gateway_instance_command('stop', config_path=config_path, workspace=workspace)}[/cyan]"
        )

    gateway_ready = _gateway_health_ready(runtime_config.gateway.host, effective_gateway_port)
    webui_ready = _webui_endpoint_reachable(webui_url)
    if gateway_ready and webui_ready:
        lease = GatewayClientLease(runtime, kind="webui")
        lease.acquire()
        try:
            if changed_webui and runtime.status().running:
                ensure_shared_gateway(client_lease=lease)
                gateway_ready = _gateway_health_ready(
                    runtime_config.gateway.host,
                    effective_gateway_port,
                )
                webui_ready = _webui_endpoint_reachable(webui_url)
                if not gateway_ready or not webui_ready:
                    console.print("[red]Gateway did not become ready after the config update.[/red]")
                    raise typer.Exit(1)
            console.print(
                "[yellow]Gateway is already running; attaching to the existing WebUI.[/yellow]"
            )
            if not dev:
                console.print(
                    "Restart the gateway if you need it to pick up local source changes: "
                    f"[cyan]{_gateway_instance_command('restart', config_path=config_path, workspace=workspace)}[/cyan]"
                )
                if not no_open:
                    _open_webui_browser(webui_url, wait=False)
                if runtime.status().running:
                    _attach_to_background_gateway(runtime)
                else:
                    console.print(
                        "[yellow]This gateway is controlled by another foreground command. "
                        "Stop it from that terminal.[/yellow]"
                    )
                return

            try:
                assert dev_browser_url is not None
                with run_webui_dev_server(
                    target_url=webui_dev_proxy_target(webui_url),
                    browser_url=dev_browser_url,
                    output=lambda message: console.print(f"[green]✓[/green] {message}"),
                ) as dev_server:
                    if not no_open:
                        _open_webui_browser(dev_browser_url, wait=False)
                    if runtime.status().running:
                        reload_task = _start_backend_reload_task(runtime, start_options, console)
                        try:
                            _attach_to_background_gateway(
                                runtime,
                                poll_hook=dev_server.ensure_running,
                            )
                        finally:
                            if reload_task is not None:
                                reload_task.cancel()
                    else:
                        _wait_with_existing_foreground_gateway(
                            runtime_config.gateway.host,
                            effective_gateway_port,
                            dev_server,
                        )
            except WebUIDevError as exc:
                console.print(f"[red]Error: {exc}[/red]")
                raise typer.Exit(1) from exc
            return
        finally:
            lease.release(wait_for_stop=False)

    gateway_port_taken = gateway_ready or _tcp_endpoint_reachable(
        _host_for_local_browser(runtime_config.gateway.host),
        effective_gateway_port,
    )
    webui_port_taken = webui_ready
    if gateway_port_taken or webui_port_taken:
        _print_foreground_port_conflict(
            webui_url=webui_url,
            gateway_host=runtime_config.gateway.host,
            gateway_port=effective_gateway_port,
        )
        raise typer.Exit(1)

    lease = GatewayClientLease(runtime, kind="webui")
    lease.acquire()
    try:
        ensure_shared_gateway(client_lease=lease)
        print_shared_gateway_controls()
        if dev_browser_url:
            dev_proxy_target = webui_dev_proxy_target(webui_url)
            try:
                with run_webui_dev_server(
                    target_url=dev_proxy_target,
                    browser_url=dev_browser_url,
                    output=lambda message: console.print(f"[green]✓[/green] {message}"),
                ) as dev_server:
                    if not no_open:
                        _open_webui_browser(dev_browser_url)
                    reload_task = _start_backend_reload_task(runtime, start_options, console)
                    try:
                        _attach_to_background_gateway(
                            runtime,
                            poll_hook=dev_server.ensure_running,
                        )
                    finally:
                        if reload_task is not None:
                            reload_task.cancel()
            except WebUIDevError as exc:
                console.print(f"[red]Error: {exc}[/red]")
                raise typer.Exit(1) from exc
            return

        if not no_open:
            _open_webui_browser(webui_url)
        _attach_to_background_gateway(runtime)
    finally:
        lease.release(wait_for_stop=False)
