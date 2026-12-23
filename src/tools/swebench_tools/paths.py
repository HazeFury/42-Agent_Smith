"""Map the paths the model gives onto the real repository."""

import os
from pathlib import Path

from src.core.exceptions import ToolError

#: What the prompt always calls the repository root, in both modes.
#: Absolute, like the paths the model writes: a relative value here
#: would never match them, and every path would be refused.
PROMPT_ROOT = "/testbed"


def resolve_path(filepath_llm: str, testbed_path: str) -> str:
    """Turn a path the model gave into a real path inside the repository.

    The prompt always says /testbed, in both modes. Here that prefix
    becomes the real root. The result is normalised, so that '..' is
    resolved before the path is checked, and refused if it leaves the
    repository.

    Args:
        filepath_llm: Path as the model wrote it: under /testbed, or
            relative to the repository.
        testbed_path: The real root. Must be absolute and normalised
            already.

    Returns:
        An absolute path inside the repository.

    Raises:
        ToolError: If the path leaves the repository.
    """

    path_llm = Path(filepath_llm)
    if path_llm.is_relative_to(PROMPT_ROOT):
        # enlève testbed/
        path_llm = path_llm.relative_to(PROMPT_ROOT)
        # ajoute le vrai chemin de testbed_path,
        # contenu dans la variable d'environnement
        # et normalise en retirant les ./ et ../
    resolved_path = os.path.normpath(Path(testbed_path)/path_llm)

    if not Path(resolved_path).is_relative_to(testbed_path):
        raise ToolError(
            f"{filepath_llm} is outside the repository ({PROMPT_ROOT}). "
            f"Give a path inside it."
        )
    return resolved_path


def to_prompt_path(real_path: str, testbed_path: str) -> str:
    """Turn a real path back into the /testbed path the model knows.

    The inverse of resolve_path, for every tool that returns paths. A
    path outside the repository is returned unchanged: it should not
    happen, and hiding it would be worse than showing it.
    """
    path = Path(real_path)
    if path.is_relative_to(testbed_path):
        return str(Path(PROMPT_ROOT) / path.relative_to(testbed_path))
    return real_path
