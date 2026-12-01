"""Tests for graceful shutdown on signals (src.core.shutdown).

These tests send real signals to the pytest process. The autouse
``restore_handlers`` fixture puts the original handlers back after each
case; without it, one test would leave the next one with a foreign
handler installed.
"""

from __future__ import annotations

import os
import signal
from typing import Any, Dict, Iterator, List

import pytest

from src.core.shutdown import (
    EXIT_CODE_BASE,
    SHUTDOWN_SIGNALS,
    ShutdownRequested,
    exit_code_for,
    install_signal_handlers,
)


@pytest.fixture(autouse=True)
def restore_handlers() -> Iterator[None]:
    """Restore the original signal handlers after each test."""
    saved: Dict[int, Any] = {
        signum: signal.getsignal(signum) for signum in SHUTDOWN_SIGNALS
    }
    yield
    for signum, handler in saved.items():
        signal.signal(signum, handler)


class TestExitCodes:
    """The POSIX convention is respected."""

    def test_sigterm_gives_143(self) -> None:
        """SIGTERM is 15, hence 128 + 15."""
        assert exit_code_for(signal.SIGTERM) == 143

    def test_sigint_gives_130(self) -> None:
        """SIGINT is 2, hence 128 + 2 — same as a shell."""
        assert exit_code_for(signal.SIGINT) == 130

    def test_base_matches_the_convention(self) -> None:
        """The base is the one POSIX shells use."""
        assert EXIT_CODE_BASE == 128


class TestShutdownRequested:
    """The exception carries the signal and the right exit code."""

    def test_it_is_a_system_exit(self) -> None:
        """Deriving from SystemExit is the heart of the mechanism."""
        error = ShutdownRequested(signal.SIGTERM)
        assert isinstance(error, SystemExit)
        assert isinstance(error, BaseException)

    def test_a_broad_except_exception_does_not_catch_it(self) -> None:
        """A broad ``except Exception`` must not swallow it by accident."""
        caught = False
        try:
            try:
                raise ShutdownRequested(signal.SIGTERM)
            except Exception:  # noqa: B902 - that is exactly the test
                caught = True
        except SystemExit:
            pass
        assert caught is False

    def test_it_carries_the_signal_and_the_code(self) -> None:
        """The signal number and the exit code are both exposed."""
        error = ShutdownRequested(signal.SIGINT)
        assert error.signum == signal.SIGINT
        assert error.code == 130

    def test_it_names_the_signal(self) -> None:
        """The message names the signal rather than its number."""
        assert "SIGTERM" in str(ShutdownRequested(signal.SIGTERM))


class TestSignalHandling:
    """The signal becomes a propagating exception."""

    def test_sigterm_raises_shutdown_requested(self) -> None:
        """The signal is converted, not ignored."""
        install_signal_handlers()

        with pytest.raises(ShutdownRequested) as caught:
            os.kill(os.getpid(), signal.SIGTERM)
            # A signal is delivered between two bytecodes; this loop
            # guarantees a delivery point.
            for _ in range(1_000_000):
                pass

        assert caught.value.signum == signal.SIGTERM

    def test_finally_blocks_still_run(self) -> None:
        """Existing cleanup runs: that is the whole point."""
        install_signal_handlers()
        cleaned: List[str] = []

        with pytest.raises(ShutdownRequested):
            try:
                os.kill(os.getpid(), signal.SIGTERM)
                for _ in range(1_000_000):
                    pass
            finally:
                cleaned.append("container stopped")

        assert cleaned == ["container stopped"]

    def test_context_managers_are_exited(self) -> None:
        """A context manager's ``__exit__`` is called."""
        install_signal_handlers()
        closed: List[str] = []

        class Resource:
            """Stand in for a SandboxRunner or a Docker container."""

            def __enter__(self) -> "Resource":
                """Acquire the resource."""
                return self

            def __exit__(self, *exc_info: Any) -> None:
                """Release the resource."""
                closed.append("closed")

        with pytest.raises(ShutdownRequested):
            with Resource():
                os.kill(os.getpid(), signal.SIGTERM)
                for _ in range(1_000_000):
                    pass

        assert closed == ["closed"]

    def test_a_second_signal_does_not_interrupt_cleanup(self) -> None:
        """Once a shutdown started, later signals are ignored."""
        install_signal_handlers()
        cleaned: List[str] = []

        with pytest.raises(ShutdownRequested) as caught:
            try:
                os.kill(os.getpid(), signal.SIGTERM)
                for _ in range(1_000_000):
                    pass
            finally:
                os.kill(os.getpid(), signal.SIGINT)
                for _ in range(1_000_000):
                    pass
                cleaned.append("done")

        assert cleaned == ["done"]
        assert caught.value.signum == signal.SIGTERM
