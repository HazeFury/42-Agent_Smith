"""Command line helpers shared by agent_mbpp and agent_swebench."""

import argparse
import os
import sys
from pathlib import Path
from typing import TypeVar

from pydantic import BaseModel, ValidationError

from src.core.exceptions import TaskValidationError

TaskT = TypeVar("TaskT", bound=BaseModel)
"""Class of a task: MBPPTaskInput, SWEBenchTaskInput..."""


def parse_args(
    prog: str, argv: list[str] | None = None
) -> argparse.Namespace:
    """Parse the command line of an agent.

    Args:
        prog: Name of the program, shown by ``--help``.
        argv: Arguments to parse; ``sys.argv[1:]`` if None.

    Returns:
        The namespace with ``task_file``, ``output``, ``model_name`` and
        ``provider_url``.

    Raises:
        SystemExit: On ``--help`` or on invalid or missing arguments.
    """
    parser = argparse.ArgumentParser(prog=prog)
    parser.add_argument("--task-file", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    # Left out, every configured provider is used, each with its own
    # model, and the fallback between them stays available. Either
    # option pins the run to a single provider, for debugging and for
    # measuring one model.
    parser.add_argument(
        "--model-name",
        type=str,
        required=False,
        default=None,
        help="use only this model, disabling the provider fallback",
    )
    parser.add_argument(
        "--provider-url",
        type=str,
        required=False,
        default=None,
        help="use only this provider, disabling the provider fallback",
    )
    return parser.parse_args(argv)


def load_task(path: Path, model: type[TaskT]) -> TaskT:
    """Read and validate a task file.

    Args:
        path: JSON file of the task.
        model: Pydantic class the file must match, e.g. MBPPTaskInput.

    Returns:
        The validated task, an instance of ``model``.

    Raises:
        TaskValidationError: If the file cannot be read, is not UTF-8 or
            does not match ``model``.
    """
    try:
        content = path.read_text(encoding="utf-8")
        return model.model_validate_json(content)
    except (OSError, UnicodeDecodeError, ValidationError) as err:
        raise TaskValidationError(f"Cannot load task {path}: {err}") from err


def check_output_path(path: Path) -> None:
    """Fail now if the solution could not be written later.

    Called before the agent runs, because the solution is written only
    once the task is over: an unusable path discovered at that point
    costs the whole run and loses its result.

    ``--output`` is a file named by the caller, as the moulinette reads
    back the very path it passed, so a directory is refused instead of
    being filled with a name of our own.

    Args:
        path: The ``--output`` path, a file to create or overwrite.

    Raises:
        SystemExit: If the path is a directory, or if its parent is
            missing and cannot be created, or is not writable.
    """
    if path.is_dir():
        sys.exit(
            f"--output must be a file, not a directory: {path}\n"
            f"Name the file, for instance "
            f"{path / '<benchmark>_solution.json'}."
        )
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
    except OSError as err:
        sys.exit(f"--output directory cannot be created: {err}")
    if not os.access(path.parent, os.W_OK):
        sys.exit(f"--output directory is not writable: {path.parent}")
