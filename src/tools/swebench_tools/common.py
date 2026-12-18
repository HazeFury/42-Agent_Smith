"""Socle partagé par les neuf outils SWE-bench (étape 3.1).

Ce que les outils ont en commun, écrit une seule fois : la troncature des
observations, avec son marqueur chiffré, et les répertoires exclus de toute
recherche.
"""

from typing import Literal

#: Searching inside these is noise: binary objects, vendored code and
#: compiled bytecode, none of which the LLM can act on.
EXCLUDED_DIRS = (".git", ".venv", "__pycache__")


def truncate(
    text: str,
    max_lines: int,
    keep: Literal["head", "tail"] = "head",
) -> str:
    """Cut a long output down, saying how much was left out.

    The LLM must know that something is missing and how much, so that
    it can narrow its request instead of reasoning on a silent partial
    answer.

    Args:
        text: The full output.
        max_lines: How many lines to keep.
        keep: "head" for search and read tools, "tail" for command and
            test output, where the errors and the summary are.

    Returns:
        The text, cut down, with a marker saying how many lines of the
        whole output are shown.
    """
    lines = text.splitlines()
    if len(lines) <= max_lines:
        return text

    kept = (
        lines[len(lines) - max_lines:] if keep == "tail"
        else lines[:max_lines]
    )
    information = f"[Truncated: showing {max_lines} of {len(lines)} lines]"
    parts = [information, *kept] if keep == "tail" else [*kept, information]
    return "\n".join(parts)
