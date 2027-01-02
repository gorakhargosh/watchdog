""":module: watchdog.utils.move_pairer
:synopsis: Slot-indexed O(1) move-event correlator preserving arrival order.
:author: Prateek Dagar <prateek-dagar>

Cross-backend roadmap:
- Linux ``inotify``: ``KeyT = int`` (``event.cookie``) with a short cross-batch
  ``grace_period`` (default ``0.02s``, down from ``DelayedQueue(0.5)``).
- TODO(fanotify): ``FAN_RENAME`` (Linux 5.17+) carries both old and new paths
  in one event and can route through ``put_event()`` directly;
  ``FAN_MOVED_FROM`` / ``FAN_MOVED_TO`` can reuse ``MovePairer[int, EventT]``.
- TODO(windows): ``WindowsApiEmitter`` currently holds a single
  ``_last_renamed_src_path`` string; resetting it on ``FILE_ACTION_OVERFLOW``
  avoids stale rename sources. Use ``MovePairer[None, ...]`` only if Windows
  later adopts cross-batch pairing or a grace window.
- TODO(macos): ``FSEventsEmitter`` already pairs renames by inode/history flag,
  so it does not use ``MovePairer`` directly; out-of-order create/delete bursts
  would need a separate normalizer.
- TODO(bsd): ``KqueueEmitter`` diffs ``DirectorySnapshot`` by inode and does
  not need ``MovePairer``.
- TODO(ordering): Evaluate cross-platform move/sub-event ordering once Linux
  benchmarks validate ``grace_period``.
"""

from __future__ import annotations

import threading
import time
from collections import deque
from typing import TYPE_CHECKING, Generic, TypeVar, cast

if TYPE_CHECKING:
    from collections.abc import Callable

    from watchdog.utils import Seconds

# KeyT: correlation key matching move_from to move_to (e.g. int cookie on Linux, None for FIFO on Windows).
KeyT = TypeVar("KeyT")
# EventT: event payload stored in the queue (e.g. PathedInotifyEvent on Linux, path str on Windows).
EventT = TypeVar("EventT")

#: Default seconds to wait for a matching ``move_to`` before emitting an
#: unpaired ``move_from``. Far lower than the legacy ``0.5s`` ``DelayedQueue``
#: stall while still covering rare moves split across two ``os.read()`` chunks.
#: On heavily loaded hosts, slow/network/FUSE filesystems, or preempted VMs,
#: raise ``grace_period`` (e.g. ``0.05``--``0.5``) if moves split into
#: separate delete + create events.
DEFAULT_MOVE_GRACE_PERIOD: Seconds = 0.02


class _PendingSlot(Generic[KeyT]):
    """In-place placeholder stored only for unresolved ``move_from`` entries.

    Non-move events and unmatched ``move_to`` events are appended directly to
    ``_slots`` with zero wrapper allocation.
    """

    __slots__ = ("dropped", "insert_time", "item", "key", "resolved")

    def __init__(self, key: KeyT, item: object, insert_time: float) -> None:
        self.key: KeyT = key
        self.item: object = item
        self.insert_time = insert_time
        self.resolved = False
        self.dropped = False


class _FlushMarker:
    """Private wrapper around a FIFO flush ``threading.Event``.

    Kept separate from ordinary events so caller predicates passed to
    :meth:`MovePairer.find` and :meth:`MovePairer.purge` never see flush fences,
    and :meth:`MovePairer.close` always signals every queued marker.
    """

    __slots__ = ("event",)

    def __init__(self, event: threading.Event) -> None:
        self.event = event


def _is_dropped(entry: object) -> bool:
    return type(entry) is _PendingSlot and entry.dropped


def _unwrap(entry: object) -> object:
    if type(entry) is _PendingSlot:
        return entry.item
    if type(entry) is _FlushMarker:
        return entry.event
    return entry


