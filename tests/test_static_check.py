"""Tests of the static check of the generated code (no process started)."""

from typing import Optional

import pytest

from src.models.models_public import SandboxConfig
from src.sandbox.static_check import check_code


@pytest.mark.parametrize(
    "code, refused",
    [
        ("import os", "ImportError: import of 'os'"),
        ("import math, sys", "ImportError: import of 'sys'"),
        ("from os.path import join", "ImportError: import of 'os.path'"),
        ("from . import x", "ImportError: import of '.'"),
        ("if False:\n    import socket", "ImportError: import of 'socket'"),
        ("f.__globals__", "PermissionError: access to '__globals__'"),
        ("__builtins__", "PermissionError: access to '__builtins__'"),
        (
            "match f:\n    case object(__globals__=g):\n        pass",
            "PermissionError: access to '__globals__'",
        ),
        (
            "match p:\n    case Point(a, y=b):\n        pass",
            "PermissionError: a class pattern with positional values",
        ),
        (
            "match p:\n    case Point(x=a) | [int() as a, *_]:\n        pass",
            None,
        ),
        ("import math\nfrom collections.abc import Sized", None),
        ("class A:\n    def __init__(self):\n        self._x = 1", None),
        ("print(type(1).__name__, (1).__class__)", None),
        # The content of a string is data, for example a file to edit.
        ("edit_file('a.py', 'import os', 'x.__dict__')", None),
        # Invalid code is reported by the worker, as usual.
        ("def f(:", None),
        ("x = '\0'", None),
        ("(" * 5000, None),
    ],
)
def test_check_code(code: str, refused: Optional[str]) -> None:
    message = check_code(code, SandboxConfig())
    if refused is None:
        assert message is None
    else:
        assert message is not None and message.startswith(refused)
