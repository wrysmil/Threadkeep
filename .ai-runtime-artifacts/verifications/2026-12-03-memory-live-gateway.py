"""Start the live memory test instance without copying saved provider credentials."""

import json
from pathlib import Path

from nanobot.channels import manager
from nanobot.cli import gateway_runtime
from nanobot.config import loader

ARTIFACTS = Path(__file__).resolve().parent
# Keep session atomic-write paths below Windows' legacy path limit.
ROOT = Path("D:/studyspace/project/Zhixu/.ai-runtime-artifacts/verifications/memory-live")
CONFIG = ROOT / "config.json"
ORIGINAL_LOAD = loader.load_config


def main() -> None:
    saved = ORIGINAL_LOAD()
    preset = saved.resolve_preset()
    ROOT.mkdir(exist_ok=True)
    CONFIG.write_text(json.dumps({
        "agents": {"defaults": {
            "workspace": str(ROOT / "workspace"),
            "model": preset.model,
            "provider": preset.provider,
            "memoryEnabled": True,
            "memorySearchBackend": "fts5",
            "dream": {"enabled": False},
            "consolidate": {"enabled": False},
        }},
        "channels": {"websocket": {
            "enabled": True, "host": "127.0.0.1", "port": 18765, "path": "/ws",
            "tokenIssuePath": "/api/ws-token", "tokenIssueSecret": "synthetic-memory-live-test",
        }},
        "gateway": {"host": "127.0.0.1", "port": 18766, "heartbeat": {"enabled": False}},
        "evaluation": {"enabled": False},
        "trajectory": {"enabled": True},
        "tools": {"restrictToWorkspace": True},
    }), encoding="utf-8")
    loader.set_config_path(CONFIG)

    def load_instance(path: Path | None = None):
        config = ORIGINAL_LOAD(path)
        if path is None or Path(path).resolve() == CONFIG:
            config.providers = saved.providers.model_copy(deep=True)
        return config

    loader.load_config = load_instance
    manager._default_webui_dist = lambda: ARTIFACTS / "2026-12-03-memory-write-review-web-dist"
    gateway_runtime._run_gateway(load_instance(), webui_bundle_mode="skip")


if __name__ == "__main__":
    main()
