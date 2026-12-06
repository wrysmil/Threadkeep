"""超容转存路由登记：WS 写动作 → HTTP 路径 → memory handler。

导入放在测试内并先加载 ``threadkeep.agent``：settings_routes → teams.leader →
agent 存在既有的循环导入，仅当本文件先于其它 webui 测试被收集时才会暴露。
"""

OVERFLOW_PATH = "/api/settings/memory/spaces/transfer-overflow"


def _routes():
    import threadkeep.agent  # noqa: F401  先完整加载 agent，绕开该循环导入
    from threadkeep.webui.settings_routes import _MEMORY_MUTATION_PATHS, _SYSTEM_ROUTES
    from threadkeep.webui.ws_http import _WEBUI_MUTATION_PATHS

    return _MEMORY_MUTATION_PATHS, _SYSTEM_ROUTES, _WEBUI_MUTATION_PATHS


def test_overflow_path_is_registered_as_write_route() -> None:
    mutation_paths, system_routes, _ws_paths = _routes()
    assert system_routes[OVERFLOW_PATH] == "memory-space-transfer-overflow"
    assert OVERFLOW_PATH in mutation_paths


def test_overflow_ws_action_maps_to_the_path() -> None:
    _mutation_paths, _system_routes, ws_paths = _routes()
    assert ws_paths["memory.space.transferOverflow"] == OVERFLOW_PATH
