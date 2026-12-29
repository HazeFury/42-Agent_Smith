"""Static check of the generated code, before it is executed.

First protection layer. It runs in the parent process: refused code never
reaches the worker, so nothing has been executed when the LLM gets the
message.
"""

import ast
from typing import Optional

from src.models.models_public import SandboxConfig

# Attributes that lead from any object to the internals of Python, and from
# there to everything the sandbox removed.
FORBIDDEN_ATTRIBUTES = frozenset(
    {
        # From a class to every class loaded in the process.
        "__base__",
        "__bases__",
        "__mro__",
        "__subclasses__",
        # From a function to its module, its code and its variables.
        "__globals__",
        "__builtins__",
        "__code__",
        "__closure__",
        "__self__",
        # From an annotation written as text to its compiled code.
        "__forward_code__",
        # Reading any attribute under a computed name.
        "__dict__",
        "__getattribute__",
        # From a module to its loader.
        "__loader__",
        "__spec__",
        # From an error or a generator to the running frames.
        "tb_frame",
        "f_back",
        "f_builtins",
        "f_code",
        "f_globals",
        "f_locals",
        "gi_code",
        "gi_frame",
        "cr_code",
        "cr_frame",
        "ag_code",
        "ag_frame",
    }
)

# In "case Point(a)", the class itself chooses which attribute is read, in
# __match_args__: its name can be computed, so it cannot be checked here.
POSITIONAL_PATTERN_REFUSAL = (
    "a class pattern with positional values is blocked by the sandbox. "
    "Write case Point(x=a) instead of case Point(a), and case int() as a "
    "instead of case int(a)"
)


def import_refusal(name: str, config: SandboxConfig) -> str:
    """Write the message of a refused import, for the LLM."""
    return (
        f"import of {name!r} is blocked by the sandbox. "
        f"Authorized imports: {', '.join(config.authorized_imports)}"
    )


def attribute_refusal(name: str) -> str:
    """Write the message of a refused attribute, for the LLM."""
    return (
        f"access to {name!r} is blocked by the sandbox. "
        "Solve the task without Python internals"
    )


def _names_in(node: ast.AST) -> list[str]:
    """List the attributes and special names that a node reads."""
    if isinstance(node, ast.Attribute):
        return [node.attr]
    if isinstance(node, ast.Name):
        return [node.id]
    if isinstance(node, ast.MatchClass):
        # "case object(__globals__=g)" reads the attribute __globals__.
        return node.kwd_attrs
    return []


def _imports_in(node: ast.AST) -> list[str]:
    """List the modules that a node imports."""
    if isinstance(node, ast.Import):
        return [alias.name for alias in node.names]
    if isinstance(node, ast.ImportFrom):
        # The dots of a relative import make a name that is never allowed.
        return ["." * node.level + (node.module or "")]
    return []


def check_code(code: str, config: SandboxConfig) -> Optional[str]:
    """Look for forbidden code, without running it.

    Imports, attributes and positional class patterns are checked.
    Only real code counts: the content of a string is not analyzed.

    Args:
        code: Python source code written by the LLM.
        config: Sandbox limits, for the authorized imports.

    Returns:
        The error message for the LLM, or None if the code can be run.
    """
    try:
        tree = ast.parse(code)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        # Not valid Python: the worker will report the usual error.
        return None
    for node in ast.walk(tree):
        for name in _imports_in(node):
            if not config.is_import_authorized(name):
                return f"ImportError: {import_refusal(name, config)}"
        for name in _names_in(node):
            if name in FORBIDDEN_ATTRIBUTES:
                return f"PermissionError: {attribute_refusal(name)}"
        if isinstance(node, ast.MatchClass) and node.patterns:
            return f"PermissionError: {POSITIONAL_PATTERN_REFUSAL}"
    return None
