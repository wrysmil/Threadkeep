"""Configuration schema using Pydantic."""
from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar, Literal, cast

from pydantic import AliasChoices, ConfigDict, Field, PrivateAttr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from threadkeep.config.timezone import detect_system_timezone
from threadkeep.config_base import Base
from threadkeep.cron.types import CronSchedule
from threadkeep.knowledge.graph.prompts import (
    DEFAULT_GRAPH_EXTRACTION_PROMPT,
    DEFAULT_QUERY_ENTITY_SYSTEM_PROMPT,
    DEFAULT_QUERY_ENTITY_USER_PROMPT,
)
from threadkeep.memory.vector.settings import VectorSettings

if TYPE_CHECKING:
    from threadkeep.agent.tools.cli_apps import CliAppsToolConfig
    from threadkeep.agent.tools.filesystem import FileToolsConfig
    from threadkeep.agent.tools.image_generation import ImageGenerationToolConfig
    from threadkeep.agent.tools.self import MyToolConfig
    from threadkeep.agent.tools.shell import ExecToolConfig
    from threadkeep.agent.tools.web import WebToolsConfig
    from threadkeep.memory.obs import MemoryLogSettings


class ChannelsConfig(Base):
    """Configuration for chat channels.

    Built-in and plugin channel configs are stored as extra fields (dicts).
    Each channel parses its own config in __init__.
    Per-channel "streaming": true enables streaming output (requires send_delta impl).
    """

    model_config = ConfigDict(extra="allow")

    send_progress: bool = True  # stream agent's text progress to the channel
    send_tool_hints: bool = True  # stream tool-call hints (e.g. read_file("…"))
    show_reasoning: bool = True  # surface model reasoning when channel implements it
    extract_document_text: bool = True  # Deprecated and ignored; documents are read on demand
    send_max_retries: int = Field(default=3, ge=0, le=10)  # Max delivery attempts (initial send included)
    transcription_provider: str = "groq"  # Deprecated: use top-level transcription.provider
    transcription_language: str | None = Field(default=None, pattern=r"^[a-z]{2,3}$")  # Deprecated: use top-level transcription.language


class TranscriptionConfig(Base):
    """Cross-channel audio transcription configuration."""

    enabled: bool = True
    provider: str | None = None  # Validated by threadkeep.audio.transcription_registry.
    model: str | None = None
    language: str | None = Field(default=None, pattern=r"^[a-z]{2,3}$")
    max_duration_sec: int = Field(default=120, ge=1, le=600)
    max_upload_mb: int = Field(default=25, ge=1, le=100)


class EvaluationConfig(Base):
    """评估平台（记忆评测）的配置。

    ``passphrase`` 与 WebUI 的 bootstrap secret **解耦**：取消 WebUI 密码后，
    评估服务仍可用自己的口令登录。留空时回退到 WebUI 的 bootstrap secret，
    保持旧配置的可用性。
    """

    passphrase: str = ""


class ConsolidateConfig(Base):
    """每日全库盘账（``memory_consolidate`` job）的配置（P2）。

    与 :class:`DreamConfig` 完全独立：Dream 做 history.jsonl 增量抽取
    （每 2h），本任务扫整个 ``memories`` 表做规则级去重 / 衰减 / 归档
    （每天 1 次）。不要合并两者——Dream 降频会让单次增量放大到截断，
    盘账升频则白烧一轮全表扫描。
    """

    enabled: bool = True  # Register the daily consolidation job on startup
    cron: str = "0 3 * * *"  # Daily 03:00 local time (via agents.defaults.timezone)
    #: 预演开关：True 时只算不写，审计行照记。批量归档是「跑错一次就大范围
    #: 生效」的副作用，谨慎的运维可以先开 dry_run 看一晚报告再放行真跑。
    dry_run: bool = False
    #: 单次盘账时间预算（秒）。超时写 checkpoint 中断，下次运行续跑。
    time_budget_seconds: int = Field(default=1500, ge=30, le=7200)
    #: effective = importance - decay_rate * days 低于该值 → 归档（不删除）。
    archive_threshold: float = Field(default=0.15, ge=0.0, le=1.0)

    def describe_schedule(self) -> str:
        return f"cron {self.cron}"


class DreamConfig(Base):
    """Dream memory consolidation configuration."""

    _HOUR_MS = 3_600_000

    enabled: bool = True  # Register the periodic Dream consolidation job on startup
    interval_h: int = Field(default=2, ge=1)  # Every 2 hours by default
    cron: str | None = Field(
        default=None,
        exclude_if=lambda value: value is None,
    )  # Legacy cron expression override
    model_override: str | None = Field(
        default=None,
        validation_alias=AliasChoices("modelOverride", "model", "model_override"),
    )  # Model preset name for Dream sessions

    def build_schedule(self, timezone: str) -> CronSchedule:
        """Build the runtime schedule, preferring the legacy cron override if present."""
        if self.cron:
            return CronSchedule(kind="cron", expr=self.cron, tz=timezone)
        return CronSchedule(kind="every", every_ms=self.interval_h * self._HOUR_MS)

    def describe_schedule(self) -> str:
        """Return a human-readable summary for logs and startup output."""
        if self.cron:
            return f"cron {self.cron} (legacy)"
        hours = self.interval_h
        return f"every {hours}h"


class InlineFallbackConfig(Base):
    """One inline fallback model configuration."""

    model: str
    provider: str
    max_tokens: int | None = None
    context_window_tokens: int | None = None
    temperature: float | None = None
    reasoning_effort: str | None = None


FallbackCandidate = str | InlineFallbackConfig


class ModelPresetConfig(Base):
    """A named set of model + generation parameters for quick switching."""

    model: str
    provider: str = "auto"
    max_tokens: int = 8192
    context_window_tokens: int = 200_000
    temperature: float = 0.1
    reasoning_effort: str | None = None

    def to_generation_settings(self) -> Any:
        from threadkeep.providers.base import GenerationSettings
        return GenerationSettings(
            temperature=self.temperature,
            max_tokens=self.max_tokens,
            reasoning_effort=self.reasoning_effort,
        )


