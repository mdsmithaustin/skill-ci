from __future__ import annotations

import contextlib
import os
import signal
import subprocess
import sys
import time
from collections.abc import Iterator, Mapping, Sequence
from pathlib import Path
from types import FrameType

STOPPING = frozenset(
    getattr(signal, name)
    for name in (
        "SIGINT", "SIGTERM", "SIGHUP", "SIGQUIT", "SIGUSR1", "SIGUSR2", "SIGALRM", "SIGPIPE",
        "SIGABRT", "SIGVTALRM", "SIGPROF", "SIGXCPU", "SIGPOLL", "SIGPWR",
    )
    if hasattr(signal, name)
)
GRACE = 3.0
HAND_OFF_GRACE = GRACE + 2.0
TICK = 0.05
open_window: list[int] | None = None


class Stopped(BaseException):
    def __init__(self, number: int) -> None:
        super().__init__(signal.Signals(number).name)
        self.status = 128 + number


def run(
    argv: Sequence[str],
    *,
    capture: bool = False,
    stdin: int | None = None,
    env: Mapping[str, str] | None = None,
    cwd: Path | None = None,
    timeout: float | None = None,
    grace: float = GRACE,
) -> subprocess.CompletedProcess[bytes]:
    if not capture:
        sys.stdout.flush()
        sys.stderr.flush()
    piped = subprocess.PIPE if capture else None
    with stopping_signals() as received:
        child = subprocess.Popen(
            argv,
            env=env,
            cwd=cwd,
            stdin=stdin if stdin is not None else (subprocess.DEVNULL if capture else None),
            stdout=piped,
            stderr=piped,
            start_new_session=True,
        )
        try:
            output = wait(child, received, timeout=timeout, grace=grace)
        finally:
            for pipe in (child.stdout, child.stderr):
                if pipe is not None:
                    pipe.close()
        if output is None:
            raise subprocess.TimeoutExpired(argv, timeout)
    return subprocess.CompletedProcess(argv, child.returncode, *output)


@contextlib.contextmanager
def stopping_signals() -> Iterator[list[int]]:
    global open_window
    if open_window is not None:
        # A window inside another shares its handlers and its signals. A stop that came first ends it before it starts.
        received = open_window
        if received:
            raise Stopped(received[0])
        try:
            yield received
        finally:
            if received:
                raise Stopped(received[0])
        return
    received: list[int] = []

    def record(number: int, frame: FrameType | None) -> None:
        # CPython can run a handler at the start of the handler it is already running, before that one records its
        # signal. The interrupted handler holds the first signal.
        if not received and (frame is None or frame.f_code is not record.__code__):
            received.append(number)

    def ignore(number: int, frame: FrameType | None) -> None:
        pass

    # A signal ignored at startup, as under nohup or in a background job, stays ignored here and in the child, except
    # SIGINT, the stop this runner sends. A signal caught here starts at its default action in the child, and the
    # child's own group keeps a terminal's interrupt away from it. Python ignores SIGPIPE itself at startup, so its
    # SIG_IGN says nothing about how skill-ci was started.
    ignored = {number for number in STOPPING - {signal.SIGPIPE} if signal.getsignal(number) == signal.SIG_IGN}
    previous = {
        number: signal.signal(number, ignore if number in ignored else record)
        for number in STOPPING - ignored | {signal.SIGINT}
    }
    open_window = received
    try:
        yield received
    finally:
        open_window = None
        # Blocking runs every handler that has already fired.
        mask = signal.pthread_sigmask(signal.SIG_BLOCK, STOPPING)
        for number, handler in previous.items():
            # Python resets its own handlers while it shuts down, but not SIG_IGN. signal.signal reports a handler
            # installed outside Python, such as faulthandler's, as None.
            signal.signal(number, signal.SIG_IGN if received else signal.SIG_DFL if handler is None else handler)
        signal.pthread_sigmask(signal.SIG_SETMASK, mask)
        if received:
            raise Stopped(received[0])


def wait(
    child: subprocess.Popen[bytes], received: list[int], *, timeout: float | None, grace: float
) -> tuple[bytes | None, bytes | None] | None:
    started = time.monotonic()
    interrupted = None
    while True:
        now = time.monotonic()
        if interrupted is None and (received or (timeout is not None and now - started >= timeout)):
            # A stop ends the child and its process group, and nothing else. SIGINT reaches a Python child as
            # KeyboardInterrupt, its chance to clean up. The pinned harness starts each agent in a session of its own,
            # outside this group, and stops those sessions itself on SIGINT. uv 0.12.7 passes a SIGINT sent to its pid on to the
            # pinned skill-ci and waits for it, and several STOPPING signals make uv exit at once when they reach its
            # whole group. Python ignores SIGPIPE, so a SIGPIPE that uv passes on ends nothing.
            child.send_signal(signal.SIGINT)
            interrupted = now
        if interrupted is not None and now - interrupted >= grace:
            kill_group(child)
        try:
            if interrupted is None:
                return child.communicate(timeout=TICK)
            child.wait(timeout=TICK)
        except subprocess.TimeoutExpired:
            continue
        # git dies of a signal at once and leaves its ssh transport running.
        kill_group(child)
        return None


def kill_group(child: subprocess.Popen[bytes]) -> None:
    # On macOS, killpg raises PermissionError on a group that holds only an unreaped zombie.
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(child.pid, signal.SIGKILL)
