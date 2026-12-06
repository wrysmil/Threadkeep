"""Stable WebSocket/HTTP dispatcher for WebUI settings domains."""

from __future__ import annotations

import asyncio
import html
import json
from collections.abc import Awaitable, Callable, Mapping
from typing import Any, cast

from websockets.http11 import Request as WsRequest
from websockets.http11 import Response

from threadkeep.agent.tools.image_generation import request_image_generation_reload
from threadkeep.agent.tools.mcp_oauth import MCP_OAUTH_CALLBACK_PATH
from threadkeep.api.runtime import ApiRuntime, api_runtime_paths
from threadkeep.bus.queue import MessageBus
from threadkeep.channels.registry import load_channel_plugin
from threadkeep.channels.validation import validate_channel_config
from threadkeep.memory.reload import request_memory_reload
from threadkeep.pairing import approve_code, deny_code, list_pending
from threadkeep.webui import agents_routes as agents_domain
from threadkeep.webui import identity_routes as identity_domain
from threadkeep.webui import knowledge_routes as knowledge_domain
from threadkeep.webui import memory_routes as memory_domain
from threadkeep.webui import settings_capabilities as capability_domain
from threadkeep.webui import settings_contracts as contracts
from threadkeep.webui import settings_models as model_domain
from threadkeep.webui import settings_system as system_domain
from threadkeep.webui import subagent_execution_routes as subagent_execution_domain
from threadkeep.webui import teams_routes as teams_domain
from threadkeep.webui import trajectory_routes as trajectory_domain
from threadkeep.webui import writing_collab_routes as writing_collab_domain
from threadkeep.webui import writing_routes as writing_domain
from threadkeep.webui.agents_routes import AgentSettingsOperations
from threadkeep.webui.cli_apps_api import cli_apps_action, cli_apps_payload
from threadkeep.webui.http_utils import http_response as _http_response
from threadkeep.webui.http_utils import is_local_browser_request as _is_local_browser_request
from threadkeep.webui.identity_routes import IdentitySettingsOperations
from threadkeep.webui.knowledge_api import KnowledgeApi
from threadkeep.webui.mcp_oauth_api import McpOAuthManager
from threadkeep.webui.mcp_presets_api import (
    ensure_mcp_oauth_server,
    mcp_presets_settings_action,
)
from threadkeep.webui.memory_routes import MemorySettingsOperations
from threadkeep.webui.settings_api import (
    complete_oauth_provider,
    create_model_configuration,
    create_provider_settings,
    decorate_settings_payload,
    delete_model_configuration,
    login_oauth_provider,
    logout_oauth_provider,
    migrate_model_configurations,
    provider_models_payload,
    settings_payload,
    settings_usage_payload,
    update_agent_settings,
    update_api_settings,
    update_image_generation_settings,
    update_model_call_order,
    update_model_configuration,
    update_network_safety_settings,
    update_provider_settings,
    update_transcription_settings,
    update_web_search_settings,
)
from threadkeep.webui.settings_contracts import (
    QueryParams,
    SettingsRequest,
    SettingsRouteResult,
    WebUISettingsError,
)
from threadkeep.webui.settings_services import WebUISettingsServices
from threadkeep.webui.subagent_execution_routes import SubagentExecutionSettingsOperations
from threadkeep.webui.teams_routes import TeamSettingsOperations
from threadkeep.webui.threadkeep_features_api import (
    threadkeep_feature_instance_target,
    threadkeep_features_action,
    threadkeep_features_payload,
)
from threadkeep.webui.version_check import check_for_update
from threadkeep.webui.writing_collab_routes import WritingCollabSettingsOperations
from threadkeep.webui.writing_routes import WritingSettingsOperations

_WEBUI_MUTATION_PAYLOAD_ATTR = "_threadkeep_webui_mutation_payload"
_WEBUI_MUTATION_REQUEST_ATTR = "_threadkeep_webui_mutation_request"
_WEBUI_MUTATION_CALLER_ATTR = "_threadkeep_webui_mutation_caller_chats"
_CHANNEL_CONNECT_ACTIONS = frozenset({"start", "poll", "cancel"})
_MCP_OAUTH_CALLBACK_URL_MAX_BYTES = 8 * 1024
_MCP_RELOAD_TIMEOUT_SECONDS = 15.0
_query_first = contracts.query_first


def _channel_connect_route(path: str) -> tuple[str, str] | None:
    prefix = "/api/settings/channels/"
    if not path.startswith(prefix):
        return None
    parts = path.removeprefix(prefix).split("/")
    if (
        len(parts) != 3
        or parts[1] != "connect"
        or parts[2] not in _CHANNEL_CONNECT_ACTIONS
    ):
        return None
    channel_name = parts[0].strip()
    return (channel_name, parts[2]) if channel_name else None


_MCP_PRESET_ACTIONS_BY_PATH = {
    "/api/settings/mcp-presets/enable": "enable",
    "/api/settings/mcp-presets/disable": "disable",
    "/api/settings/mcp-presets/remove": "remove",
    "/api/settings/mcp-presets/test": "test",
    "/api/settings/mcp-presets/reconnect": "reconnect",
    "/api/settings/mcp-presets/custom": "custom",
    "/api/settings/mcp-presets/import": "import",
    "/api/settings/mcp-presets/import-cursor": "import-cursor",
    "/api/settings/mcp-presets/tools": "tools",
}

_MODEL_ROUTES = {
    "/api/settings/update": "agent-update",
    "/api/settings/model-configurations/create": "model-create",
    "/api/settings/model-configurations/update": "model-update",
    "/api/settings/model-configurations/delete": "model-delete",
    "/api/settings/model-configurations/migrate": "models-migrate",
    "/api/settings/model-call-order/update": "call-order-update",
    "/api/settings/provider/update": "provider-update",
    "/api/settings/provider/create": "provider-create",
    "/api/settings/provider-models": "provider-models",
    "/api/settings/provider/oauth-login": "oauth-login",
    "/api/settings/provider/oauth-login/complete": "oauth-complete",
    "/api/settings/provider/oauth-logout": "oauth-logout",
}

