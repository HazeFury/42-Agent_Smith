"""Protections installed inside the sandbox worker process.

Second and third protection layers: they act while the generated code
runs, and also catch what the static check cannot see.
"""

import builtins
import ctypes
import operator
import os
import resource
import signal
import sys
import sysconfig
import typing
from collections.abc import Callable, Mapping, Sequence
from types import ModuleType
from typing import Any

from src.models.models_public import SandboxConfig
from src.sandbox.static_check import (
    FORBIDDEN_ATTRIBUTES,
    attribute_refusal,
    import_refusal,
)

# datetime.strptime() imports this module from its C code, which calls the
# __import__ of the sandbox namespace as if the LLM had written the import.
INTERNAL_IMPORTS = {"_strptime"}

# Everything else is absent, so that a forgotten or new builtin is blocked
# rather than allowed. __build_class__ is what runs a "class" statement.
SAFE_BUILTINS = """
    __build_class__ Ellipsis NotImplemented
    abs aiter all anext any ascii bin bool bytearray bytes callable chr
    classmethod complex dict dir divmod enumerate filter float
    format frozenset hash hex id int isinstance issubclass
    iter len list map max memoryview min next object oct ord pow print
    property range repr reversed round set slice sorted
    staticmethod str sum super tuple type zip
""".split()

# Removed too, but an LLM may try them: a clear message beats a NameError.
DISABLED_BUILTINS = """
    breakpoint compile eval exec exit globals help input locals quit vars
""".split()

# Audit events that are always refused, by prefix: Python raises them just
# before it starts or kills a process, calls C code (ctypes) or uses the
# network. The pipe to the parent already exists, so it is not concerned.
FORBIDDEN_EVENTS = (
    "subprocess.",
    "os.system",
    "os.exec",
    "os.posix_spawn",
    "os.fork",
    "os.kill",
    "pty.",
    "ctypes.",
    "socket.",
)

# Audit events about files, with the number of paths they start with.
READ_EVENTS = {"os.listdir": 1, "os.scandir": 1}
CHANGE_EVENTS = {
    "os.chdir": 1,
    "os.mkdir": 1,
    "os.rmdir": 1,
    "os.remove": 1,
    "os.truncate": 1,
    "os.chmod": 1,
    "os.chown": 1,
    "os.utime": 1,
    "os.rename": 2,
    "os.link": 2,
    "os.symlink": 2,
}

# Public names removed from an authorized module, because they read
# attributes by name from C code, which check_names cannot see.
# Formatter().get_field("0.__globals__", ...) returns the real object,
# while str.format() only gives its text.
HIDDEN_ATTRIBUTES = {"string": {"Formatter"}}

# From <linux/prctl.h>: "send me this signal when my parent dies".
PR_SET_PDEATHSIG = 1

WRITE_FLAGS = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC


def check_names(function: Callable[..., Any]) -> Callable[..., Any]:
    """Wrap a function that reads attributes by name, such as getattr.

    The static check sees x.__globals__ but not getattr(x, name), whose
    name is only known while the code runs. Every string argument is
    checked, dotted names ("a.b") included.
    """

    def checked(*args: Any, **kwargs: Any) -> Any:
        for arg in args:
            if isinstance(arg, str):
                # str.split, because arg.split could be overridden.
                for name in str.split(arg, "."):
                    if name in FORBIDDEN_ATTRIBUTES:
                        raise PermissionError(attribute_refusal(name))
        return function(*args, **kwargs)

    return checked


def filter_module(
    module: ModuleType,
    name: str,
    config: SandboxConfig,
    copies: dict[str, ModuleType],
) -> ModuleType:
    """Copy a module without what it lets see of the forbidden ones.

    Many modules hold others in their attributes: typing.sys and
    random._os would give access to sys and os without any import. The
    copy has no private name, no name of HIDDEN_ATTRIBUTES and no module
    that is not authorized. Its functions are the original ones, so they
    work as usual.

    Args:
        module: The real module.
        name: Its dotted name, as written in an import.
        config: Sandbox limits, for the authorized imports.
        copies: Copies already made, because modules can hold each other.
    """
    if name in copies:
        return copies[name]
    copy = copies[name] = ModuleType(name, module.__doc__)
    authorized = config.is_import_authorized(name) or name in INTERNAL_IMPORTS
    for key, value in vars(module).items():
        if key.startswith("_") or key in HIDDEN_ATTRIBUTES.get(name, ()):
            continue
        if isinstance(value, ModuleType):
            # A real submodule (collections.abc) is copied in turn, and
            # stays empty if it is not authorized. Any other module is
            # known by its own name: typing.sys is sys.
            child = f"{name}.{key}"
            if sys.modules.get(child) is not value:
                child = value.__name__
                if not config.is_import_authorized(child):
                    continue
            setattr(copy, key, filter_module(value, child, config, copies))
        elif authorized:
            if value is operator.attrgetter or value is operator.methodcaller:
                value = check_names(value)
            setattr(copy, key, value)
    return copy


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
        module = builtins.__import__(name, None, None, fromlist or ())
        # "import a.b" returns a, but "from a.b import c" returns a.b.
        if not fromlist:
            name = name.partition(".")[0]
        return filter_module(module, name, config, {})

    return safe_import


def path_refusal(path: str, config: SandboxConfig) -> str:
    """Write the message of a refused file access, for the LLM."""
    return (
        f"access to {path!r} is blocked by the sandbox. Allowed "
        f"directories: {', '.join(config.allowed_directories) or 'none'}"
    )


