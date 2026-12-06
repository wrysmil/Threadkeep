"""Runtime log visibility controls shared by CLI commands."""

from loguru import logger

__all__ = ["_set_threadkeep_logs"]


def _set_threadkeep_logs(enabled: bool) -> None:
    if enabled:
        logger.enable("threadkeep")
    else:
        logger.disable("threadkeep")
