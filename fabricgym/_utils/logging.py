"""
Structured logging setup for FabricGym.

Configures structlog for machine-readable JSON logs.
"""

import logging
import sys
from typing import Any, Optional, cast

import structlog


def configure_logging(level: str = "INFO", json_output: bool = False) -> None:
    """
    Configure structlog for FabricGym.

    Args:
        level: Log level (DEBUG, INFO, WARNING, ERROR, CRITICAL)
        json_output: Output JSON format (default: False = human-readable)

    Example:
        >>> configure_logging(level="DEBUG", json_output=True)
        >>> logger = structlog.get_logger()
        >>> logger.info("run_started", run_id="2026-10-01T10-00-00")
    """
    # Set stdlib logging level
    logging.basicConfig(
        format="%(message)s", stream=sys.stdout, level=getattr(logging, level.upper())
    )

    # Configure structlog processors
    processors: list[Any] = [
        structlog.contextvars.merge_contextvars,
        structlog.processors.add_log_level,
        structlog.processors.TimeStamper(fmt="iso"),
    ]

    if json_output:
        # JSON output for production/machine parsing
        processors.append(structlog.processors.JSONRenderer())
    else:
        # Human-readable output for development. Colors only when stdout is
        # a real terminal — redirected logs (`> run.log`, nohup) must stay
        # free of ANSI escape codes.
        processors.extend([structlog.dev.ConsoleRenderer(colors=sys.stdout.isatty())])

    structlog.configure(
        processors=cast(Any, processors),
        wrapper_class=structlog.make_filtering_bound_logger(getattr(logging, level.upper())),
        context_class=dict,
        logger_factory=structlog.PrintLoggerFactory(),
        cache_logger_on_first_use=True,
    )


def get_logger(name: Optional[str] = None) -> structlog.stdlib.BoundLogger:
    """
    Get a structlog logger.

    Args:
        name: Logger name (typically __name__)

    Returns:
        Bound logger instance

    Example:
        >>> logger = get_logger(__name__)
        >>> logger.info("task_started", task_id=123)
    """
    if name:
        return cast(structlog.stdlib.BoundLogger, structlog.get_logger(name))
    return cast(structlog.stdlib.BoundLogger, structlog.get_logger())


def quiet_by_default() -> None:
    """
    Filter log events below WARNING unless something has configured structlog.

    structlog's unconfigured default prints every level, so an ordinary command
    would show debug lines. A later `configure_logging` call replaces this.
    """
    if structlog.is_configured():
        return
    structlog.configure(wrapper_class=structlog.make_filtering_bound_logger(logging.WARNING))