_CAPABILITY_ROUTES = {
    "/api/settings/web-search/update": "web-search-update",
    "/api/settings/api-service": "api-status",
    "/api/settings/api-service/start": "api-start",
    "/api/settings/api-service/stop": "api-stop",
    "/api/settings/image-generation/update": "image-update",
    "/api/settings/transcription/update": "transcription-update",
    "/api/settings/network-safety/update": "network-update",
}

_SYSTEM_ROUTES = {
    "/api/settings/cli-apps": "cli-list",
    "/api/settings/cli-apps/install": "cli-install",
    "/api/settings/cli-apps/update": "cli-update",
    "/api/settings/cli-apps/uninstall": "cli-uninstall",
    "/api/settings/cli-apps/test": "cli-test",
    "/api/settings/threadkeep-features": "features-list",
    "/api/settings/threadkeep-features/enable": "features-enable",
    "/api/settings/threadkeep-features/disable": "features-disable",
    "/api/settings/channels/validate": "channel-validate",
    "/api/settings/channels/configure": "channel-configure",
    "/api/settings/pairing": "pairing-list",
    "/api/settings/pairing/approve": "pairing-approve",
    "/api/settings/pairing/deny": "pairing-deny",
    "/api/settings/mcp-presets": "mcp-list",
    "/api/settings/version-check": "version-check",
    # 知识中心（spec §13.1）：读动作走认证 HTTP GET；工作区作用域由
    # ``KnowledgeServices``（已认证上下文）决定，payload 只能收窄不能扩权。
    **knowledge_domain.READ_PATHS,
    **knowledge_domain.WRITE_PATHS,
    "/api/settings/memory/spaces": "memory-spaces",
    "/api/settings/memory/spaces/create": "memory-space-create",
    "/api/settings/memory/spaces/update": "memory-space-update",
    "/api/settings/memory/spaces/transfer-overflow": "memory-space-transfer-overflow",
    "/api/settings/memory/documents": "memory-documents",
    "/api/settings/memory/documents/get": "memory-document-get",
    "/api/settings/memory/documents/create": "memory-document-create",
    "/api/settings/memory/documents/update": "memory-document-update",
    "/api/settings/memory/documents/archive": "memory-document-archive",
    "/api/settings/memory/documents/restore": "memory-document-restore",
    "/api/settings/memory/documents/export": "memory-document-export",
    "/api/settings/memory/suggestions": "memory-suggestions",
    "/api/settings/memory/suggestions/run": "memory-review-run",
    "/api/settings/memory/suggestions/accept": "memory-suggestion-accept",
    "/api/settings/memory/suggestions/reject": "memory-suggestion-reject",
    # 🆕 增量 3：技能进化
    "/api/settings/memory/skills": "memory-skills",
    "/api/settings/memory/skills/versions": "memory-skill-versions",
    "/api/settings/memory/skills/capture": "memory-skill-capture",
    "/api/settings/memory/skills/suggest": "memory-skill-suggest",
    "/api/settings/memory/skills/backtest": "memory-skill-backtest",
    "/api/settings/memory/skills/adopt": "memory-skill-adopt",
    "/api/settings/memory/skills/rollback": "memory-skill-rollback",
    # 🆕 增量 4：记忆空间合并
    "/api/settings/memory/spaces/merge": "memory-space-merge",
    "/api/settings/memory/spaces/merges": "memory-space-merges",
    "/api/settings/memory/spaces/merge/revert": "memory-space-merge-revert",
    "/api/settings/memory/memories": "memory-list",
    "/api/settings/memory/memories/search": "memory-search",
    "/api/settings/memory/memories/get": "memory-get",
    "/api/settings/memory/memories/create": "memory-create",
    "/api/settings/memory/memories/update": "memory-update",
    "/api/settings/memory/memories/delete": "memory-delete",
    "/api/settings/memory/episodes": "episode-list",
    "/api/settings/memory/episodes/get": "episode-get",
    "/api/settings/memory/episodes/update": "episode-update",
    "/api/settings/memory/episodes/delete": "episode-delete",
    "/api/settings/memory/scratchpad": "scratchpad-get",
    "/api/settings/memory/scratchpad/save": "scratchpad-save",
    "/api/settings/memory/stats": "memory-stats",
    "/api/settings/memory/vector/reindex": "vector-reindex",
    "/api/settings/memory/vector/sync": "vector-sync",
    "/api/settings/memory/refresh-md": "memory-refresh-md",  # 🆕 WU-4
    "/api/settings/memory/memory-md/content": "memory-get-md-content",  # 🆕 WU-6
    "/api/settings/identity/files": "identity-list-files",
    "/api/settings/identity/file": "identity-read-file",
    "/api/settings/identity/file/save": "identity-write-file",
    "/api/settings/identity/reload": "identity-reload",
    "/api/settings/identity/presets": "identity-list-presets",
    "/api/settings/identity/persona": "identity-get-active-persona",
    "/api/settings/identity/persona/set": "identity-set-active-persona",
    "/api/settings/agents": "agents-list",
    "/api/settings/agents/catalog": "agents-catalog",
    # 写路径也在这里登记：WS mutation 只是把 action 翻译成路径，最终仍要
    # 经 _route() 落到 agents handler，漏登记会 404（与 identity/memory 同理）。
    "/api/settings/agents/save": "agents-save",
    "/api/settings/agents/delete": "agents-delete",
    "/api/settings/agents/reset": "agents-reset",
    "/api/settings/agents/visibility": "agents-visibility",
    # Agent Team（契约 §3）：读走认证 HTTP，写走 WS 白名单，动作名与 TS 客户端逐字一致。
    "/api/settings/teams": "teams-list",
    "/api/settings/teams/detail": "teams-detail",
    "/api/settings/teams/revisions": "teams-revisions",
    "/api/settings/teams/save": "teams-save",
    "/api/settings/teams/archive": "teams-archive",
    "/api/settings/teams/clone": "teams-clone",
    # 运行查询/控制（契约 §5）：三个读走认证 HTTP，三个写走 WS 白名单。
    "/api/team-runs": "team-runs-list",
    "/api/team-runs/detail": "team-run-detail",
    "/api/team-runs/events": "team-run-events",
    "/api/team-runs/cancel": "team-run-cancel",
    "/api/team-tasks/cancel": "team-task-cancel",
    "/api/team-runs/retry": "team-run-retry",
    # 写作域两套动作名统一取点号（契约 §4）：article.list 既是 WS 动作名也是
    # 领域动作名。写路径同样要在这里登记，最终仍经 _route() 落到 writing handler。
    "/api/writing/articles": "article.list",
    "/api/writing/articles/get": "article.get",
    "/api/writing/articles/create": "article.create",
    "/api/writing/articles/save": "article.save",
    "/api/writing/articles/duplicate": "article.duplicate",
    "/api/writing/articles/delete": "article.delete",
    "/api/writing/articles/undo": "writing.undo_change",
    # 协作域（契约 §3）：两个读走认证 HTTP GET，七个写走 WS 白名单；九个动作名
    # 同样取点号并逐字登记，漏一条即 404。
    **writing_collab_domain.WRITING_COLLAB_ROUTE_PATHS,
    **{
        path: f"mcp-{action}"
        for path, action in _MCP_PRESET_ACTIONS_BY_PATH.items()
    },
}

