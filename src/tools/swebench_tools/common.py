"""Code shared by the SWE-bench tools."""

from typing import Literal

EXCLUDED_DIRS = (".git", ".venv", "__pycache__")


def truncate(
    text: str,
    max_lines: int,
    keep: Literal["head", "tail"] = "head",
) -> str:
    """Shorten a long text and say how much was removed.

    The LLM must know that something is missing, so that it can ask for less.

    Args:
        text: The full text.
        max_lines: Number of lines to keep.
        keep: "head" keeps the start, "tail" keeps the end.

    Returns:
        The text, with a line that says how many lines are shown.
    """
    lines = text.splitlines()
    if len(lines) <= max_lines:
        return text

    kept = (
        lines[len(lines) - max_lines :]
        if keep == "tail"
        else lines[:max_lines]
    )
    information = f"[Truncated: showing {max_lines} of {len(lines)} lines]"
    parts = [information, *kept] if keep == "tail" else [*kept, information]
    return "\n".join(parts)
