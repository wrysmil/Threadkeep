"""Tests for agent identity.md template (T-15)."""

from __future__ import annotations

from pathlib import Path

IDENTITY = Path("threadkeep/templates/agent/identity.md")


class TestIdentityTemplate:
    def test_memory_recall_tool_documented(self) -> None:
        text = IDENTITY.read_text(encoding="utf-8")
        assert "memory_space_recall" in text

    def test_memory_recall_has_description(self) -> None:
        text = IDENTITY.read_text(encoding="utf-8")
        # Must explain on-demand retrieval
        assert "on-demand" in text.lower() or "检索" in text

    def test_add_memory_tool_documented(self) -> None:
        text = IDENTITY.read_text(encoding="utf-8")
        assert "add_memory" in text
        assert "确认" in text or "confirmed" in text.lower()

    def test_not_too_long(self) -> None:
        text = IDENTITY.read_text(encoding="utf-8")
        assert len(text) < 4000