class MovePairer(Generic[KeyT, EventT]):
    """Thread-safe, slot-indexed move-event correlator.

    Every incoming event reserves a FIFO position in arrival order. Only
    unresolved ``move_from`` entries allocate a :class:`_PendingSlot` wrapper
    indexed by ``key`` so a matching ``move_to`` pairs **in place** in O(1)
    time without reordering behind intervening events.

    Predicates passed to :meth:`find` and :meth:`purge` run while holding the
    internal lock and must not re-enter the pairer.

    :param grace_period:
        Maximum seconds to wait for a matching ``move_to`` after a ``move_from``
        is queued before releasing the unpaired ``move_from``. Pass ``0.0`` to
        release immediately on :meth:`on_batch_end` or
        :meth:`put_flush_marker` with ``expire_pending=True`` (not recommended
        on live ``inotify`` without a batch-end hook, as high load can split
        moves). On heavily loaded machines, VMs, or slow/FUSE filesystems,
        increase this (e.g. ``0.05``--``0.5``) to avoid split delete + create
        events; because the queue is strictly FIFO, an unmatched ``move_from``
        at the head delays subsequent queued events until it pairs or expires.
    """

    def __init__(self, *, grace_period: Seconds = DEFAULT_MOVE_GRACE_PERIOD) -> None:
        self._grace_period: Seconds = grace_period
        self._lock = threading.Lock()
        self._not_empty = threading.Condition(self._lock)
        self._slots: deque[object] = deque()
        self._pending: dict[KeyT, _PendingSlot[KeyT]] = {}
        self._closed = False

    @property
    def grace_period(self) -> Seconds:
        """Seconds to wait for a matching ``move_to`` before releasing ``move_from``."""
        with self._lock:
            return self._grace_period

    @grace_period.setter
    def grace_period(self, value: Seconds) -> None:
        with self._not_empty:
            previous = self._grace_period
            self._grace_period = value
            if value < previous:
                self._not_empty.notify_all()

    def __bool__(self) -> bool:
        """Return ``True`` while at least one non-dropped entry remains queued."""
        with self._lock:
            return any(not _is_dropped(entry) for entry in self._slots)

    def _finish_slot_locked(self, slot: _PendingSlot[KeyT], *, drop: bool = False) -> None:
        if not slot.resolved:
            if self._pending.get(slot.key) is slot:
                del self._pending[slot.key]
            slot.resolved = True
        if drop:
            slot.dropped = True
            slot.item = None

    def _expire_all_pending_locked(self) -> None:
        for slot in self._pending.values():
            slot.resolved = True
        self._pending.clear()

    def _trim_edges_locked(self) -> None:
        while self._slots and _is_dropped(self._slots[0]):
            self._slots.popleft()
        while self._slots and _is_dropped(self._slots[-1]):
            self._slots.pop()

    def _notify_for_append_locked(self, *, was_empty: bool) -> None:
        if was_empty:
            self._not_empty.notify()

    def put_move_from(self, key: KeyT, event: EventT) -> None:
        """Queue an unresolved ``move_from`` event indexed by ``key``."""
        with self._not_empty:
            if self._closed:
                return
            was_empty = not self._slots
            # If the same key is reused (e.g. KeyT=None), release the previous
            # move_from immediately in FIFO order instead of dropping it.
            prev = self._pending.get(key)
            if prev is not None:
                self._finish_slot_locked(prev)
            slot = _PendingSlot(key, event, time.monotonic())
            self._slots.append(slot)
            self._pending[key] = slot
            if prev is not None:
                self._not_empty.notify_all()
            else:
                self._notify_for_append_locked(was_empty=was_empty)

    def put_move_to(self, key: KeyT, to_event: EventT, *, in_place: bool = True) -> tuple[EventT, EventT] | EventT:
        """Pair ``to_event`` with its pending ``move_from``, or append it.

        When ``in_place`` is ``True`` (default), pairing resolves the earlier
        ``move_from`` slot in place so intervening non-move events stay behind
        the move. Pass ``in_place=False`` when an intervening ``move_from``
        targets the same destination so the pair is emitted at arrival position.
        """
        with self._not_empty:
            if self._closed:
                return to_event
            was_empty = not self._slots
            prev = self._pending.get(key)
            if prev is not None and not prev.dropped and not prev.resolved:
                paired = cast("tuple[EventT, EventT]", (prev.item, to_event))
                if in_place:
                    prev.item = paired
                    self._finish_slot_locked(prev)
                    self._not_empty.notify_all()
                else:
                    self._finish_slot_locked(prev, drop=True)
                    self._slots.append(paired)
                    self._trim_edges_locked()
                    self._not_empty.notify_all()
                return paired
            self._slots.append(to_event)
            self._notify_for_append_locked(was_empty=was_empty)
            return to_event

    def put_event(self, event: object) -> None:
        """Queue a non-move event in strict arrival order."""
        with self._not_empty:
            if self._closed:
                return
            was_empty = not self._slots
            self._slots.append(event)
            self._notify_for_append_locked(was_empty=was_empty)

    def put_flush_marker(self, done: threading.Event, *, expire_pending: bool = False) -> bool:
        """Enqueue a FIFO flush marker behind all currently queued items.

        When ``expire_pending`` is ``True``, any unresolved ``move_from`` entries
        are resolved immediately in FIFO order. Returns ``False`` (and sets
        ``done``) if already closed.
        """
        with self._not_empty:
            if self._closed:
                done.set()
                return False
            was_empty = not self._slots
            if expire_pending and self._pending:
                self._expire_all_pending_locked()
                self._slots.append(_FlushMarker(done))
                self._not_empty.notify_all()
            else:
                self._slots.append(_FlushMarker(done))
                self._notify_for_append_locked(was_empty=was_empty)
            return True

    def on_batch_end(self) -> None:
        """Release pending ``move_from`` entries immediately when ``grace_period <= 0``."""
        with self._not_empty:
            if self._grace_period <= 0 and self._pending:
                self._expire_all_pending_locked()
                self._not_empty.notify_all()

    def expire_pending(self) -> None:
        """Immediately release all currently pending ``move_from`` entries in FIFO order."""
        with self._not_empty:
            if self._pending:
                self._expire_all_pending_locked()
                self._not_empty.notify_all()

    def clear_pending(self) -> list[EventT]:
        """Drop all unresolved ``move_from`` entries (e.g. after a kernel overflow)."""
        with self._not_empty:
            dropped: list[EventT] = []
            for slot in list(self._pending.values()):
                if not slot.dropped and not slot.resolved:
                    dropped.append(cast("EventT", slot.item))
                self._finish_slot_locked(slot, drop=True)
            self._trim_edges_locked()
            self._not_empty.notify_all()
            return dropped

    def get_pending(self, key: KeyT) -> EventT | None:
        """Return the pending ``move_from`` event for ``key`` in O(1), if any."""
        with self._lock:
            slot = self._pending.get(key)
            if slot is None or slot.dropped or slot.resolved:
                return None
            return cast("EventT", slot.item)

    def find_pending(self, predicate: Callable[[EventT], bool]) -> EventT | None:
        """Return the first unresolved ``move_from`` event matching ``predicate``."""
        with self._lock:
            if not self._pending:
                return None
            for slot in self._pending.values():
                if not slot.dropped and not slot.resolved:
                    item = cast("EventT", slot.item)
                    if predicate(item):
                        return item
            return None

    def find(self, predicate: Callable[[object], bool]) -> object | None:
        """Return the first non-dropped non-marker queued item matching ``predicate``."""
        with self._lock:
            for entry in self._slots:
                if _is_dropped(entry) or type(entry) is _FlushMarker:
                    continue
                item = entry.item if type(entry) is _PendingSlot else entry
                if predicate(item):
                    return item
            return None

    def purge(self, predicate: Callable[[object], bool]) -> int:
        """Drop all queued non-marker items matching ``predicate`` in a single O(N) pass."""
        with self._not_empty:
            removed = 0
            dropped_slots: list[_PendingSlot[KeyT]] = []
            kept: list[object] = []
            # Collect matches before mutating _pending/_slots so a raising
            # predicate leaves the queue completely unchanged.
            for entry in self._slots:
                if _is_dropped(entry):
                    continue
                if type(entry) is _FlushMarker:
                    kept.append(entry)
                    continue
                item = entry.item if type(entry) is _PendingSlot else entry
                if predicate(item):
                    if type(entry) is _PendingSlot:
                        dropped_slots.append(entry)
                    removed += 1
                else:
                    kept.append(entry)
            if removed:
                for slot in dropped_slots:
                    self._finish_slot_locked(slot, drop=True)
                self._slots = deque(kept)
                self._not_empty.notify_all()
            return removed

    def get(self) -> object | None:
        """Pop and return the next ready item in arrival order, or ``None`` if closed.

        Optimized for a single consumer thread (appending to a non-empty queue
        does not wake additional waiting readers).
        """
        with self._not_empty:
            while True:
                while self._slots and _is_dropped(self._slots[0]):
                    self._slots.popleft()

                if self._closed:
                    return None
                if not self._slots:
                    self._not_empty.wait()
                    continue

                head = self._slots[0]
                if type(head) is not _PendingSlot:
                    self._slots.popleft()
                    return _unwrap(head)
                if head.resolved:
                    self._slots.popleft()
                    return head.item

                time_left = head.insert_time + self._grace_period - time.monotonic()
                if time_left <= 0:
                    self._slots.popleft()
                    self._finish_slot_locked(head)
                    return head.item
                self._not_empty.wait(timeout=time_left)

    def close(self) -> list[object]:
        """Close the pairer, wake all readers, signal queued flush markers, and return remaining events."""
        with self._not_empty:
            self._closed = True
            self._pending.clear()
            remaining: list[object] = []
            for entry in self._slots:
                if _is_dropped(entry):
                    continue
                if type(entry) is _FlushMarker:
                    entry.event.set()
                else:
                    remaining.append(_unwrap(entry))
            self._slots.clear()
            self._not_empty.notify_all()
            return remaining
