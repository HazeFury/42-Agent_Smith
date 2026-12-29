"""Command line functions shared by the two agents."""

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
        argv: Arguments to parse. None reads the real command line.

    Returns:
        The values of ``task_file``, ``output``, ``model_name`` and
        ``provider_url``.

    Raises:
        SystemExit: On ``--help`` or invalid arguments.
    """
    parser = argparse.ArgumentParser(prog=prog)
    parser.add_argument("--task-file", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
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
    """Read and check a task file.

    Args:
        path: JSON file of the task.
        model: Pydantic class of the task, such as MBPPTaskInput.

    Returns:
        The task, as an instance of ``model``.

    Raises:
        TaskValidationError: If the file cannot be read or is not valid.
    """
    try:
        content = path.read_text(encoding="utf-8")
        return model.model_validate_json(content)
    except (OSError, UnicodeDecodeError, ValidationError) as err:
        raise TaskValidationError(f"Cannot load task {path}: {err}") from err


def check_output_path(path: Path) -> None:
    """Stop now if the solution file cannot be written later.

    The solution is written at the end of the run. A bad path found at that
    moment would lose all the work.

    Args:
        path: The file given with ``--output``.

    Raises:
        SystemExit: If the path is a directory, or if its parent cannot be
            created or written.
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