class MemoryVectorConfig(Base):
    """向量索引配置（spec §5.3）。

    ``embedding_dimensions`` 是**必填语义**字段：openakita 因缺此字段而硬编码
    1024，与 1536 维模型混用直接报维度错（调研文档 §5 缺陷 1）。维度不匹配时
    Chroma 只校验长度、**不报错**，只会让排序全错（R-3），故必须显式。
    """

    embedding_model: str = Field(
        default="BAAI/bge-small-zh-v1.5",
        validation_alias=AliasChoices("embeddingModel", "embedding_model"),
        serialization_alias="embeddingModel",
    )
    embedding_dimensions: int = Field(
        default=512,
        ge=1,
        validation_alias=AliasChoices("embeddingDimensions", "embedding_dimensions"),
        serialization_alias="embeddingDimensions",
    )
    device: Literal["cpu", "cuda"] = "cpu"
    download_source: Literal["auto", "huggingface", "hf-mirror", "modelscope"] = Field(
        default="auto",
        validation_alias=AliasChoices("downloadSource", "download_source"),
        serialization_alias="downloadSource",
    )
    local_model_dir: str = Field(
        default="",
        validation_alias=AliasChoices("localModelDir", "local_model_dir"),
        serialization_alias="localModelDir",
    )  # 空 = 走 model_hub 下载 / HF 缓存
    index_path: str = Field(
        default="",
        validation_alias=AliasChoices("indexPath", "index_path"),
        serialization_alias="indexPath",
    )  # 空 = {workspace}/memory/chromadb
    sync_on_startup: bool = Field(
        default=True,
        validation_alias=AliasChoices("syncOnStartup", "sync_on_startup"),
        serialization_alias="syncOnStartup",
    )
    max_candidates: int = Field(
        default=45,
        ge=1,
        validation_alias=AliasChoices("maxCandidates", "max_candidates"),
        serialization_alias="maxCandidates",
    )  # limit*3 的上限

    def to_vector_settings(self, *, enabled: bool) -> VectorSettings:
        """映射为 ``VectorStore`` 的冻结配置。``enabled`` 由 backend 开关决定。"""
        return VectorSettings(
            enabled=enabled,
            model=self.embedding_model,
            dimensions=self.embedding_dimensions,
            device=self.device,
            download_source=self.download_source,
            local_model_dir=self.local_model_dir,
            index_path=self.index_path,
            sync_on_startup=self.sync_on_startup,
            max_candidates=self.max_candidates,
        )


class MemoryLoggingConfig(Base):
    """记忆链路日志配置（spec 2026-11-02 §2.3）。

    默认开启、默认落盘到 ``<data_dir>/logs/memory.log``；结构化 JSONL 默认关闭，
    测评/脚本需要机器可读证据时再开。开关通过 provider 在运行期读取，改配置
    无需重启（与 ``memory_enabled`` 同一模式）。
    """

    enabled: bool = True  # 总开关：文本与结构化事件都受它控制
    console_level: str = "INFO"  # 事件级别：INFO/DEBUG（大小写不敏感；未知值按 INFO）
    include_content: bool = True  # 关后只记 id/长度，便于脱敏分享
    max_content_chars: int = Field(default=240, ge=40, le=2000)  # 单条正文截断
    max_items: int = Field(default=8, ge=1, le=50)  # 每段明细上限
    file_enabled: bool = True  # 文本日志落盘
    file_path: str = ""  # 空 = <data_dir>/logs/memory.log
    events_enabled: bool = False  # 结构化 JSONL 落盘
    events_path: str = ""  # 空 = <data_dir>/logs/memory-events.jsonl
    rotation: str = "10 MB"  # 文本日志轮转
    retention: str = "7 days"  # 文本日志保留
    events_max_mb: int = Field(default=20, ge=1, le=500)  # 事件文件上限，超限转 .1

    def to_settings(self) -> "MemoryLogSettings":
        """转成运行时快照（obs 模块不反向依赖 schema）。"""
        from threadkeep.memory.obs import MemoryLogSettings

        return MemoryLogSettings(
            enabled=self.enabled,
            console_level=self.console_level.strip().upper() or "INFO",
            include_content=self.include_content,
            max_content_chars=self.max_content_chars,
            max_items=self.max_items,
            file_enabled=self.file_enabled,
            file_path=self.file_path,
            events_enabled=self.events_enabled,
            events_path=self.events_path,
            rotation=self.rotation,
            retention=self.retention,
            events_max_mb=self.events_max_mb,
        )


class TrajectoryConfig(Base):
    """执行轨迹采集配置（spec 2026-11-13）。

    关闭只停止新采集，已有轨迹仍按权限可读；正文模式逐事件边界生效。
    """

    enabled: bool = True
    mode: Literal["off", "metadata", "standard", "raw-chunks"] = "standard"
    retention_days: int = Field(
        default=30,
        ge=1,
        le=365,
        validation_alias=AliasChoices("retentionDays", "retention_days"),
        serialization_alias="retentionDays",
    )
    max_body_mb: int = Field(
        default=8,
        ge=1,
        le=64,
        validation_alias=AliasChoices("maxBodyMb", "max_body_mb"),
        serialization_alias="maxBodyMb",
    )
    max_run_body_mb: int = Field(
        default=100,
        ge=1,
        le=4096,
        validation_alias=AliasChoices("maxRunBodyMb", "max_run_body_mb"),
        serialization_alias="maxRunBodyMb",
    )


