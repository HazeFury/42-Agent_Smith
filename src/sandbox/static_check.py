"""Static check of the generated code, before it is executed.

First protection layer. It runs in the parent process: refused code never
reaches the worker, so nothing has been executed when the LLM gets the
message.
"""

from typing import Optional

from src.models.models_public import SandboxConfig


def import_refusal(name: str, config: SandboxConfig) -> str:
    """Write the message of a refused import, for the LLM."""
    return (
        f"import of {name!r} is blocked by the sandbox. "
        f"Authorized imports: {', '.join(config.authorized_imports)}"
    )


def check_code(code: str, config: SandboxConfig) -> Optional[str]:
    """Look for forbidden constructs in the code, without running it.

    Nothing is refused yet: the rules come with step 3.1 of the roadmap.

    Args:
        code: Python source code written by the LLM.
        config: Sandbox limits, for the authorized imports.

    Returns:
        The error message for the LLM, or None if the code can be run.
    """
    return None
