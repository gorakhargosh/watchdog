""":module: watchdog.utils.delayed_queue
:author: thomas.amland@gmail.com (Thomas Amland)
:author: Mickaël Schoentgen <contact@tiger-222.fr>

.. deprecated:: 7.2.0
    ``DelayedQueue`` is deprecated and will be removed in ``9.0.0``.
    Use :class:`watchdog.utils.move_pairer.MovePairer` for move-event pairing,
    or open an issue if you rely on a missing feature.
"""

from __future__ import annotations

import threading
import time
import warnings
from collections import deque
from typing import TYPE_CHECKING, Generic, TypeVar

from watchdog.utils import renamed_attribute

if TYPE_CHECKING:
    from collections.abc import Callable

    from watchdog.utils import Seconds

T = TypeVar("T")


class DelayedQueue(Generic[T]):
    """Thread-safe FIFO queue with optional per-item delivery delay.

    .. deprecated:: 7.2.0
        Deprecated and scheduled for removal in ``9.0.0``. Use
        :class:`~watchdog.utils.move_pairer.MovePairer` for move-event pairing,
        or open an issue if you rely on a missing feature.
    """

    def __init__(self, delay: Seconds) -> None:
        warnings.warn(
            "'DelayedQueue' is deprecated and will be removed in 9.0.0. "
            "Use 'watchdog.utils.move_pairer.MovePairer' for move-event pairing, "
            "or open an issue at https://github.com/gorakhargosh/watchdog/issues "
            "if you need a missing feature.",
            DeprecationWarning,
            stacklevel=2,
        )
        self.delay = delay
        self._lock = threading.Lock()
        self._not_empty = threading.Condition(self._lock)
        self._queue: deque[tuple[T, float, bool]] = deque()
        self._closed = False

    delay_sec = renamed_attribute("delay_sec", "delay", removed_in="9.0.0")

    def put(self, element: T, *, delay: bool = False) -> None:
        """Add element to queue."""
        self._lock.acquire()
        self._queue.append((element, time.monotonic() if delay else 0.0, delay))
        self._not_empty.notify()
        self._lock.release()

    def close(self) -> None:
        """Close queue, indicating no more items will be added."""
        with self._not_empty:
            self._closed = True
            # Interrupt any blocking _not_empty.wait() call in get()
            self._not_empty.notify_all()

    def clear(self) -> None:
        """Discard all queued elements."""
        with self._not_empty:
            self._queue.clear()
            self._not_empty.notify_all()

    def get(self) -> T | None:
        """Remove and return an element from the queue, or this queue has been
        closed raise the Closed exception.
        """
        with self._not_empty:
            while True:
                # wait for element to be added to queue
                while len(self._queue) == 0 and not self._closed:
                    self._not_empty.wait()

                if self._closed:
                    return None
                head, insert_time, delay = self._queue[0]
                if not delay:
                    self._queue.popleft()
                    return head

                # wait for delay if required, waking early on remove/clear/close
                time_left = insert_time + self.delay - time.monotonic()
                if time_left <= 0:
                    self._queue.popleft()
                    return head
                self._not_empty.wait(timeout=time_left)

    def find(self, predicate: Callable[[T], bool]) -> T | None:
        """return the first item for which predicate is True,
        ignoring delay.
        """
        with self._lock:
            i_item = self._index_and_item(predicate)
            return i_item[1] if i_item is not None else None

    def remove(self, predicate: Callable[[T], bool]) -> T | None:
        """Remove and return the first item for which predicate is True,
        ignoring delay.
        """
        with self._not_empty:
            i_item = self._index_and_item(predicate)
            if i_item is not None:
                del self._queue[i_item[0]]
                if i_item[0] == 0:
                    self._not_empty.notify_all()
                return i_item[1]
        return None

    def _index_and_item(self, predicate: Callable[[T], bool]) -> tuple[int, T] | None:
        """Return the index and value of the first item for which predicate is
        True, ignoring delay. Returns -1 if nothing is found. Requires a lock.
        """
        for i, (elem, *_) in enumerate(self._queue):
            if predicate(elem):
                return i, elem
        return None
