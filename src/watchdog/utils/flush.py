""":module: watchdog.utils.flush
:synopsis: Synchronization helpers for backend emitter flush() implementations.
:author: Prateek Dagar (@prateek-dagar)

Kept as a standalone utility module (separate from ``inotify_c``) so POSIX
descriptor-based backends—such as ``inotify`` today and a future ``fanotify``
backend—can reuse the same wake-pipe and queued-marker primitives without
duplicating pipe lifecycle and shutdown synchronization.
"""

from __future__ import annotations

import os
import threading
from queue import Empty
from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    from collections.abc import Callable


class _NoWaitQueue(Protocol):
    def get_nowait(self) -> Any: ...


class FlushWakePipe:
    """Non-blocking POSIX wake pipe coordinating flush requests for descriptor-based readers.

    Shared by descriptor-polling observer backends (such as ``inotify`` and future
    ``fanotify`` readers) so ``flush()`` can wake a blocking ``poll()``/``select()``
    call without closing the descriptor and without racing with shutdown.
    """

    def __init__(self) -> None:
        self._r_fd, self._w_fd = os.pipe()
        try:
            if hasattr(os, "set_blocking"):
                os.set_blocking(self._r_fd, False)
                os.set_blocking(self._w_fd, False)
        except Exception:
            os.close(self._r_fd)
            os.close(self._w_fd)
            raise
        self._lock = threading.Lock()
        self._pending: list[threading.Event] = []
        self._disabled = False
        self._closed = False

    def fileno(self) -> int:
        """Return the read-end file descriptor for ``poll()``/``select()``."""
        return self._r_fd

    def request(self) -> threading.Event | None:
        """Register a flush request and wake the reader thread.

        Returns a ``threading.Event`` to wait on, or ``None`` if the pipe has
        already been disabled or closed.
        """
        with self._lock:
            if self._disabled or self._closed:
                return None
            done = threading.Event()
            self._pending.append(done)
            try:
                os.write(self._w_fd, b"\x01")
            except BlockingIOError:
                # Pipe buffer already contains unread wake bytes.
                pass
            except OSError:
                self._pending.pop()
                done.set()
                return None
            return done

    def drain(self) -> list[threading.Event]:
        """Drain unread wake bytes and return all pending flush events in FIFO order."""
        with self._lock:
            if self._closed:
                return []
            try:
                while os.read(self._r_fd, 64):
                    pass
            except BlockingIOError:
                # Expected when the non-blocking pipe has no more wake bytes.
                pass
            if not self._pending:
                return []
            requests = self._pending
            self._pending = []
            return requests

    def disable(self) -> None:
        """Reject new flush requests and wake all pending waiters without closing FDs.

        Safe to call while the reader thread is still blocked in ``poll()``/``select()``.
        """
        with self._lock:
            self._disabled = True
            pending = self._pending
            self._pending = []
        for done in pending:
            done.set()

    def close(self) -> None:
        """Disable the pipe, close both file descriptors, and wake any pending waiters.

        Must only be called once the reader thread is no longer polling ``fileno()``.
        """
        with self._lock:
            self._disabled = True
            pending = self._pending
            self._pending = []
            if not self._closed:
                self._closed = True
                r_fd, w_fd = self._r_fd, self._w_fd
                self._r_fd = -1
                self._w_fd = -1
                try:
                    os.close(r_fd)
                finally:
                    os.close(w_fd)
        for done in pending:
            done.set()


def wake_queued_flushes(queue: _NoWaitQueue) -> None:
    """Drain a queue and signal any ``threading.Event`` flush markers still inside it."""
    while True:
        try:
            item = queue.get_nowait()
        except Empty:
            break
        if isinstance(item, threading.Event):
            item.set()


def wait_for_flush(
    done: threading.Event,
    is_active: Callable[[], bool],
    *,
    poll_interval: float = 0.05,
) -> bool:
    """Wait for a flush marker ``done`` while ``is_active()`` stays ``True``.

    Shared by emitter ``flush()`` implementations (``inotify``, ``winapi``, and
    future ``fanotify`` backends) so callers never hang if the emitter thread
    exits abnormally before reaching the flush barrier.

    Returns ``True`` if ``done`` was signalled, or ``False`` if ``is_active()``
    became ``False`` first.
    """
    while not done.wait(timeout=poll_interval):
        if not is_active():
            return False
    return True
