# -*- coding: utf-8 -*-
"""Threadkeep 知识库语料：8 条中文知识块（模拟 RAG 知识库）。"""

CORPUS = {
    "kb-001": (
        "Threadkeep 网关默认监听 127.0.0.1:8765 端口，所有 WebUI 与 API 流量都经过该端口。"
        "网关使用 WebSocket 多路复用协议与前端通信，HTTP 侧则提供 OpenAI 兼容的 /v1/chat/completions 接口。"
    ),
    "kb-002": (
        "Threadkeep 的 WebUI 登录密码来自配置文件 channels.websocket.tokenIssueSecret 字段；"
        "该字段为空时回退到同级的 channels.websocket.token。首次启用 WebUI 时会用 secrets.token_urlsafe(32) "
        "自动生成一个 43 字符的密码并写入配置。"
    ),
    "kb-003": (
        "Threadkeep 支持的记忆整合机制叫 Dream 两阶段记忆巩固，位于 threadkeep/agent/memory.py。"
        "会话历史使用原子写入并配合 fsync 保证持久性，进程崩溃不会丢失已确认写入的记忆。"
    ),
    "kb-004": (
        "Threadkeep 的消息总线 MessageBus 位于 threadkeep/bus/queue.py，是异步队列实现。"
        "聊天渠道（Telegram、Discord、飞书等）收到外部平台消息后发布 InboundMessage 事件到总线，"
        "AgentLoop 消费这些事件并协调回合处理。"
    ),
    "kb-005": (
        "Threadkeep 要求 Python 3.11 及以上版本，全项目基于 asyncio。代码风格遵循每行 100 字符限制，"
        "使用 ruff 做 lint（规则集 E、F、I、N、W，忽略 E501），测试用 pytest 且 asyncio_mode 设为 auto。"
    ),
    "kb-006": (
        "Threadkeep 的工具系统在 threadkeep/agent/tools/ 目录，包括文件系统读写编辑、shell 执行（带沙箱后端）、"
        "网页搜索抓取、MCP 服务器、cron 定时、子代理派生等能力。工具通过 pkgutil 扫描加 entry-point 插件自动发现。"
    ),
    "kb-007": (
        "Threadkeep 的桌面端是 Electron 壳，npm start 会同时拉起 gateway。桌面端通过 THREADKEEP_HOME "
        "环境变量定位数据目录，默认值为用户主目录下的 .threadkeep 目录。"
    ),
    "kb-008": (
        "Threadkeep 的会话管理在 threadkeep/session/ 目录，提供每会话历史、上下文压缩、基于 TTL 的自动压缩"
        "以及持续目标状态跟踪。上下文压缩会在历史超过阈值时把早期消息折叠成摘要。"
    ),
}
