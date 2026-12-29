"""Convert the paths given by the LLM into real paths."""

import os
from pathlib import Path

from src.core.exceptions import ToolError

# The LLM always sees this path, even if the repository is somewhere else.
PROMPT_ROOT = "/testbed"


def resolve_path(filepath_llm: str, testbed_path: str) -> str:
    """Convert a path given by the LLM into a real path of the repository.

    The LLM often writes paths under /testbed. This prefix is replaced by the
    real root of the repository.

    Args:
        filepath_llm: Path under /testbed, real path, or relative path.
        testbed_path: Real root of the repository, as an absolute path.

    Returns:
        An absolute path inside the repository.

    Raises:
        ToolError: If the path is outside the repository.
    """
    path_llm = Path(filepath_llm)
    if path_llm.is_relative_to(PROMPT_ROOT):
        path_llm = path_llm.relative_to(PROMPT_ROOT)
        # normpath removes the "..", which could lead outside the repository.
    resolved_path = os.path.normpath(Path(testbed_path) / path_llm)

    if not Path(resolved_path).is_relative_to(testbed_path):
        raise ToolError(
            f"{filepath_llm} is outside the repository ({PROMPT_ROOT}). "
            f"Give a path inside it."
        )
    return resolved_path
