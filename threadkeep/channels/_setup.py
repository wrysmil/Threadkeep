"""Resolve channel-owned setup contracts for settings consumers."""

from __future__ import annotations

from typing import TYPE_CHECKING

from threadkeep.channels.contracts import ChannelSetupSpec

if TYPE_CHECKING:
    from threadkeep.channels.plugin import ChannelPlugin


def channel_setup_spec(
    name: str,
    *,
    plugin: ChannelPlugin | None = None,
) -> ChannelSetupSpec | None:
    """Return the setup contract declared by one channel descriptor."""
    if plugin is None:
        from threadkeep.channels.registry import load_channel_plugin

        plugin = load_channel_plugin(name)
    return plugin.setup