def make_safe_open(config: SandboxConfig) -> Callable[..., Any]:
    """Build the open() of the generated code, limited to some paths."""

    # No "opener" parameter: that function could return any open file.
    def safe_open(
        file: str | bytes | os.PathLike[Any],
        mode: str = "r",
        buffering: int = -1,
        encoding: str | None = None,
        errors: str | None = None,
        newline: str | None = None,
    ) -> Any:
        """Open a file of the allowed directories."""
        if isinstance(file, int):
            # An integer is a file that the worker already has open.
            raise PermissionError(
                "open() on a file descriptor is blocked by the sandbox. "
                "Give the path of a file"
            )
        path = os.fsdecode(file)
        if not config.is_path_authorized(path):
            raise PermissionError(path_refusal(path, config))
        return open(path, mode, buffering, encoding, errors, newline)

    return safe_open


def make_disabled(name: str) -> Callable[..., Any]:
    """Build the replacement of a removed builtin, which only raises."""

    def disabled(*args: Any, **kwargs: Any) -> Any:
        raise PermissionError(
            f"{name}() is disabled in the sandbox. Write your code without it"
        )

    return disabled


def build_safe_builtins(config: SandboxConfig) -> dict[str, Any]:
    """Build the builtins that the generated code can use.

    They are the SAFE_BUILTINS, every exception class, our own version of
    the dangerous functions that the code still needs, and a replacement
    that explains the refusal for DISABLED_BUILTINS.
    """
    exceptions = {
        name: value
        for name, value in vars(builtins).items()
        if isinstance(value, type) and issubclass(value, BaseException)
    }
    return {
        **{name: getattr(builtins, name) for name in SAFE_BUILTINS},
        **{name: make_disabled(name) for name in DISABLED_BUILTINS},
        **exceptions,
        "__import__": make_safe_import(config),
        "open": make_safe_open(config),
        **{
            function.__name__: check_names(function)
            for function in (getattr, hasattr, setattr, delattr)
        },
    }


def disable_text_annotations() -> None:
    """Refuse to evaluate the annotations written as text (x: "int").

    Python runs that text as code, which the static check never saw.
    typing.get_type_hints(), functools.singledispatch() and List["int"]
    all go through this method: blocking it covers them all. Writing such
    annotations, or evaluating normal ones (x: int), still works.
    """

    def refused(*args: Any, **kwargs: Any) -> Any:
        raise PermissionError(
            "evaluating an annotation written as text is blocked by the "
            "sandbox. Write x: int instead of x: 'int'"
        )

    setattr(typing.ForwardRef, "_evaluate", refused)


def install_audit_hook(config: SandboxConfig) -> None:
    """Make Python itself refuse the dangerous actions.

    Python calls the hook before each sensitive action, wherever it comes
    from: this covers the modules that a config could authorize, such as
    os. A hook cannot be removed.
    """
    # Importing an authorized module reads its files, wherever Python is
    # installed: these directories stay readable, but not writable.
    python_files = SandboxConfig(
        allowed_directories=[
            sysconfig.get_path(name)
            for name in ("stdlib", "purelib", "platlib")
        ]
    )

    def check_path(path: Any, read_only: bool) -> None:
        if isinstance(path, int):
            return  # a file already open, hence already checked
        # os.listdir() without argument reads the current directory.
        name = "." if path is None else os.fsdecode(path)
        if config.is_path_authorized(name):
            return
        if read_only and python_files.is_path_authorized(name):
            return
        raise PermissionError(path_refusal(name, config))

    def hook(event: str, args: tuple[Any, ...]) -> None:
        if event.startswith(FORBIDDEN_EVENTS):
            raise PermissionError(
                f"{event} is blocked by the sandbox. Your code can only "
                "compute: no other process, no network"
            )
        if event == "open":
            path, _, flags = args
            check_path(path, read_only=not flags & WRITE_FLAGS)
        for path in args[: READ_EVENTS.get(event, 0)]:
            check_path(path, read_only=True)
        for path in args[: CHANGE_EVENTS.get(event, 0)]:
            check_path(path, read_only=False)

    sys.addaudithook(hook)


def die_with_parent() -> None:
    """Ask Linux to kill the worker as soon as the agent dies.

    Even "kill -9" on the agent then leaves nothing behind. Python has no
    function for it, hence the direct call to the C function prctl().
    Linux watches the thread that started the worker: that thread must
    live as long as the sandbox.
    """
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(PR_SET_PDEATHSIG, signal.SIGKILL) != 0:
        raise OSError(ctypes.get_errno(), "prctl() failed")


def limit_memory(config: SandboxConfig) -> None:
    """Make Linux refuse any memory above max_memory_mb.

    An allocation over the limit raises MemoryError. The limit counts the
    whole address space of the worker, Python and its libraries included:
    about 45 MB are used before the generated code starts.
    """
    limit = config.max_memory_mb * 1024 * 1024
    # Soft and hard limits: the hard one cannot be raised afterwards.
    resource.setrlimit(resource.RLIMIT_AS, (limit, limit))


def harden_worker(config: SandboxConfig) -> None:
    """Restrict the current process, for good.

    Called once by the worker, before it runs any generated code. The
    order matters, because each step takes away something that the
    previous ones need:

    1. die with the parent process: needs ctypes, which the audit hook
       forbids;
    2. memory limit;
    3. no evaluation of the annotations written as text;
    4. audit hook: last, since it cannot be removed and also applies to
       the code of the worker.

    An exception raised here stops the worker before it is ready: the
    sandbox does not start rather than running without its protections.

    Args:
        config: Sandbox limits to apply.
    """
    die_with_parent()
    limit_memory(config)
    disable_text_annotations()
    install_audit_hook(config)