class AgentDefaults(Base):
    """Default agent configuration."""

    workspace: str = "~/.threadkeep/workspace"
    model_preset: str | None = None  # Active preset name — takes precedence over fields below
    model: str = "anthropic/claude-opus-4-5"
    provider: str = (
        "auto"  # Provider name (e.g. "anthropic", "openrouter") or "auto" for auto-detection
    )
    max_tokens: int = 8192
    context_window_tokens: int = 200_000
    temperature: float = 0.1
    fallback_models: list[FallbackCandidate] = Field(default_factory=list)
    max_tool_iterations: int = 200
    max_concurrent_subagents: int = Field(default=4, ge=1)
    max_tool_result_chars: int = 16_000
    provider_retry_mode: Literal["standard", "persistent"] = "standard"
    tool_hint_max_length: int = Field(
        default=40,
        ge=20,
        le=500,
        validation_alias=AliasChoices("toolHintMaxLength"),
        serialization_alias="toolHintMaxLength",
    )  # Max characters for tool hint display (e.g. "$ cd …/project && npm test")
    reasoning_effort: str | None = None  # low / medium / high / xhigh / max / adaptive / none — LLM thinking effort; None preserves the provider default
    timezone: str = "UTC"  # Effective IANA timezone, e.g. "Asia/Shanghai"
    timezone_mode: Literal["auto", "manual"] = "auto"
    bot_name: str = "Threadkeep"  # Display name shown in CLI prompts (e.g. "{name} is thinking...")
    bot_icon: str = ""  # Short icon (emoji or text) shown next to the bot name in CLI; "" to omit
    unified_session: bool = False  # Share one session across all channels (single-user multi-device)
    disabled_skills: list[str] = Field(default_factory=list)  # Skill names to exclude from loading (e.g. ["summarize", "skill-creator"])
    session_ttl_minutes: int = Field(
        default=15,
        ge=0,
        validation_alias=AliasChoices("idleCompactAfterMinutes", "sessionTtlMinutes"),
        serialization_alias="idleCompactAfterMinutes",
    )  # Auto-compact idle threshold in minutes (0 = disabled)
    idle_compact_check_interval_seconds: int = Field(
        default=60,
        ge=0,
    )  # Minimum interval in seconds between scans for idle sessions
    memory_enabled: bool = Field(
        default=False,
        validation_alias=AliasChoices("memoryEnabled", "memory_enabled"),
        serialization_alias="memoryEnabled",
    )  # User-facing total memory switch; read at runtime via provider in hook/context
    memory_idle_seconds: int = Field(
        default=120,
        ge=1,
        validation_alias=AliasChoices("memoryIdleSeconds", "memory_idle_seconds"),
        serialization_alias="memoryIdleSeconds",
    )  # WU-A: idle 增量提取阈值(秒)。每轮 after_run 重置定时器,空闲超过该
    # 时长后触发 ``MemoryExtractor.run_idle_extraction``。<=0 不合法;典型值
    # 600(10 分钟)。测试可短至 0.05 秒验证触发路径。
    memory_search_backend: str = Field(
        default="fts5",
        validation_alias=AliasChoices("memorySearchBackend", "memory_search_backend"),
        serialization_alias="memorySearchBackend",
    )  # 显式开关。openakita 靠 search_backend=="chromadb" 隐式决定，缺独立布尔
    # 开关（调研文档 §5 缺陷 2）；本方案默认 "fts5" → 现有用户升级后行为不变。
    # 兼容读取（str 非 Literal）：仅 "chromadb" 启用向量层；其余任何值（含历史
    # "api_embedding" 与未知值）按 FTS5 降级路径处理，统计口径如实报告实际后端，
    # 不再像旧独立工厂那样静默映射。
    memory_vector: MemoryVectorConfig = Field(
        default_factory=MemoryVectorConfig,
        validation_alias=AliasChoices("memoryVector", "memory_vector"),
        serialization_alias="memoryVector",
    )
    memory_logging: MemoryLoggingConfig = Field(
        default_factory=MemoryLoggingConfig,
        validation_alias=AliasChoices("memoryLogging", "memory_logging"),
        serialization_alias="memoryLogging",
    )
    dream: DreamConfig = Field(default_factory=DreamConfig)
    consolidate: ConsolidateConfig = Field(default_factory=ConsolidateConfig)

    @model_validator(mode="before")
    @classmethod
    def resolve_timezone(cls, value: object) -> object:
        """Detect new defaults server-side while preserving configured timezones."""
        if not isinstance(value, dict):
            return value

        data = dict(cast(dict[str, object], value))
        timezone_mode = data.get("timezoneMode", data.get("timezone_mode"))
        if timezone_mode is None:
            timezone_mode = "manual" if "timezone" in data else "auto"
            data["timezoneMode"] = timezone_mode
        if timezone_mode == "auto":
            data["timezone"] = detect_system_timezone()
        return data

    @field_validator("timezone")
    @classmethod
    def validate_timezone(cls, value: str) -> str:
        from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

        try:
            ZoneInfo(value)
        except ZoneInfoNotFoundError:
            raise ValueError(f"unknown timezone {value!r}") from None
        return value


class TeamsConfig(Base):
    """Agent Team 功能开关。

    ``enabled=false`` 只关闭**新**团队运行（gateway 侧返回 503 ``TEAMS_DISABLED``），
    已持久化的运行/事件仍可读——拒绝逻辑属于运行入口（WU-05/06），这里只提供配置面。
    """

    enabled: bool = True


class AgentsConfig(Base):
    """Agent configuration."""

    defaults: AgentDefaults = Field(default_factory=AgentDefaults)
    teams: TeamsConfig = Field(default_factory=TeamsConfig)


class ProviderConfig(Base):
    """LLM provider configuration."""

    # User-facing name for dynamic custom providers.
    display_name: str | None = Field(
        default=None,
        exclude_if=lambda value: value is None,
    )
    api_key: str | None = Field(default=None, repr=False)
    api_base: str | None = None
    api_type: Literal["auto", "chat_completions", "responses"] = "auto"  # Request API surface
    extra_headers: dict[str, str] | None = None  # Custom headers (e.g. APP-Code for AiHubMix)
    extra_body: dict[str, Any] | None = None  # Extra provider request fields; shape depends on provider/API surface
    extra_query: dict[str, str] | None = None  # Extra query params (e.g. api-version for Azure-style gateways)
    proxy: str | None = None  # Explicit HTTP proxy; image downloads trust its DNS and egress
    thinking_style: str | None = None  # Thinking/reasoning style for custom providers

    # Valid values mirror the keys of _THINKING_STYLE_MAP in
    # threadkeep/providers/openai_compat_provider.py. Kept duplicated here to
    # avoid an import cycle (schema.py must not import from providers/).
    _VALID_THINKING_STYLES: ClassVar[tuple[str, ...]] = (
        "thinking_type",
        "enable_thinking",
        "reasoning_split",
    )

    @field_validator("thinking_style")
    @classmethod
    def _validate_thinking_style(cls, v: str | None) -> str | None:
        if not v:  # None or "" -> no injection, valid (backwards compatible)
            return v
        if v not in cls._VALID_THINKING_STYLES:
            raise ValueError(
                f"Invalid thinking_style {v!r}. "
                f"Must be one of: {', '.join(repr(s) for s in cls._VALID_THINKING_STYLES)} "
                f"(or empty/omitted)."
            )
        return v


class BedrockProviderConfig(ProviderConfig):
    """AWS Bedrock Runtime provider configuration."""

    region: str | None = None  # AWS region, falls back to AWS_REGION/AWS_DEFAULT_REGION/profile
    profile: str | None = None  # Optional AWS shared config profile


