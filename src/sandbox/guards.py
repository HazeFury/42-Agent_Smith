"""Protections installed inside the sandbox worker process.

Second and third protection layers: they act while the generated code
runs, and also catch what the static check cannot see.
"""

import builtins
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from src.models.models_public import SandboxConfig
from src.sandbox.static_check import import_refusal

# datetime.strptime() imports this module from its C code, which calls the
# __import__ of the sandbox namespace as if the LLM had written the import.
INTERNAL_IMPORTS = {"_strptime"}


def make_safe_import(config: SandboxConfig) -> Callable[..., Any]:
    """Build the __import__ of the generated code.

    Python calls the __import__ found in the builtins of the code that
    holds the import statement. Replacing it in the sandbox namespace
    therefore filters the generated code only: an authorized module such
    as random can still import os for its own needs.
    """

    def safe_import(
        name: str,
        globals: Mapping[str, object] | None = None,
        locals: Mapping[str, object] | None = None,
        fromlist: Sequence[str] | None = (),
        level: int = 0,
    ) -> Any:
        """Import a module if the config authorizes it."""
        # level > 0 is a relative import ("from . import x").
        if level > 0 or not (
            config.is_import_authorized(name) or name in INTERNAL_IMPORTS
        ):
            raise ImportError(import_refusal(name, config))
        return builtins.__import__(name, None, None, fromlist or ())

    return safe_import


def build_safe_builtins(config: SandboxConfig) -> dict[str, Any]:
    """Build the builtins that the generated code can use."""
    return {
        **vars(builtins),
        "__import__": make_safe_import(config),
    }


def harden_worker(config: SandboxConfig) -> None:
    """Restrict the current process, for good.

    Called once by the worker, before it runs any generated code. The
    order matters, because each step takes away something that the
    previous ones need:

    1. die with the parent process (step 7.1): needs ctypes, which the
       audit hook forbids;
    2. memory limit (step 6.1);
    3. audit hook (steps 3.4, 4.3 and 5.1): last, since it cannot be
       removed and also applies to the code of the worker.

    An exception raised here stops the worker before it is ready: the
    sandbox does not start rather than running without its protections.

    Nothing is installed yet: see the steps of the roadmap.

    Args:
        config: Sandbox limits to apply.
    """
