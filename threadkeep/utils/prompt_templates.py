"""Load and render agent system prompt templates (Jinja2) under threadkeep/templates/.

Agent prompts live in ``templates/agent/`` (pass names like ``agent/identity.md``).
Shared copy lives under ``agent/_snippets/`` and is included via
``{% include 'agent/_snippets/....md' %}``.
"""

from functools import lru_cache
from pathlib import Path
from typing import Any

from jinja2 import Environment, FileSystemLoader

_TEMPLATES_ROOT = Path(__file__).resolve().parent.parent / "templates"


@lru_cache
def _environment() -> Environment:
    # Plain-text prompts: do not HTML-escape variable values.
    return Environment(
        loader=FileSystemLoader(str(_TEMPLATES_ROOT)),
        autoescape=False,
        trim_blocks=True,
        lstrip_blocks=True,
    )


def render_template(name: str, *, strip: bool = False, **kwargs: Any) -> str:
    """Render ``name`` (e.g. ``agent/identity.md``, ``agent/platform_policy.md``) under ``templates/``.

    Use ``strip=True`` for single-line user-facing strings when the file ends
    with a trailing newline you do not want preserved.
    """
    env = _environment()
    override: str | None = None
    try:
        from threadkeep.observability.langfuse_prompts import prompt_snapshot, record_used

        snapshot = prompt_snapshot(name)
        if snapshot is not None:
            _, override, version = snapshot
            record_used(name, version)
    except Exception:
        override = None
    if override is not None:
        text = env.from_string(override).render(**kwargs)
    else:
        text = env.get_template(name).render(**kwargs)
    return text.rstrip() if strip else text
