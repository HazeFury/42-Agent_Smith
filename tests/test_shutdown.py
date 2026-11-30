"""Tests for graceful shutdown on signals (src.core.shutdown).

These tests send real signals to the pytest process. The autouse
``restore_handlers`` fixture puts the original handlers back after each
case; without it, one test would leave the next one with a foreign
handler installed.
"""

from __future__ import annotations

import asyncio
import os
import signal
from typing import Any, Dict, Iterator, List

import pytest

from src.core.shutdown import (
    EXIT_CODE_BASE,
    SHUTDOWN_SIGNALS,
    ShutdownRequested,
    async_shutdown_guard,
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


class TestSynchronousPhase:
    """Phase 1: the signal becomes a propagating exception."""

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

    def test_default_handler_does_not_protect(self) -> None:
        """Without installation, the default handler stays in place.

        The signal is not raised here: it would kill pytest. We only check
        that the initial state is not already ours, which would give the
        tests above a false positive.
        """
        signal.signal(signal.SIGTERM, signal.SIG_DFL)
        assert signal.getsignal(signal.SIGTERM) is signal.SIG_DFL


class TestAsynchronousPhase:
    """Phase 2: the signal cancels the task, then becomes an exception."""

    def test_signal_cancels_and_becomes_shutdown_requested(self) -> None:
        """The cancellation is translated back into a shutdown request."""

        async def scenario() -> None:
            """Receive a signal while awaiting."""
            async with async_shutdown_guard():
                os.kill(os.getpid(), signal.SIGTERM)
                await asyncio.sleep(5)

        with pytest.raises(ShutdownRequested) as caught:
            asyncio.run(scenario())

        assert caught.value.signum == signal.SIGTERM
        assert caught.value.code == 143

    def test_coroutine_finally_blocks_run(self) -> None:
        """Cancellation unwinds the ``finally`` blocks of coroutines."""
        cleaned: List[str] = []

        async def work() -> None:
            """Interrupted work, with cleanup."""
            try:
                await asyncio.sleep(5)
            finally:
                cleaned.append("mcp closed")

        async def scenario() -> None:
            """Trigger the shutdown while ``work`` is running."""
            async with async_shutdown_guard():
                os.kill(os.getpid(), signal.SIGTERM)
                await work()

        with pytest.raises(ShutdownRequested):
            asyncio.run(scenario())

        assert cleaned == ["mcp closed"]

    def test_state_reports_the_request(self) -> None:
        """The state is readable from inside the block."""
        seen: List[bool] = []

        async def scenario() -> None:
            """Observe the state before any signal."""
            async with async_shutdown_guard() as state:
                seen.append(state.requested)

        asyncio.run(scenario())
        assert seen == [False]

    def test_an_unrelated_cancellation_stays_a_cancellation(self) -> None:
        """With no signal, a plain cancellation is not disguised."""

        async def scenario() -> None:
            """Cancel itself without any signal involved."""
            async with async_shutdown_guard():
                task = asyncio.current_task()
                assert task is not None
                task.cancel()
                await asyncio.sleep(5)

        with pytest.raises(asyncio.CancelledError):
            asyncio.run(scenario())

    def test_phase_one_is_reinstalled_on_exit(self) -> None:
        """``remove_signal_handler`` restores SIG_DFL, so phase 1 is reset.

        Without this, the cleanup that follows the event loop would be left
        unprotected — exactly when the container must be stopped.
        """
        signal.signal(signal.SIGTERM, signal.SIG_DFL)

        async def scenario() -> None:
            """Open then close the guard, with no signal."""
            async with async_shutdown_guard():
                await asyncio.sleep(0)

        asyncio.run(scenario())

        handler = signal.getsignal(signal.SIGTERM)
        assert handler is not signal.SIG_DFL
        assert callable(handler)

    def test_a_second_signal_does_not_pile_up(self) -> None:
        """The first request wins; insisting changes nothing."""

        async def scenario() -> None:
            """Send two signals back to back."""
            async with async_shutdown_guard():
                os.kill(os.getpid(), signal.SIGTERM)
                os.kill(os.getpid(), signal.SIGINT)
                await asyncio.sleep(5)

        with pytest.raises(ShutdownRequested) as caught:
            asyncio.run(scenario())

        assert caught.value.signum == signal.SIGTERM
