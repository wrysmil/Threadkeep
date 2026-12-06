"""Session-scoped model preset metadata."""

from __future__ import annotations

from collections.abc import Mapping
from typing import cast

# Session.metadata is public SDK data, so internal selectors use a reserved namespace.
SESSION_MODEL_PRESET_METADATA_KEY = "_threadkeep_model_preset"
SESSION_REASONING_EFFORT_METADATA_KEY = "_threadkeep_reasoning_effort"
# 品牌改名前的旧键（惰性回退，见 contracts/2026-12-06-contract-threadkeep-rename-mapping.md §2.2）
_LEGACY_MODEL_PRESET_KEYS = ("_zhixu_model_preset", "_nanobot_model_preset")
_LEGACY_REASONING_EFFORT_KEYS = ("_zhixu_reasoning_effort", "_nanobot_reasoning_effort")


def model_preset_from_metadata(metadata: object) -> str | None:
    """Read the canonical session preset name from persisted metadata."""
    if not isinstance(metadata, Mapping):
        return None
    typed_metadata = cast(Mapping[object, object], metadata)
    key = SESSION_MODEL_PRESET_METADATA_KEY
    if key not in typed_metadata:
        key = next((k for k in _LEGACY_MODEL_PRESET_KEYS if k in typed_metadata), "")
    if not key:
        return None
    value = typed_metadata[key]
    if not isinstance(value, str) or not value.strip():
        raise ValueError("session model preset must be a non-empty string")
    return value.strip()


def reasoning_effort_from_metadata(metadata: object) -> str | None:
    """Read the session-scoped reasoning effort override from persisted metadata."""
    if not isinstance(metadata, Mapping):
        return None
    typed_metadata = cast(Mapping[object, object], metadata)
    key = SESSION_REASONING_EFFORT_METADATA_KEY
    if key not in typed_metadata:
        key = next((k for k in _LEGACY_REASONING_EFFORT_KEYS if k in typed_metadata), "")
    if not key:
        return None
    value = typed_metadata[key]
    if not isinstance(value, str) or not value.strip():
        raise ValueError("session reasoning effort must be a non-empty string")
    return value.strip()
