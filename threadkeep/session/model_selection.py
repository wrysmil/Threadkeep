"""Session-scoped model preset metadata."""

from __future__ import annotations

from collections.abc import Mapping
from typing import cast

# Session.metadata is public SDK data, so internal selectors use a reserved namespace.
SESSION_MODEL_PRESET_METADATA_KEY = "_threadkeep_model_preset"
SESSION_REASONING_EFFORT_METADATA_KEY = "_threadkeep_reasoning_effort"


def model_preset_from_metadata(metadata: object) -> str | None:
    """Read the canonical session preset name from persisted metadata."""
    if not isinstance(metadata, Mapping):
        return None
    typed_metadata = cast(Mapping[object, object], metadata)
    if SESSION_MODEL_PRESET_METADATA_KEY not in typed_metadata:
        return None
    value = typed_metadata[SESSION_MODEL_PRESET_METADATA_KEY]
    if not isinstance(value, str) or not value.strip():
        raise ValueError("session model preset must be a non-empty string")
    return value.strip()


def reasoning_effort_from_metadata(metadata: object) -> str | None:
    """Read the session-scoped reasoning effort override from persisted metadata."""
    if not isinstance(metadata, Mapping):
        return None
    typed_metadata = cast(Mapping[object, object], metadata)
    if SESSION_REASONING_EFFORT_METADATA_KEY not in typed_metadata:
        return None
    value = typed_metadata[SESSION_REASONING_EFFORT_METADATA_KEY]
    if not isinstance(value, str) or not value.strip():
        raise ValueError("session reasoning effort must be a non-empty string")
    return value.strip()
