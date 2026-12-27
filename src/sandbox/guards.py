"""Protections installed inside the sandbox worker process.

Second and third protection layers: they act while the generated code
runs, and also catch what the static check cannot see.
"""

from src.models.models_public import SandboxConfig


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