class ProvidersConfig(Base):
    """Configuration for LLM providers.

    Supports custom providers via extra fields — any additional field
    becomes an OpenAI-compatible custom provider.
    """

    model_config = ConfigDict(extra="allow")

    custom: ProviderConfig = Field(default_factory=ProviderConfig)  # Any OpenAI-compatible endpoint
    azure_openai: ProviderConfig = Field(default_factory=ProviderConfig)  # Azure OpenAI (model = deployment name)
    bedrock: BedrockProviderConfig = Field(default_factory=BedrockProviderConfig)  # AWS Bedrock Converse
    anthropic: ProviderConfig = Field(default_factory=ProviderConfig)
    openai: ProviderConfig = Field(default_factory=ProviderConfig)
    openrouter: ProviderConfig = Field(default_factory=ProviderConfig)
    orcarouter: ProviderConfig = Field(default_factory=ProviderConfig)  # OrcaRouter API gateway
    assemblyai: ProviderConfig = Field(default_factory=ProviderConfig)  # AssemblyAI voice transcription
    huggingface: ProviderConfig = Field(default_factory=ProviderConfig)
    skywork: ProviderConfig = Field(default_factory=ProviderConfig)  # Skywork / APIFree API gateway
    deepseek: ProviderConfig = Field(default_factory=ProviderConfig)
    groq: ProviderConfig = Field(default_factory=ProviderConfig)
    zhipu: ProviderConfig = Field(default_factory=ProviderConfig)
    dashscope: ProviderConfig = Field(default_factory=ProviderConfig)
    modelscope: ProviderConfig = Field(default_factory=ProviderConfig)
    vllm: ProviderConfig = Field(default_factory=ProviderConfig)
    ollama: ProviderConfig = Field(default_factory=ProviderConfig)  # Ollama local models
    lm_studio: ProviderConfig = Field(default_factory=ProviderConfig)  # LM Studio local models
    atomic_chat: ProviderConfig = Field(default_factory=ProviderConfig)  # Atomic Chat local models
    ovms: ProviderConfig = Field(default_factory=ProviderConfig)  # OpenVINO Model Server (OVMS)
    gemini: ProviderConfig = Field(default_factory=ProviderConfig)
    moonshot: ProviderConfig = Field(default_factory=ProviderConfig)
    kimi_coding: ProviderConfig = Field(default_factory=ProviderConfig)  # Kimi Coding Plan (Anthropic Messages API)
    minimax: ProviderConfig = Field(default_factory=ProviderConfig)
    minimax_anthropic: ProviderConfig = Field(default_factory=ProviderConfig)  # MiniMax Anthropic endpoint (thinking)
    mistral: ProviderConfig = Field(default_factory=ProviderConfig)
    stepfun: ProviderConfig = Field(default_factory=ProviderConfig)  # Step Fun (阶跃星辰) — LLM + ASR (set apiBase to Plan URL for ASR)
    xiaomi_mimo: ProviderConfig = Field(default_factory=ProviderConfig)  # Xiaomi MIMO (小米)
    longcat: ProviderConfig = Field(default_factory=ProviderConfig)  # LongCat
    ant_ling: ProviderConfig = Field(default_factory=ProviderConfig)  # Ant Ling
    aihubmix: ProviderConfig = Field(default_factory=ProviderConfig)  # AiHubMix API gateway
    siliconflow: ProviderConfig = Field(default_factory=ProviderConfig)  # SiliconFlow (硅基流动)
    edenai: ProviderConfig = Field(default_factory=ProviderConfig)  # Eden AI API gateway
    novita: ProviderConfig = Field(default_factory=ProviderConfig)  # Novita AI
    volcengine: ProviderConfig = Field(default_factory=ProviderConfig)  # VolcEngine (火山引擎)
    volcengine_coding_plan: ProviderConfig = Field(default_factory=ProviderConfig)  # VolcEngine Coding Plan
    byteplus: ProviderConfig = Field(default_factory=ProviderConfig)  # BytePlus (VolcEngine international)
    byteplus_coding_plan: ProviderConfig = Field(default_factory=ProviderConfig)  # BytePlus Coding Plan
    openai_codex: ProviderConfig = Field(default_factory=ProviderConfig, exclude=True)  # OpenAI Codex (OAuth)
    xai_grok: ProviderConfig = Field(default_factory=ProviderConfig, exclude=True)  # xAI Grok (OAuth)
    github_copilot: ProviderConfig = Field(default_factory=ProviderConfig, exclude=True)  # Github Copilot (OAuth)
    qianfan: ProviderConfig = Field(default_factory=ProviderConfig)  # Qianfan (百度千帆)
    nvidia: ProviderConfig = Field(default_factory=ProviderConfig)  # NVIDIA NIM (nvapi- keys)
    opencode: ProviderConfig = Field(default_factory=ProviderConfig)  # OpenCode Zen (canonical provider id)
    opencode_zen: ProviderConfig = Field(default_factory=ProviderConfig)  # OpenCode Zen (curated coding models)
    opencode_go: ProviderConfig = Field(default_factory=ProviderConfig)  # OpenCode Go (low-cost coding models)

    @model_validator(mode="after")
    def convert_extra_providers(self):
        """Convert extra fields (custom providers) to ProviderConfig objects."""
        if self.model_extra:
            from threadkeep.providers.registry import find_by_name

            for key, value in self.model_extra.items():
                if spec := find_by_name(key):
                    raise ValueError(
                        f"providers.{key} conflicts with built-in provider {spec.name!r}; "
                        "use the built-in provider key or choose a different custom provider name"
                    )
                if isinstance(value, dict):
                    self.model_extra[key] = ProviderConfig.model_validate(value)
        return self

    @model_validator(mode="after")
    def _validate_api_type_scope(self) -> "ProvidersConfig":
        for name in self.__class__.model_fields:
            if name == "openai":
                continue
            provider = getattr(self, name, None)
            if isinstance(provider, ProviderConfig) and provider.api_type != "auto":
                raise ValueError("providers.<name>.api_type is only supported for providers.openai")
        for provider in (self.model_extra or {}).values():
            if isinstance(provider, ProviderConfig) and provider.api_type != "auto":
                raise ValueError("providers.<name>.api_type is only supported for providers.openai")
        return self


class HeartbeatConfig(Base):
    """Heartbeat service configuration (now backed by cron)."""

    enabled: bool = True
    interval_s: int = 30 * 60  # 30 minutes


class ApiConfig(Base):
    """OpenAI-compatible API server configuration."""

    host: str = "127.0.0.1"  # Safer default: local-only bind.
    port: int = 8900
    timeout: float = 120.0  # Per-request timeout in seconds.
    api_key: str = Field(default="", repr=False)

    @model_validator(mode="after")
    def wildcard_host_requires_auth(self) -> "ApiConfig":
        if self.host not in ("0.0.0.0", "::"):
            return self
        if self.api_key.strip():
            return self
        raise ValueError(
            "host is 0.0.0.0 (all interfaces) but api_key is not set "
            "- set api.api_key to prevent unauthenticated access"
        )