_MEMORY_MUTATION_PATHS = frozenset({
    "/api/settings/memory/memories/create",
    "/api/settings/memory/memories/update",
    "/api/settings/memory/memories/delete",
    "/api/settings/memory/spaces/create",
    "/api/settings/memory/spaces/update",
    "/api/settings/memory/spaces/transfer-overflow",
    "/api/settings/memory/documents/create",
    "/api/settings/memory/documents/update",
    "/api/settings/memory/documents/archive",
    "/api/settings/memory/documents/restore",
    "/api/settings/memory/suggestions/run",
    "/api/settings/memory/suggestions/accept",
    "/api/settings/memory/suggestions/reject",
    "/api/settings/memory/skills/capture",
    "/api/settings/memory/skills/suggest",
    "/api/settings/memory/skills/backtest",
    "/api/settings/memory/skills/adopt",
    "/api/settings/memory/skills/rollback",
    "/api/settings/memory/spaces/merge",
    "/api/settings/memory/spaces/merge/revert",
    "/api/settings/memory/episodes/update",
    "/api/settings/memory/episodes/delete",
    "/api/settings/memory/scratchpad/save",
    "/api/settings/memory/vector/reindex",
    "/api/settings/memory/vector/sync",
    "/api/settings/memory/refresh-md",  # 🆕 WU-4
})

_IDENTITY_MUTATION_PATHS = frozenset({
    "/api/settings/identity/file/save",
    "/api/settings/identity/reload",
    "/api/settings/identity/persona/set",
})

_AGENTS_MUTATION_PATHS = frozenset({
    "/api/settings/agents/save",
    "/api/settings/agents/delete",
    "/api/settings/agents/reset",
    "/api/settings/agents/visibility",
})

# 契约 §3：团队写动作（保存/归档/复制）全部 WS-only；三个读路径不在其中。
_TEAMS_MUTATION_PATHS = frozenset({
    "/api/settings/teams/save",
    "/api/settings/teams/archive",
    "/api/settings/teams/clone",
    # 契约 §5：运行级控制同样是写动作，只走已认证 WS 的 requestMutation。
    "/api/team-runs/cancel",
    "/api/team-tasks/cancel",
    "/api/team-runs/retry",
})

# 契约 §5：四条写作写路径全部 WS-only，HTTP 直连必须被 405 拒掉。
_WRITING_MUTATION_PATHS = frozenset({
    "/api/writing/articles/create",
    "/api/writing/articles/save",
    "/api/writing/articles/duplicate",
    "/api/writing/articles/delete",
    "/api/writing/articles/undo",
})

# 契约 §3：协作域七条写路径同样 WS-only；两个读路径不在其中。path→action 的唯一
# 真相源是 writing_collab_routes，这里只做别名，防止两处手抄漂移。
_WRITING_COLLAB_MUTATION_PATHS = writing_collab_domain.WRITING_COLLAB_MUTATION_PATHS

# 知识中心写动作（spec §13.1）：path→action 的唯一真相源是 knowledge_routes，
# 这里只取写路径集合，避免与 ws_http 的 WS 动作表手抄漂移。
_KNOWLEDGE_MUTATION_PATHS = frozenset(knowledge_domain.WRITE_PATHS)

_SETTINGS_MUTATION_PATHS = frozenset({
    "/api/settings/update",
    "/api/settings/model-configurations/create",
    "/api/settings/model-configurations/update",
    "/api/settings/model-configurations/delete",
    "/api/settings/model-configurations/migrate",
    "/api/settings/model-call-order/update",
    "/api/settings/provider/update",
    "/api/settings/provider/create",
    "/api/settings/provider/oauth-login",
    "/api/settings/provider/oauth-login/complete",
    "/api/settings/provider/oauth-logout",
    "/api/settings/web-search/update",
    "/api/settings/api-service/start",
    "/api/settings/api-service/stop",
    "/api/settings/image-generation/update",
    "/api/settings/transcription/update",
    "/api/settings/network-safety/update",
    "/api/settings/cli-apps/install",
    "/api/settings/cli-apps/update",
    "/api/settings/cli-apps/uninstall",
    "/api/settings/cli-apps/test",
    "/api/settings/threadkeep-features/enable",
    "/api/settings/threadkeep-features/disable",
    "/api/settings/channels/validate",
    "/api/settings/channels/configure",
    "/api/settings/pairing/approve",
    "/api/settings/pairing/deny",
    "/api/settings/mcp-oauth/start",
    "/api/settings/mcp-oauth/complete",
    "/api/settings/mcp-oauth/cancel",
    *_MCP_PRESET_ACTIONS_BY_PATH,
    *_MEMORY_MUTATION_PATHS,
    *_IDENTITY_MUTATION_PATHS,
    *_AGENTS_MUTATION_PATHS,
    *_TEAMS_MUTATION_PATHS,
    *_WRITING_MUTATION_PATHS,
    *_WRITING_COLLAB_MUTATION_PATHS,
    *_KNOWLEDGE_MUTATION_PATHS,
})


