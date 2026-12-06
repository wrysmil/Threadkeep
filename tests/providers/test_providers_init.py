"""Tests for lazy provider exports from threadkeep.providers."""

from __future__ import annotations

import importlib
import sys


def test_importing_providers_package_is_lazy(monkeypatch) -> None:
    original_package = sys.modules["threadkeep.providers"]
    monkeypatch.delitem(sys.modules, "threadkeep.providers", raising=False)
    monkeypatch.delitem(sys.modules, "threadkeep.providers.anthropic_provider", raising=False)
    monkeypatch.delitem(sys.modules, "threadkeep.providers.openai_compat_provider", raising=False)
    monkeypatch.delitem(sys.modules, "threadkeep.providers.openai_codex_provider", raising=False)
    monkeypatch.delitem(sys.modules, "threadkeep.providers.xai_oauth", raising=False)
    monkeypatch.delitem(sys.modules, "threadkeep.providers.xai_grok_provider", raising=False)
    monkeypatch.delitem(sys.modules, "threadkeep.providers.github_copilot_provider", raising=False)
    monkeypatch.delitem(sys.modules, "threadkeep.providers.azure_openai_provider", raising=False)
    monkeypatch.delitem(sys.modules, "threadkeep.providers.bedrock_provider", raising=False)

    try:
        providers = importlib.import_module("threadkeep.providers")

        assert "threadkeep.providers.anthropic_provider" not in sys.modules
        assert "threadkeep.providers.openai_compat_provider" not in sys.modules
        assert "threadkeep.providers.openai_codex_provider" not in sys.modules
        assert "threadkeep.providers.xai_oauth" not in sys.modules
        assert "threadkeep.providers.xai_grok_provider" not in sys.modules
        assert "threadkeep.providers.github_copilot_provider" not in sys.modules
        assert "threadkeep.providers.azure_openai_provider" not in sys.modules
        assert "threadkeep.providers.bedrock_provider" not in sys.modules
        assert providers.__all__ == [
            "LLMProvider",
            "LLMResponse",
            "LLMUsage",
            "AnthropicProvider",
            "OpenAICompatProvider",
            "OpenAICodexProvider",
            "XAIGrokProvider",
            "GitHubCopilotProvider",
            "AzureOpenAIProvider",
            "BedrockProvider",
        ]
    finally:
        # Importing a replacement subpackage also replaces threadkeep.providers on the
        # parent package. Restore both views so this isolation test cannot pollute
        # later tests that resolve a module through a dotted monkeypatch target.
        monkeypatch.undo()
        setattr(sys.modules["threadkeep"], "providers", original_package)


def test_explicit_provider_import_still_works(monkeypatch) -> None:
    original_package = sys.modules["threadkeep.providers"]
    monkeypatch.delitem(sys.modules, "threadkeep.providers", raising=False)
    monkeypatch.delitem(sys.modules, "threadkeep.providers.anthropic_provider", raising=False)

    try:
        namespace: dict[str, object] = {}
        exec("from threadkeep.providers import AnthropicProvider", namespace)

        assert namespace["AnthropicProvider"].__name__ == "AnthropicProvider"
        assert "threadkeep.providers.anthropic_provider" in sys.modules
    finally:
        monkeypatch.undo()
        setattr(sys.modules["threadkeep"], "providers", original_package)