class GatewayConfig(Base):
    """Gateway/server configuration."""

    host: str = "127.0.0.1"  # Safer default: local-only bind.
    port: int = 18790
    restart_mode: Literal["auto", "exec", "spawn", "exit"] = "auto"
    heartbeat: HeartbeatConfig = Field(default_factory=HeartbeatConfig)


class MCPServerConfig(Base):
    """MCP server connection configuration (stdio or HTTP)."""

    type: Literal["stdio", "sse", "streamableHttp"] | None = None  # auto-detected if omitted
    auth: Literal["oauth"] | None = None  # Remote MCP OAuth; tokens are stored outside config
    command: str = ""  # Stdio: command to run (e.g. "npx")
    args: list[str] = Field(default_factory=list)  # Stdio: command arguments
    env: dict[str, str] = Field(default_factory=dict)  # Stdio: extra env vars
    cwd: str = ""  # Stdio: working directory for MCP server runtime artifacts
    url: str = ""  # HTTP/SSE: endpoint URL
    headers: dict[str, str] = Field(default_factory=dict)  # HTTP/SSE: custom headers
    tool_timeout: int = 30  # seconds before a tool call is cancelled
    enabled_tools: list[str] = Field(default_factory=lambda: ["*"])  # Only register these tools; accepts raw MCP names or wrapped mcp_<server>_<tool> names; ["*"] = all capabilities (tools, resources, prompts); any restriction = only listed tools, no resources/prompts


def _lazy_default(module_path: str, class_name: str) -> Any:
    """Deferred import helper for ToolsConfig default factories."""
    import importlib
    module = importlib.import_module(module_path)
    return getattr(module, class_name)()


class ToolsConfig(Base):
    """Tools configuration.

    Field types for tool-specific sub-configs are resolved via model_rebuild()
    at the bottom of this file so tool config classes can stay next to their
    tool implementations.
    """

    web: WebToolsConfig = Field(default_factory=lambda: _lazy_default("threadkeep.agent.tools.web", "WebToolsConfig"))
    exec: ExecToolConfig = Field(default_factory=lambda: _lazy_default("threadkeep.agent.tools.shell", "ExecToolConfig"))
    file: FileToolsConfig = Field(default_factory=lambda: _lazy_default("threadkeep.agent.tools.filesystem", "FileToolsConfig"))
    cli_apps: CliAppsToolConfig = Field(default_factory=lambda: _lazy_default("threadkeep.agent.tools.cli_apps", "CliAppsToolConfig"))
    my: MyToolConfig = Field(default_factory=lambda: _lazy_default("threadkeep.agent.tools.self", "MyToolConfig"))
    image_generation: ImageGenerationToolConfig = Field(
        default_factory=lambda: _lazy_default("threadkeep.agent.tools.image_generation", "ImageGenerationToolConfig"),
    )
    max_session_messages_per_minute: int = Field(default=6, ge=1)
    restrict_to_workspace: bool = False  # policy intent: keep tool access inside workspace when possible
    webui_allow_local_service_access: bool = Field(
        default=True,
        validation_alias=AliasChoices(
            "webuiAllowLocalServiceAccess",
            "webui_allow_local_service_access",
            "allowLocalPreviewAccess",
            "allow_local_preview_access",
        ),
    )  # allow WebUI Full Access shell checks against localhost services; legacy allowLocalPreviewAccess still reads
    webui_allow_remote_package_install: bool = Field(
        default=False,
        validation_alias=AliasChoices(
            "webuiAllowRemotePackageInstall",
            "webui_allow_remote_package_install",
        ),
    )  # allow non-local WebUI clients to install optional packages and agent skills
    mcp_servers: dict[str, MCPServerConfig] = Field(default_factory=dict)
    ssrf_whitelist: list[str] = Field(default_factory=list)  # CIDR ranges to exempt from SSRF blocking (e.g. ["100.64.0.0/10"] for Tailscale)


class KnowledgeChunkingConfig(Base):
    """知识文档分块参数（知识中心方案 §10、分块器 spec v1）。

    ``tokenizer_mode`` / ``paragraph_mode`` 为分块器行为开关，取值受
    ``Literal`` 约束，避免把拼写错误悄悄降级成默认行为。
    """

    chunk_size: int = 800
    chunk_overlap: int = 120
    max_file_mb: int = 50
    tokenizer_mode: Literal["jieba", "unigram_bigram", "bigram"] = "jieba"
    paragraph_mode: Literal["blank_line", "line"] = "blank_line"


class KnowledgeEmbeddingConfig(Base):
    """知识库嵌入后端参数（知识中心方案 §10 / §10.1）。

    ``backend="auto"`` 只存在于配置层：写 KB 行前必须先解析成
    ``local | remote | none``。``dimensions=0`` 表示按首个实际返回长度自适应，
    解析结果与 model 一起作为 collection 的重建指纹。
    """

    backend: Literal["auto", "local", "remote", "none"] = "auto"
    model: str = "BAAI/bge-small-zh-v1.5"  # local 模型名 / remote 模型 ID
    dimensions: int = 512  # 0 = 按实际返回自适应并写回 KB
    device: Literal["cpu", "cuda"] = "cpu"
    batch_size: int = 16
    base_url: str = ""  # 含 /v1，例如 https://ark.cn-beijing.volces.com/api/v3
    api_key: str = Field(default="", repr=False)  # 不进日志、不落库
    api_key_env: str = ""  # 非空时优先读环境变量
    local_model_dir: str = ""  # 空 = 走 model_hub 下载 / HF 缓存
    download_source: Literal["auto", "huggingface", "hf-mirror", "modelscope"] = "auto"
    timeout_seconds: float = 30.0


