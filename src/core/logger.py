"""Logs of Agent Smith.

All the logs go to stderr, because stdout is used by the MCP protocol and by
the moulinette.
"""

import logging
import os
import sys


def setup_agent_logging(level: str | None = None) -> None:
    """Configure the ``agent_smith`` logger to write to stderr.

    Call it once, at the start of a program.

    Args:
        level: Lowest level to show, such as "DEBUG". None reads
            AGENT_SMITH_LOG_LEVEL, and uses "INFO" if it is not set.
    """
    level = level or os.environ.get("AGENT_SMITH_LOG_LEVEL", "INFO")

    logger = logging.getLogger("agent_smith")

    if not logger.handlers:
        numeric_level = getattr(logging, level.upper(), logging.INFO)
        logger.setLevel(numeric_level)

        handler = logging.StreamHandler(sys.stderr)
        formatter = logging.Formatter(
            fmt="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
            datefmt="%H:%M:%S",
        )
        handler.setFormatter(formatter)
        logger.addHandler(handler)

        # Without this line, each message could be printed twice.
        logger.propagate = False


def get_logger(module_name: str) -> logging.Logger:
    """Return the logger of a module.

    Args:
        module_name: Name of the module: pass ``__name__``.

    Returns:
        A child of the ``agent_smith`` logger.
    """
    if not logging.getLogger("agent_smith").handlers:
        setup_agent_logging()

    clean_name = module_name.removeprefix("src.")

    if not clean_name.startswith("agent_smith"):
        full_name = f"agent_smith.{clean_name}"
    else:
        full_name = clean_name

    return logging.getLogger(full_name)
