"""Clean stop on SIGTERM and SIGINT.

When the time is over, the moulinette sends SIGTERM, waits 10 seconds, then
sends SIGKILL. By default, SIGTERM stops Python at once: the cleanup code does
not run, and the Docker container stays alive.

Here, the signal becomes an exception, ShutdownRequested, so the ``finally``
blocks and the ``with`` statements still clean up. The two agents and the
``sandbox`` command install the handlers.
"""

from __future__ import annotations

import signal
from types import FrameType
from typing import Optional, Tuple

# The grader sends SIGTERM. Ctrl+C sends SIGINT.
SHUTDOWN_SIGNALS: Tuple[signal.Signals, ...] = (
    signal.SIGTERM,
    signal.SIGINT,
)

# Unix rule: a program stopped by signal N exits with 128 + N.
EXIT_CODE_BASE = 128


def exit_code_for(signum: int) -> int:
    """Return the exit code for a signal, as a shell does.

    SIGTERM gives 143 (128 + 15) and SIGINT gives 130 (128 + 2).

    Args:
        signum: Number of the signal.

    Returns:
        The exit code of the program.
    """
    return EXIT_CODE_BASE + signum


class ShutdownRequested(SystemExit):
    """Raised when a signal asks the program to stop.

    It inherits from SystemExit: ``except Exception`` does not catch it, and
    the ``finally`` blocks still run.
    """

    def __init__(self, signum: int) -> None:
        """Store the signal and set the exit code.

        Args:
            signum: Number of the signal.
        """
        super().__init__(exit_code_for(signum))
        self.signum = signum

    def __str__(self) -> str:
        """Return the name of the signal."""
        return f"{signal.Signals(self.signum).name} received"


def install_signal_handlers(
    signals: Tuple[signal.Signals, ...] = SHUTDOWN_SIGNALS,
) -> None:
    """Turn the stop signals into a ShutdownRequested exception.

    Call it at the start of ``main()``, before creating the sandbox or the
    container.

    Args:
        signals: Signals to catch.

    Raises:
        ValueError: If it is not called from the main thread.
    """
    for signum in signals:
        signal.signal(signum, _raise_shutdown)


def _raise_shutdown(signum: int, frame: Optional[FrameType]) -> None:
    """Raise ShutdownRequested when a signal arrives.

    The next signals are ignored, so that they do not stop the cleanup.

    Args:
        signum: Number of the signal.
        frame: Not used, but Python always gives it.

    Raises:
        ShutdownRequested: Always.
    """
    for handled in SHUTDOWN_SIGNALS:
        signal.signal(handled, signal.SIG_IGN)
    raise ShutdownRequested(signum)