class KnowledgeRetrievalConfig(Base):
    """知识检索融合/去重/MMR 参数（检索 spec §5.8；权重不必和为 1）。"""

    vector_weight: float = 0.7
    keyword_weight: float = 0.3
    rrf_k: int = 60
    pool_size: int = 50  # 向量路召回下限；超取池 = max(topK*5, 下限)*len(KBs)，上限 500
    keyword_pool_size: int = 100  # 关键词路召回下限；同上
    default_limit: int = 8
    max_limit: int = 20
    mmr_lambda: float = 0.7
    rerank_top_k: int = 10  # 精排后进 MMR 的条数上限（WeKnora §10.2）
    parent_max_chars: int = 2400  # 父块回填的单块上限（§9.1）
    parent_min_chars: int = 600  # 命中块短于此值才回填父块（§9.1）
    short_chunk_chars: int = 200  # 短于此值的命中块触发更多邻居扩展（§9.1）
    relevance_band: float = 0.15  # 已废弃：WeKnora MMR 无相关性带，保留仅为兼容旧配置
    adjacent_similarity_floor: float = 0.25  # 已废弃：同上
    dedup_containment: float = 0.85  # 短文本 token 覆盖率下限（WeKnora §6）
    dedup_unique_ratio: float = 0.02  # 短文本独有 token 占比上限
    dedup_jaccard: float = 0.6  # 兼容旧配置：WeKnora 不使用 Jaccard，保留但不参与判定
    dedup_length_ratio: float = 3.0
    tool_output_chars: int = 6000
    #: 召回阈值（WeKnora retrieval_config：向量 0.15 / 关键词 0.3，0 = 不过滤）。
    #: 关键词分按「该组最高分」相对计算——SQLite 的 -bm25() 量纲不可比，
    #: 绝对阈值等于不过滤。
    vector_threshold: float = 0.15
    keyword_threshold: float = 0.3
    #: 候选不足时的本地查询扩展（只走关键词路，不额外调用模型）。
    expand_on_low_recall: bool = True
    expansion_limit: int = 5
    #: 查询改写/意图门控（WeKnora `conversation.enable_rewrite`）：
    #: 关闭时忽略工具参数里的 rewrite_query/intent，直接用原 query 检索。
    enable_rewrite: bool = True


class KnowledgeRerankConfig(Base):
    """知识精排（WeKnora §7）：cross-encoder 兼容协议 + 阈值降级 + 复合分。

    ``enabled`` 默认关闭：精排是增强项，未配置模型时检索退化为「用召回顺序继续」。
    """

    enabled: bool = False
    backend: str = "remote"  # remote（cohere 兼容 HTTP）/ local（sentence-transformers）
    base_url: str = ""
    api_key: str = ""
    api_key_env: str = ""
    model: str = ""
    device: str = "cpu"  # local 后端设备
    timeout_seconds: float = 30.0
    batch_size: int = 32
    max_concurrency: int = 4
    max_candidates: int = 200  # 进模型前的候选截断（§7.2）
    max_passage_chars: int = 1200  # 单条 passage 上限，从尾部截断（§7.3）
    max_request_chars: int = 8000  # 单次请求字符上限（分批时逐批扣 query）
    threshold: float = 0.3  # 第一档阈值（§7.4）
    fallback_min_score: float = 0.15  # 第三档保留最高分的下限
    model_weight: float = 0.6  # 复合分：语义相关性
    base_weight: float = 0.3  # 复合分：检索证据
    source_weight: float = 0.1  # 复合分：来源可信度
    score_transform: str = "probability"  # "logit" 时用 logistic 还原成概率


class KnowledgeQuestionGenerationConfig(Base):
    """入库期问题生成（doc2query，WeKnora 口径）。

    ``enabled`` 默认关闭：每个块一次 LLM 调用，入库会明显变慢并产生费用。
    开启后生成/索引失败只降级为「没有生成问题」，不阻断入库。
    """

    enabled: bool = False
    base_url: str = ""  # OpenAI 兼容，含 /v1
    api_key: str = Field(default="", repr=False)
    api_key_env: str = ""
    model: str = ""
    question_count: int = 3  # 1..10；越界由生成器钳制
    max_tokens: int = 2048
    temperature: float = 0.7
    max_context_chars: int = 1200  # 前后邻居块各自的截断上限
    timeout_seconds: float = 30.0


class KnowledgeGraphExtractionConfig(Base):
    """图谱抽取：每个 chunk 一次 OpenAI 兼容调用；失败只影响图谱状态。"""

    enabled: bool = True
    model: str = ""
    base_url: str = ""  # OpenAI 兼容，含 /v1
    api_key: str = Field(default="", repr=False)
    api_key_env: str = ""
    temperature: float = 0.2
    max_tokens: int = 2048
    timeout_seconds: float = 30.0
    max_context_chars: int = 1200
    concurrency: int = 2
    max_entities_per_chunk: int = 20
    max_relations_per_chunk: int = 30
    max_chunks_per_doc: int = 200
    prompt_version: str = "graph1"
    max_retries: int = 1
    require_confirmation: bool = True
    #: OpenAI 兼容抽取请求的 thinking 控制；默认关闭，避免模型先长篇推理再输出 JSON。
    #: 不支持该参数的供应商可设为 "auto"。
    thinking: Literal["auto", "enabled", "disabled"] = "disabled"


class KnowledgeGraphExpansionConfig(Base):
    """检索侧图扩展参数（图参数的唯一来源）。"""

    enabled: bool = True
    hops: int = 1  # 1..2
    seed_limit: int = 5
    max_entities: int = 20
    max_chunks: int = 30
    timeout_seconds: float = 0.8
    #: 查询侧 LLM 抽实体（WeKnora `extract_entity`）：开启后每次带图的检索
    #: 先用图谱抽取模型从 query 抽实体名，失败/空结果回退本地子串+分词链接。
    query_entity_extraction: bool = True
    query_extraction_timeout_seconds: float = 5.0


class KnowledgeGraphPromptsConfig(Base):
    """图谱 prompt 统一配置；占位符在字段说明中声明。"""

    #: 入库抽取 prompt；必须包含 `<<content>>`，可选 `<<heading>>`。
    extraction: str = DEFAULT_GRAPH_EXTRACTION_PROMPT
    #: 查询侧实体抽取 system prompt（WeKnora `extract_entity` 同款）。
    query_entities: str = DEFAULT_QUERY_ENTITY_SYSTEM_PROMPT
    #: 查询侧实体抽取 user prompt；必须包含 `<<query>>`。
    query_user: str = DEFAULT_QUERY_ENTITY_USER_PROMPT

    @field_validator("extraction")
    @classmethod
    def _extraction_has_content(cls, value: str) -> str:
        if not value.strip() or "<<content>>" not in value:
            raise ValueError("graph prompts.extraction 必须包含 <<content>>")
        return value

    @field_validator("query_entities")
    @classmethod
    def _query_entities_not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("graph prompts.query_entities 不能为空")
        return value

    @field_validator("query_user")
    @classmethod
    def _query_user_has_query(cls, value: str) -> str:
        if not value.strip() or "<<query>>" not in value:
            raise ValueError("graph prompts.query_user 必须包含 <<query>>")
        return value