def _mutation_payload(request: WsRequest) -> dict[str, Any] | None:
    payload = getattr(request, _WEBUI_MUTATION_PAYLOAD_ATTR, None)
    if not isinstance(payload, dict):
        return None
    return cast(dict[str, Any], payload)


def _mutation_caller_chats(request: WsRequest) -> tuple[str, ...]:
    """这次 mutation 的调用方挂在哪些聊天上；没经过 WS 的入口一律空集合。

    空集合不表示「随便」，而表示**无法证明归属**——需要归属的域（团队运行控制）必须因此拒绝。
    """
    chats = getattr(request, _WEBUI_MUTATION_CALLER_ATTR, None)
    if not isinstance(chats, tuple):
        return ()
    return tuple(chat for chat in cast(tuple[Any, ...], chats) if isinstance(chat, str) and chat)


def _query_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if value is None:
        return ""
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    return str(value)


def _payload_query(payload: dict[str, Any]) -> QueryParams:
    return {
        key: [_query_value(value)]
        for key, value in payload.items()
        if key
        and key not in {"authorization_response", "channel", "values"}
    }


def _null_memory_operations() -> MemorySettingsOperations:
    """Fallback operations so the memory domain still responds when the
    gateway hasn't injected a real store yet (everything returns 503)."""

    def _unavailable(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        raise WebUISettingsError("memory service is not configured", status=503)

    return MemorySettingsOperations(
        list_memories=_unavailable,
        search_memories=_unavailable,
        fetch_memory=_unavailable,
        list_episodes=_unavailable,
        fetch_episode=_unavailable,
        fetch_scratchpad=_unavailable,
        fetch_stats=_unavailable,
        create_memory=_unavailable,
        update_memory=_unavailable,
        delete_memory=_unavailable,
        update_episode=_unavailable,
        delete_episode=_unavailable,
        save_scratchpad=_unavailable,
        reindex_vector=_unavailable,
        sync_vector=_unavailable,
        refresh_memory_md=_unavailable,  # 🆕 WU-4
        get_memory_md_content=_unavailable,  # 🆕 WU-6
        list_memories_by_session=_unavailable,
    )


def _null_identity_operations() -> IdentitySettingsOperations:
    """Fallback operations so the identity domain still responds when the
    gateway hasn't injected a real workspace yet (everything returns 503)."""

    def _unavailable(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        raise WebUISettingsError("identity service is not configured", status=503)

    return IdentitySettingsOperations(
        list_files=_unavailable,
        read_file=_unavailable,
        write_file=_unavailable,
        reload=_unavailable,
        list_presets=_unavailable,
        get_active_persona=_unavailable,
        set_active_persona=_unavailable,
    )


def _null_agents_operations() -> AgentSettingsOperations:
    """Fallback operations so the agents domain still responds when the
    gateway hasn't injected a real workspace yet (everything returns 503)."""

    def _unavailable(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        raise WebUISettingsError("agent service is not configured", status=503)

    return AgentSettingsOperations(
        list_profiles=_unavailable,
        save_profile=_unavailable,
        delete_profile=_unavailable,
        reset_profile=_unavailable,
        set_visibility=_unavailable,
        list_catalog=_unavailable,
    )


def _null_writing_operations() -> WritingSettingsOperations:
    """Fallback operations so the writing domain still responds when the
    gateway hasn't injected a real article store yet (everything returns 503)."""

    def _unavailable(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        raise WebUISettingsError("writing service is not configured", status=503)

    return WritingSettingsOperations(
        list_articles=_unavailable,
        fetch_article=_unavailable,
        create_article=_unavailable,
        save_article=_unavailable,
        duplicate_article=_unavailable,
        delete_article=_unavailable,
        undo_change=_unavailable,
    )


def _null_writing_collab_operations() -> WritingCollabSettingsOperations:
    """协作域未装配时的兜底：可读的 503（契约 §4 ``writing collaboration service
    is not configured``），而不是 dispatch 深处的一次 AttributeError。"""

    def _unavailable(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        raise WebUISettingsError(
            "writing collaboration service is not configured", status=503,
        )

    async def _async_unavailable(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        raise WebUISettingsError(
            "writing collaboration service is not configured", status=503,
        )

    return WritingCollabSettingsOperations(
        get_collaboration=_unavailable,
        get_artifact=_unavailable,
        start=_async_unavailable,
        reply=_async_unavailable,
        confirm=_unavailable,
        cancel=_async_unavailable,
        retry=_async_unavailable,
        apply=_unavailable,
        undo=_unavailable,
    )


def _null_team_operations() -> TeamSettingsOperations:
    """gateway 还没注入 TeamService 时的兜底：响亮的 503，而不是 dispatch 深处的一次 AttributeError。"""

    def _unavailable(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        raise WebUISettingsError("team service is not configured", status=503)

    async def _async_unavailable(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        raise WebUISettingsError("team service is not configured", status=503)

    return TeamSettingsOperations(
        list_teams=_unavailable,
        get_detail=_unavailable,
        list_revisions=_unavailable,
        save_team=_unavailable,
        archive_team=_unavailable,
        clone_team=_unavailable,
        list_runs=_unavailable,
        run_detail=_unavailable,
        run_events=_unavailable,
        cancel_run=_async_unavailable,
        cancel_task=_async_unavailable,
        retry_run=_async_unavailable,
    )


class WebUISettingsRouter:
    """Authenticate and dispatch settings requests to transport-neutral domains."""

    def __init__(
        self,
        *,
        settings: WebUISettingsServices,
        bus: MessageBus,
        logger: Any,
        check_api_token: Callable[[WsRequest], bool],
        parse_query: Callable[[str], QueryParams],
        json_response: Callable[[dict[str, Any]], Response],
        error_response: Callable[[int, str | None], Response],
        runtime_surface: str,
        runtime_capabilities: dict[str, Any],
        channel_feature_action: Callable[..., Any] | None = None,
        channel_runtime_status: Callable[[], dict[str, Any]] | None = None,
        mcp_runtime_status: Callable[[], Mapping[str, str]] | None = None,
        mcp_reload: Callable[[], Awaitable[dict[str, Any]]] | None = None,
        mcp_oauth_redirect_uri: Callable[[WsRequest], str] | None = None,
        memory_operations: MemorySettingsOperations | None = None,
        identity_operations: IdentitySettingsOperations | None = None,
        agents_operations: AgentSettingsOperations | None = None,
        team_operations: TeamSettingsOperations | None = None,
        writing_operations: WritingSettingsOperations | None = None,
        writing_collab_operations: WritingCollabSettingsOperations | None = None,
        subagent_execution_operations: SubagentExecutionSettingsOperations | None = None,
        knowledge_operations: KnowledgeApi | None = None,
    ) -> None:
        self.settings = settings
        self.bus = bus
        self.logger = logger
        self._check_api_token = check_api_token
        self._parse_query = parse_query
        self._json_response = json_response
        self._error_response = error_response
        self._runtime_surface = runtime_surface
        self._runtime_capabilities = runtime_capabilities
        self._channel_feature_action = channel_feature_action
        self._channel_runtime_status = channel_runtime_status
        self._mcp_runtime_status = mcp_runtime_status
        self._mcp_reload = mcp_reload
        self._mcp_oauth_redirect_uri = mcp_oauth_redirect_uri
        self._mcp_oauth = McpOAuthManager()
        self._restart_sections: set[str] = set()
        self._models = model_domain.ModelSettingsHandler(settings, logger)
        self._capabilities = capability_domain.CapabilitySettingsHandler(
            settings,
            logger,
        )
        self._system = system_domain.SystemSettingsHandler(settings, logger)
        self._memory = memory_domain.MemorySettingsHandler(
            memory_operations if memory_operations is not None else _null_memory_operations()
        )
        self._identity = identity_domain.IdentitySettingsHandler(
            identity_operations
            if identity_operations is not None
            else _null_identity_operations()
        )
        self._agents = agents_domain.AgentSettingsHandler(
            agents_operations
            if agents_operations is not None
            else _null_agents_operations()
        )
        self._writing = writing_domain.WritingSettingsHandler(
            writing_operations
            if writing_operations is not None
            else _null_writing_operations()
        )
        self._writing_collab = writing_collab_domain.WritingCollabSettingsHandler(
            writing_collab_operations
            if writing_collab_operations is not None
            else _null_writing_collab_operations()
        )
        self._teams = teams_domain.TeamSettingsHandler(
            team_operations if team_operations is not None else _null_team_operations()
        )
        self._subagent_executions = subagent_execution_domain.SubagentExecutionSettingsHandler(
            subagent_execution_operations
            if subagent_execution_operations is not None
            else subagent_execution_domain.build_subagent_execution_operations(None)
        )
        if knowledge_operations is None:
            from threadkeep.webui.knowledge_services import KnowledgeServices

            knowledge_operations = KnowledgeApi(KnowledgeServices())
        self._knowledge = knowledge_operations
        if subagent_execution_operations is not None:
            self._runtime_capabilities["subagentExecutionEventsV1"] = True
        self._trajectory: trajectory_domain.TrajectorySettingsHandler | None = None

    def configure_trajectory_operations(
        self,
        operations: trajectory_domain.TrajectoryOperations | None,
    ) -> None:
        """Attach the trajectory read adapter after the gateway wires its service."""
        self._trajectory = (
            trajectory_domain.TrajectorySettingsHandler(operations)
            if operations is not None
            else None
        )
        if operations is not None:
            self._runtime_capabilities["trajectoryViewV1"] = True
            self._runtime_capabilities["trajectoryEventsV1"] = True

    def configure_subagent_execution_operations(
        self,
        operations: SubagentExecutionSettingsOperations | None,
    ) -> None:
        """Attach the workspace ledger after GatewayHTTPHandler construction."""
        self._subagent_executions = subagent_execution_domain.SubagentExecutionSettingsHandler(
            operations
            if operations is not None
            else subagent_execution_domain.build_subagent_execution_operations(None)
        )
        if operations is not None:
            self._runtime_capabilities["subagentExecutionEventsV1"] = True

    async def dispatch(
        self,
        connection: Any,
        request: WsRequest,
        path: str,
    ) -> Response | None:
        if self.is_mutation_path(path) and not getattr(
            request,
            _WEBUI_MUTATION_REQUEST_ATTR,
            False,
        ):
            return self._error_response(
                405,
                "WebUI mutations require an authenticated WebSocket",
            )
        if path == MCP_OAUTH_CALLBACK_PATH:
            return self._handle_mcp_oauth_callback(request)
        if path == "/api/settings/mcp-oauth/start":
            return await self._handle_mcp_oauth_start(request)
        if path == "/api/settings/mcp-oauth/status":
            return await self._handle_mcp_oauth_status(request)
        if path == "/api/settings/mcp-oauth/complete":
            return self._handle_mcp_oauth_complete(request)
        if path == "/api/settings/mcp-oauth/cancel":
            return await self._handle_mcp_oauth_cancel(request)

        route = self._route(path)
        if route is None:
            return None
        if not self._authorized(request):
            return self._unauthorized()
        if route == ("root", "settings"):
            return await asyncio.to_thread(self._handle_settings)
        if route == ("root", "usage"):
            return await asyncio.to_thread(self._handle_settings_usage)

        domain, action = route
        if domain in {"subagent", "trajectory"} and str(
            getattr(request, "method", "GET"),
        ).upper() != "GET":
            return self._error_response(405, "trajectory and execution queries require GET")
        domain_request = self._domain_request(
            connection,
            request,
            needs_local_browser=(
                action in {
                    "api-start",
                    "features-enable",
                    "channel-configure",
                    "channel-connect",
                }
            ),
        )
        if domain == "models":
            result = await self._models.handle(
                action,
                domain_request,
                self._model_operations(),
            )
        elif domain == "capabilities":
            result = await self._capabilities.handle(
                action,
                domain_request,
                self._capability_operations(),
            )
        elif action in knowledge_domain.ACTION_NAMES:
            knowledge_payload = self._knowledge_payload(domain_request)
            try:
                knowledge_result = await asyncio.to_thread(
                    self._knowledge.handle,
                    action,
                    knowledge_payload,
                )
            except knowledge_domain.KnowledgeRouteError as exc:
                return self._error_response(exc.status, exc.message)
            return self._json_response(knowledge_result)
        elif action in memory_domain.MEMORY_ACTION_NAMES:
            # Memory lives under the system route table; route it to its own
            # transport-neutral handler with the injected operations.
            result = await asyncio.to_thread(
                lambda: self._memory.handle(action, domain_request),
            )
        elif action in identity_domain.IDENTITY_ACTION_NAMES:
            # Identity lives under the system route table too; like memory it
            # gets its own transport-neutral handler with injected operations.
            result = await asyncio.to_thread(
                lambda: self._identity.handle(action, domain_request),
            )
        elif action in agents_domain.AGENTS_ACTION_NAMES:
            # 与 identity/memory 同构：独立的传输无关 handler + 注入的 operations。
            result = await asyncio.to_thread(
                lambda: self._agents.handle(action, domain_request),
            )
        elif action in writing_collab_domain.WRITING_COLLAB_CONTROL_ACTION_NAMES:
            # 协作控制动作要在事件循环上叫停/叫醒在场批次句柄，包进 to_thread 就永远
            # 叫不醒（与 teams 控制动作同构，契约 §3）。
            result = await self._writing_collab.handle_control(action, domain_request)
        elif action in writing_domain.WRITING_ACTION_NAMES:
            # 写作域同样是 stdlib sqlite3 + threading.Lock（阻塞），不能跑在事件循环里。
            result = await asyncio.to_thread(
                lambda: self._writing.handle(action, domain_request),
            )
        elif action in writing_collab_domain.WRITING_COLLAB_ACTION_NAMES:
            # 协作域的其余动作是阻塞 SQLite 短事务，走 to_thread（契约 §2）。
            result = await asyncio.to_thread(
                lambda: self._writing_collab.handle(action, domain_request),
            )
        elif action in teams_domain.TEAMS_CONTROL_ACTION_NAMES:
            # 取消/重试要在事件循环上叫醒在场的 TeamRunHandle，包进 to_thread 就永远
            # 叫不醒了（见 threadkeep/teams/runs.py）。
            result = await self._teams.handle_control(action, domain_request)
        elif action in teams_domain.TEAMS_ACTION_NAMES:
            # 团队域同样是阻塞 SQLite，短事务走 to_thread（契约 §2）。
            result = await asyncio.to_thread(
                lambda: self._teams.handle(action, domain_request),
            )
        elif action in subagent_execution_domain.SUBAGENT_EXECUTION_ACTION_NAMES:
            # 执行账本同样是阻塞 SQLite；HTTP 适配器只做只读短事务。
            matched = subagent_execution_domain.match_route(path)
            invocation_id = matched[1] if matched is not None else None
            result = await asyncio.to_thread(
                lambda: self._subagent_executions.handle(
                    action, domain_request, invocation_id=invocation_id,
                ),
            )
        elif action in trajectory_domain.TRAJECTORY_ACTION_NAMES:
            handler = self._trajectory
            if handler is None:
                result = contracts.SettingsRouteResult.failure(
                    404, "TRAJECTORY_NOT_FOUND: trajectory is not enabled",
                )
            else:
                matched = trajectory_domain.match_route(path)
                params = matched[1] if matched is not None else None
                result = await asyncio.to_thread(
                    lambda: handler.handle(
                        action, domain_request, params=params,
                    ),
                )
        else:
            channel_connect = _channel_connect_route(path)
            result = await self._system.handle(
                action,
                domain_request,
                self._system_operations(),
                channel_name=(channel_connect[0] if channel_connect else None),
                connect_action=(channel_connect[1] if channel_connect else None),
            )
        return self._render_result(result)

    @staticmethod
    def is_mutation_path(path: str) -> bool:
        return path in _SETTINGS_MUTATION_PATHS or _channel_connect_route(path) is not None

    @staticmethod
    def _route(path: str) -> tuple[str, str] | None:
        if path == "/api/settings":
            return "root", "settings"
        if path == "/api/settings/usage":
            return "root", "usage"
        if action := _MODEL_ROUTES.get(path):
            return "models", action
        if action := _CAPABILITY_ROUTES.get(path):
            return "capabilities", action
        if action := _SYSTEM_ROUTES.get(path):
            return "system", action
        if matched := subagent_execution_domain.match_route(path):
            return "subagent", matched[0]
        if matched := trajectory_domain.match_route(path):
            return "trajectory", matched[0]
        if _channel_connect_route(path) is not None:
            return "system", "channel-connect"
        return None

    def _query(self, request: WsRequest) -> QueryParams:
        payload = _mutation_payload(request)
        if payload is not None:
            return _payload_query(payload)
        return self._parse_query(request.path)

    @staticmethod
    def _knowledge_payload(request: SettingsRequest) -> dict[str, Any]:
        """GET 查询参数与 mutation payload 合并；payload 优先。"""
        payload: dict[str, Any] = {
            key: values[0] for key, values in request.query.items() if values
        }
        if request.payload:
            payload.update(request.payload)
        return payload

    def _domain_request(
        self,
        connection: Any,
        request: WsRequest,
        *,
        needs_local_browser: bool,
    ) -> SettingsRequest:
        return SettingsRequest(
            query=self._query(request),
            payload=_mutation_payload(request),
            local_browser=(
                _is_local_browser_request(connection, request.headers)
                if needs_local_browser
                else False
            ),
            caller_chats=_mutation_caller_chats(request),
        )

    def _authorized(self, request: WsRequest) -> bool:
        return self._check_api_token(request)

    def _unauthorized(self) -> Response:
        return self._error_response(401, "Unauthorized")

    def _with_restart_state(
        self,
        payload: dict[str, Any],
        *,
        section: str | None = None,
    ) -> dict[str, Any]:
        if section and payload.get("requires_restart"):
            self._restart_sections.add(section)
        sections = sorted(self._restart_sections)
        updated = dict(payload)
        if sections:
            updated["requires_restart"] = True
        return decorate_settings_payload(
            updated,
            surface=self._runtime_surface,
            runtime_capability_overrides=self._runtime_capabilities,
            restart_required_sections=sections,
        )

    def _render_result(self, result: SettingsRouteResult) -> Response:
        if result.error is not None:
            return self._error_response(result.status, result.error)
        assert result.payload is not None
        payload = result.payload
        if result.clear_restart_section:
            self._restart_sections.discard(result.clear_restart_section)
        if result.decorate_restart:
            if result.restart_payload_key:
                nested = payload.get(result.restart_payload_key)
                if isinstance(nested, dict):
                    payload = dict(payload)
                    payload[result.restart_payload_key] = self._with_restart_state(
                        cast(dict[str, Any], nested),
                        section=result.restart_section,
                    )
            else:
                payload = self._with_restart_state(
                    payload,
                    section=result.restart_section,
                )
        return self._json_response(payload)

    def _handle_settings(self) -> Response:
        return self._json_response(
            self._with_restart_state(
                self.settings.read(
                    settings_payload,
                    surface=self._runtime_surface,
                    runtime_capability_overrides=self._runtime_capabilities,
                )
            )
        )

    def _handle_settings_usage(self) -> Response:
        return self._json_response(self.settings.read(settings_usage_payload))

    def _model_operations(self) -> model_domain.ModelSettingsOperations:
        return model_domain.ModelSettingsOperations(
            update_agent=update_agent_settings,
            create_model=create_model_configuration,
            update_model=update_model_configuration,
            delete_model=delete_model_configuration,
            migrate_models=migrate_model_configurations,
            update_call_order=update_model_call_order,
            update_provider=update_provider_settings,
            create_provider=create_provider_settings,
            provider_models=provider_models_payload,
            oauth_login=login_oauth_provider,
            oauth_complete=complete_oauth_provider,
            oauth_logout=logout_oauth_provider,
            apply_image_runtime_change=self._apply_image_generation_runtime_change_result,
            reload_memory=lambda: request_memory_reload(self.bus),
        )

    def _capability_operations(
        self,
    ) -> capability_domain.CapabilitySettingsOperations:
        return capability_domain.CapabilitySettingsOperations(
            update_web_search=update_web_search_settings,
            update_api=update_api_settings,
            update_image=update_image_generation_settings,
            update_transcription=update_transcription_settings,
            update_network=update_network_safety_settings,
            threadkeep_features_action=threadkeep_features_action,
            api_runtime=self._api_runtime,
            reload_image=lambda: request_image_generation_reload(self.bus),
        )

    def _system_operations(self) -> system_domain.SystemSettingsOperations:
        return system_domain.SystemSettingsOperations(
            cli_apps_payload=cli_apps_payload,
            cli_apps_action=cli_apps_action,
            threadkeep_features_payload=threadkeep_features_payload,
            threadkeep_features_action=threadkeep_features_action,
            threadkeep_feature_instance_target=threadkeep_feature_instance_target,
            validate_channel_config=validate_channel_config,
            load_channel_plugin=load_channel_plugin,
            list_pending=list_pending,
            approve_code=approve_code,
            deny_code=deny_code,
            mcp_presets_action=mcp_presets_settings_action,
            reload_mcp=self._reload_mcp_runtime,
            mcp_runtime_status=self._mcp_runtime_status,
            check_for_update=check_for_update,
            channel_feature_action=self._channel_feature_action,
            channel_runtime_status=self._channel_runtime_status,
        )

    async def _apply_image_generation_runtime_change_result(
        self,
        payload: dict[str, Any],
    ) -> tuple[dict[str, Any], bool]:
        return await self._capabilities.apply_image_runtime_change(
            payload,
            lambda: request_image_generation_reload(self.bus),
        )

    async def _reload_mcp_runtime(self) -> dict[str, Any]:
        if self._mcp_reload is None:
            return {
                "ok": False,
                "message": "MCP runtime reload is unavailable. Restart threadkeep to apply changes.",
                "requires_restart": True,
            }
        try:
            return await asyncio.wait_for(
                self._mcp_reload(),
                timeout=_MCP_RELOAD_TIMEOUT_SECONDS,
            )
        except asyncio.TimeoutError:
            return {
                "ok": False,
                "message": "MCP hot reload timed out. Restart threadkeep to pick up changes.",
                "requires_restart": True,
            }
        except Exception as exc:
            self.logger.exception("MCP hot reload failed")
            return {
                "ok": False,
                "message": "MCP hot reload failed. Restart threadkeep to pick up changes.",
                "requires_restart": True,
                "error": str(exc),
            }

    def _parse_mcp_settings_query(self, request: WsRequest) -> QueryParams:
        return self._query(request)

    def _api_runtime(self) -> ApiRuntime:
        return ApiRuntime(paths=api_runtime_paths(self.settings.config.path))

    def _save_channel_config_values(
        self,
        name: str,
        raw_values: dict[str, Any],
        instance_id: str = "default",
    ) -> list[str]:
        return self.settings.config.update(
            lambda config: system_domain.save_channel_config_values(
                config,
                name,
                raw_values,
                instance_id,
                load_channel_plugin=load_channel_plugin,
            )
        )

    _coerce_channel_value = staticmethod(system_domain.coerce_channel_value)
    _assign_channel_config_value = staticmethod(
        system_domain.assign_channel_config_value
    )

    def _threadkeep_features_payload(self) -> dict[str, Any]:
        return threadkeep_features_payload(config_path=self.settings.config.path)

    def _threadkeep_features_action(
        self,
        action: str,
        query: QueryParams,
        *,
        allow_install: bool = True,
    ) -> dict[str, Any]:
        return self.settings.mutate(
            threadkeep_features_action,
            action,
            query,
            allow_install=allow_install,
        )

    def _allow_feature_package_install(
        self,
        connection: Any,
        request: WsRequest,
    ) -> bool:
        domain_request = self._domain_request(
            connection,
            request,
            needs_local_browser=True,
        )
        return self._system.allow_feature_package_install(domain_request)

    async def _handle_mcp_oauth_start(self, request: WsRequest) -> Response:
        if not self._authorized(request):
            return self._unauthorized()
        if self._mcp_oauth_redirect_uri is None:
            return self._error_response(500, "MCP OAuth callback is not configured")
        query = self._parse_mcp_settings_query(request)
        try:
            name, cfg = await asyncio.to_thread(
                self.settings.mutate,
                ensure_mcp_oauth_server,
                query,
            )
            redirect_uri = self._mcp_oauth_redirect_uri(request)
            reset = (_query_first(query, "reset") or "").lower() in {"1", "true", "yes"}
            payload = await self._mcp_oauth.start(
                name,
                cfg,
                redirect_uri,
                reload_mcp=self._reload_mcp_runtime,
                reset_credentials=reset,
            )
        except Exception as exc:
            return self._mcp_oauth_error_response(exc, action="start")
        return self._json_response(payload)

    async def _handle_mcp_oauth_status(self, request: WsRequest) -> Response:
        if not self._authorized(request):
            return self._unauthorized()
        flow_id = (_query_first(self._query(request), "flow_id") or "").strip()
        if not flow_id:
            return self._error_response(400, "missing MCP OAuth flow ID")
        try:
            payload = await self._mcp_oauth.status(flow_id)
        except Exception as exc:
            return self._mcp_oauth_error_response(exc, action="status")
        return self._json_response(payload)

    def _handle_mcp_oauth_complete(self, request: WsRequest) -> Response:
        if not self._authorized(request):
            return self._unauthorized()
        query = self._query(request)
        flow_id = (_query_first(query, "flow_id") or "").strip()
        if not flow_id:
            return self._error_response(400, "missing MCP OAuth flow ID")
        callback_url = (_query_first(query, "callback_url") or "").strip()
        if not callback_url:
            return self._error_response(400, "Paste the complete callback URL to continue")
        if len(callback_url.encode("utf-8")) > _MCP_OAUTH_CALLBACK_URL_MAX_BYTES:
            return self._error_response(400, "The MCP OAuth callback URL is too long")
        try:
            payload = self._mcp_oauth.submit_callback_url(
                flow_id=flow_id,
                callback_url=callback_url,
            )
        except Exception as exc:
            return self._mcp_oauth_error_response(exc, action="complete")
        return self._json_response(payload)

    async def _handle_mcp_oauth_cancel(self, request: WsRequest) -> Response:
        if not self._authorized(request):
            return self._unauthorized()
        flow_id = (_query_first(self._query(request), "flow_id") or "").strip()
        if not flow_id:
            return self._error_response(400, "missing MCP OAuth flow ID")
        try:
            payload = await self._mcp_oauth.cancel(flow_id)
        except Exception as exc:
            return self._mcp_oauth_error_response(exc, action="cancel")
        return self._json_response(payload)

    def _handle_mcp_oauth_callback(self, request: WsRequest) -> Response:
        query = self._query(request)
        state = (_query_first(query, "state") or "").strip()
        if not state:
            return self._mcp_oauth_callback_page(
                ok=False,
                message="This authorization request is missing its security state.",
                status=400,
            )
        try:
            name = self._mcp_oauth.submit_callback(
                state=state,
                code=_query_first(query, "code"),
                error=_query_first(query, "error"),
            )
        except Exception as exc:
            status = int(getattr(exc, "status", 400))
            message = str(getattr(exc, "message", "Could not complete MCP authorization"))
            return self._mcp_oauth_callback_page(ok=False, message=message, status=status)
        return self._mcp_oauth_callback_page(
            ok=True,
            message=f"Authorization received for {name}. Return to threadkeep to finish connecting.",
        )

    def _mcp_oauth_error_response(self, exc: Exception, *, action: str) -> Response:
        raw_status = getattr(exc, "status", 500)
        status = raw_status if isinstance(raw_status, int) and 400 <= raw_status <= 599 else 500
        if status >= 500:
            self.logger.exception("MCP OAuth '{}' failed", action)
            message = f"MCP OAuth {action} failed"
        else:
            raw_message = getattr(exc, "message", None)
            message = raw_message if isinstance(raw_message, str) else "MCP OAuth request failed"
        return self._error_response(status, message)

    @staticmethod
    def _mcp_oauth_callback_page(
        *,
        ok: bool,
        message: str,
        status: int = 200,
    ) -> Response:
        title = "Authorization received" if ok else "Connection failed"
        safe_title = html.escape(title)
        safe_message = html.escape(message)
        close_script = "<script>setTimeout(() => window.close(), 700)</script>" if ok else ""
        body = (
            "<!doctype html><html><head><meta charset='utf-8'>"
            "<meta name='viewport' content='width=device-width,initial-scale=1'>"
            f"<title>{safe_title}</title><style>"
            "body{font:16px system-ui;margin:0;min-height:100vh;display:grid;place-items:center;"
            "background:#f7f7f6;color:#171717}.card{max-width:34rem;margin:2rem;padding:2rem;"
            "border:1px solid #ddd;border-radius:16px;background:white}h1{font-size:1.35rem}"
            "p{line-height:1.55;color:#555}</style></head><body><main class='card'>"
            f"<h1>{safe_title}</h1><p>{safe_message}</p></main>{close_script}</body></html>"
        ).encode("utf-8")
        return _http_response(
            body,
            status=status,
            content_type="text/html; charset=utf-8",
            extra_headers=[
                ("Cache-Control", "no-store"),
                ("Referrer-Policy", "no-referrer"),
                (
                    "Content-Security-Policy",
                    "default-src 'none'; base-uri 'none'; form-action 'none'; "
                    "frame-ancestors 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'",
                ),
            ],
        )