class KnowledgeGraphConfig(Base):
    """可选 Neo4j 派生索引；默认开启，未配置 uri/抽取模型时图路不生效。

    开启只是让图路进入候选：后端不可用或抽取器缺失时检索仍走向量/关键词两路，
    所以桌面/Lite 不配 Neo4j 也不会多出外部依赖。
    """

    enabled: bool = True
    backend: Literal["neo4j"] = "neo4j"
    uri: str = ""
    username: str = "neo4j"
    password: str = Field(default="", repr=False)
    password_env: str = ""
    database: str = "neo4j"
    connect_timeout_seconds: float = 5.0
    extraction: KnowledgeGraphExtractionConfig = Field(
        default_factory=KnowledgeGraphExtractionConfig
    )
    expansion: KnowledgeGraphExpansionConfig = Field(
        default_factory=KnowledgeGraphExpansionConfig
    )
    prompts: KnowledgeGraphPromptsConfig = Field(
        default_factory=KnowledgeGraphPromptsConfig
    )


class KnowledgeConfig(Base):
    """知识中心域配置。

    ``database_path`` / ``vector_path`` 为空时分别回退到
    ``get_knowledge_dir() / "state.db"`` 与 ``<db 目录>/chromadb``；
    解析逻辑在 service 层，配置层只保留原始字符串。
    """

    enabled: bool = True
    database_path: str = ""
    vector_path: str = ""
    chunking: KnowledgeChunkingConfig = Field(default_factory=KnowledgeChunkingConfig)
    embedding: KnowledgeEmbeddingConfig = Field(default_factory=KnowledgeEmbeddingConfig)
    retrieval: KnowledgeRetrievalConfig = Field(default_factory=KnowledgeRetrievalConfig)
    rerank: KnowledgeRerankConfig = Field(default_factory=KnowledgeRerankConfig)
    question_generation: KnowledgeQuestionGenerationConfig = Field(
        default_factory=KnowledgeQuestionGenerationConfig
    )
    graph: KnowledgeGraphConfig = Field(default_factory=KnowledgeGraphConfig)


class Config(BaseSettings):
    """Root configuration for threadkeep."""

    _source_path: Path | None = PrivateAttr(default=None)

    agents: AgentsConfig = Field(default_factory=AgentsConfig)
    channels: ChannelsConfig = Field(default_factory=ChannelsConfig)
    transcription: TranscriptionConfig = Field(default_factory=TranscriptionConfig)
    providers: ProvidersConfig = Field(default_factory=ProvidersConfig)
    api: ApiConfig = Field(default_factory=ApiConfig)
    gateway: GatewayConfig = Field(default_factory=GatewayConfig)
    evaluation: EvaluationConfig = Field(default_factory=EvaluationConfig)
    knowledge: KnowledgeConfig = Field(default_factory=KnowledgeConfig)
    trajectory: TrajectoryConfig = Field(default_factory=TrajectoryConfig)
    tools: ToolsConfig = Field(default_factory=ToolsConfig)
    model_presets: dict[str, ModelPresetConfig] = Field(
        default_factory=dict,
        validation_alias=AliasChoices("modelPresets", "model_presets"),
        serialization_alias="modelPresets",
    )

    def __init__(self, **values: Any) -> None:
        if not type(self).__pydantic_complete__:
            _resolve_tool_config_refs()
        super().__init__(**values)

    def bind_source_path(self, path: Path) -> None:
        """Record the config file that owns instance-level runtime data."""
        self._source_path = path.expanduser().resolve(strict=False)

    @property
    def runtime_data_dir(self) -> Path | None:
        """Return the active instance data directory when loaded from a config path."""
        return self._source_path.parent if self._source_path is not None else None

    @model_validator(mode="after")
    def _validate_model_preset(self) -> "Config":
        # Keep persisted names accepted by previous releases loadable. New
        # names are normalized and checked case-insensitively at mutation
        # boundaries, where conflicts can be reported without breaking startup.
        if "default" in self.model_presets:
            raise ValueError("model_preset name 'default' is reserved for agents.defaults")
        name = self.agents.defaults.model_preset
        if name and name != "default" and name not in self.model_presets:
            raise ValueError(f"model_preset {name!r} not found in model_presets")
        dream_name = self.agents.defaults.dream.model_override
        if dream_name and dream_name != "default" and dream_name not in self.model_presets:
            raise ValueError(f"Dream model preset {dream_name!r} not found in model_presets")
        for fallback in self.agents.defaults.fallback_models:
            if isinstance(fallback, str) and fallback not in self.model_presets:
                raise ValueError(f"fallback_models entry {fallback!r} not found in model_presets")
        return self

    def resolve_default_preset(self) -> ModelPresetConfig:
        """Return the implicit `default` preset from agents.defaults fields."""
        d = self.agents.defaults
        return ModelPresetConfig(
            model=d.model, provider=d.provider, max_tokens=d.max_tokens,
            context_window_tokens=d.context_window_tokens,
            temperature=d.temperature, reasoning_effort=d.reasoning_effort,
        )

    def resolve_preset(self, name: str | None = None) -> ModelPresetConfig:
        """Return effective model params from a named preset or the implicit default."""
        name = self.agents.defaults.model_preset if name is None else name
        if not name or name == "default":
            return self.resolve_default_preset()
        if name not in self.model_presets:
            raise KeyError(f"model_preset {name!r} not found in model_presets")
        return self.model_presets[name]

    @property
    def workspace_path(self) -> Path:
        """Get expanded workspace path."""
        return Path(self.agents.defaults.workspace).expanduser()

    def _match_provider(
        self, model: str | None = None,
        *,
        preset: ModelPresetConfig | None = None,
    ) -> tuple["ProviderConfig | None", str | None]:
        """Match provider config and its registry name. Returns (config, spec_name)."""
        from threadkeep.providers.registry import (
            PROVIDERS,
            find_by_name,
        )

        resolved = preset or self.resolve_preset()
        forced = resolved.provider

        def _custom_provider_by_name(name: str) -> tuple[ProviderConfig, str] | None:
            normalized = name.replace("-", "_").lower()
            for attr_name, provider in (self.providers.model_extra or {}).items():
                if not isinstance(provider, ProviderConfig):
                    continue
                if attr_name.replace("-", "_").lower() == normalized:
                    return provider, attr_name
            return None

        if forced != "auto":
            spec = find_by_name(forced)
            if spec:
                p = getattr(self.providers, spec.name, None)
                return (p, spec.name) if p else (None, None)
            custom = _custom_provider_by_name(forced)
            if custom is not None:
                return custom
            return None, None

        model_lower = (model or resolved.model).lower()
        model_normalized = model_lower.replace("-", "_")
        model_prefix = model_lower.split("/", 1)[0] if "/" in model_lower else ""
        normalized_prefix = model_prefix.replace("-", "_")
        prefixed_provider = find_by_name(model_prefix) if model_prefix else None

        def _kw_matches(kw: str) -> bool:
            kw = kw.lower()
            return kw in model_lower or kw.replace("-", "_") in model_normalized

        # Explicit provider prefix wins — prevents `github-copilot/...codex` matching openai_codex.
        for spec in PROVIDERS:
            if spec.is_transcription_only:
                continue
            p = getattr(self.providers, spec.name, None)
            if p and model_prefix and normalized_prefix == spec.name:
                if spec.is_oauth or spec.is_local or spec.is_direct or p.api_key:
                    return p, spec.name

        # Check for custom provider by prefix (e.g., "companyProxy/gpt-4").
        # Return the matching provider even when apiBase is missing, so a
        # malformed explicit prefix fails instead of falling through to a
        # different custom provider.
        if model_prefix:
            custom = _custom_provider_by_name(normalized_prefix)
            if custom is not None:
                return custom

        # Match by keyword (order follows PROVIDERS registry)
        for spec in PROVIDERS:
            if spec.is_transcription_only:
                continue
            p = getattr(self.providers, spec.name, None)
            if p and any(_kw_matches(kw) for kw in spec.keywords):
                # Local providers (Ollama, vLLM, …) keep model-family keywords
                # like "nemotron" or "llama" to enable bare-model auto-routing,
                # but those keywords collide with cloud-hosted variants of the
                # same family (e.g. `nvidia/nemotron-...` via OpenRouter). Only
                # honor a local keyword match when the user has actually
                # configured that local endpoint via `api_base` — mirrors the
                # gate already used by the local-fallback loop below.
                if spec.is_local:
                    # A qualified model belongs to its explicit provider or a
                    # gateway fallback, never to a different local provider
                    # whose model-family keyword happens to match.
                    foreign_prefix = bool(
                        prefixed_provider is not None and prefixed_provider.name != spec.name
                    )
                    if not p.api_base or foreign_prefix:
                        continue
                if spec.is_oauth or spec.is_local or spec.is_direct or p.api_key:
                    return p, spec.name

        # Fallback: configured local providers can route models without
        # provider-specific keywords (for example plain "llama3.2" on Ollama).
        # Prefer providers whose detect_by_base_keyword matches the configured api_base
        # (e.g. Ollama's "11434" in "http://localhost:11434") over plain registry order.
        local_fallback: tuple[ProviderConfig, str] | None = None
        if prefixed_provider is None:
            for spec in PROVIDERS:
                if not spec.is_local:
                    continue
                p = getattr(self.providers, spec.name, None)
                if not (p and p.api_base):
                    continue
                if spec.detect_by_base_keyword and spec.detect_by_base_keyword in p.api_base:
                    return p, spec.name
                if local_fallback is None:
                    local_fallback = (p, spec.name)
        if local_fallback:
            return local_fallback

        # Fallback: gateways first, then others (follows registry order)
        # OAuth providers are NOT valid fallbacks — they require explicit model selection
        for spec in PROVIDERS:
            if spec.is_oauth or spec.is_transcription_only:
                continue
            p = getattr(self.providers, spec.name, None)
            if p and p.api_key:
                return p, spec.name

        # Final fallback: check for any configured custom provider
        for attr_name, p in (self.providers.model_extra or {}).items():
            if isinstance(p, ProviderConfig) and p.api_base:
                return p, attr_name

        return None, None

    def get_provider(
        self,
        model: str | None = None,
        *,
        preset: ModelPresetConfig | None = None,
    ) -> ProviderConfig | None:
        """Get matched provider config (api_key, api_base, extra_headers). Falls back to first available."""
        p, _ = self._match_provider(model, preset=preset)
        return p

    def get_provider_name(
        self,
        model: str | None = None,
        *,
        preset: ModelPresetConfig | None = None,
    ) -> str | None:
        """Get the registry name of the matched provider (e.g. "deepseek", "openrouter")."""
        _, name = self._match_provider(model, preset=preset)
        return name

    def get_api_key(
        self,
        model: str | None = None,
        *,
        preset: ModelPresetConfig | None = None,
    ) -> str | None:
        """Get API key for the given model. Falls back to first available key."""
        p = self.get_provider(model, preset=preset)
        return p.api_key if p else None

    def get_api_base(
        self,
        model: str | None = None,
        *,
        preset: ModelPresetConfig | None = None,
    ) -> str | None:
        """Get API base URL for the given model, falling back to the provider default when present."""
        from threadkeep.providers.registry import find_by_name

        p, name = self._match_provider(model, preset=preset)
        if p and p.api_base:
            return p.api_base
        if name:
            spec = find_by_name(name)
            if spec and spec.default_api_base:
                return spec.default_api_base
        return None

    model_config = SettingsConfigDict(
        env_prefix="THREADKEEP_",
        env_nested_delimiter="__",
    )


def _resolve_tool_config_refs() -> None:
    """Resolve forward references in ToolsConfig by importing tool config classes.

    Must be called after all modules are loaded (breaks circular imports).
    Re-exports the classes into this module's namespace so existing imports
    like ``from threadkeep.config.schema import ExecToolConfig`` continue to work.
    """
    import sys

    from threadkeep.agent.tools.cli_apps import CliAppsToolConfig
    from threadkeep.agent.tools.filesystem import FileToolsConfig
    from threadkeep.agent.tools.image_generation import ImageGenerationToolConfig
    from threadkeep.agent.tools.self import MyToolConfig
    from threadkeep.agent.tools.shell import ExecToolConfig
    from threadkeep.agent.tools.web import WebFetchConfig, WebSearchConfig, WebToolsConfig

    # Re-export into this module's namespace
    mod = sys.modules[__name__]
    mod.ExecToolConfig = ExecToolConfig  # type: ignore[attr-defined]
    mod.FileToolsConfig = FileToolsConfig  # type: ignore[attr-defined]
    mod.CliAppsToolConfig = CliAppsToolConfig  # type: ignore[attr-defined]
    mod.WebToolsConfig = WebToolsConfig  # type: ignore[attr-defined]
    mod.WebSearchConfig = WebSearchConfig  # type: ignore[attr-defined]
    mod.WebFetchConfig = WebFetchConfig  # type: ignore[attr-defined]
    mod.MyToolConfig = MyToolConfig  # type: ignore[attr-defined]
    mod.ImageGenerationToolConfig = ImageGenerationToolConfig  # type: ignore[attr-defined]

    ToolsConfig.model_rebuild()
    Config.model_rebuild()


# Eagerly resolve when the import chain allows it (no circular deps at this
# point).  If it fails (first import triggers a cycle), the rebuild will
# happen lazily when Config/ToolsConfig is first used at runtime.
try:
    _resolve_tool_config_refs()
except ImportError:
    pass
