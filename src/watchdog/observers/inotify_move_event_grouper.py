""":module: watchdog.observers.inotify_buffer
:synopsis: queue-like class for ``Inotify`` to group move events.
:author: thomas.amland@gmail.com (Thomas Amland)
:author: Mickaël Schoentgen <contact@tiger-222.fr>
:author: Joachim Coenen <joachimcoenen@icloud.com>
:author: Prateek Dagar <prateek-dagar>
:platforms: linux 2.6.13+
"""

from __future__ import annotations

import logging
import os
from typing import TYPE_CHECKING, NamedTuple, cast

from watchdog.utils.move_pairer import DEFAULT_MOVE_GRACE_PERIOD, MovePairer

if TYPE_CHECKING:
    import threading
    from typing import TypeAlias

    from watchdog.observers.inotify_c import InotifyEvent, WatchDescriptor
    from watchdog.utils import Seconds

logger = logging.getLogger(__name__)


class PathedInotifyEvent(NamedTuple):
    """An InotifyEvent and its full source path"""

    ev: InotifyEvent
    path: bytes


GroupedInotifyEvent: TypeAlias = PathedInotifyEvent | tuple[PathedInotifyEvent, PathedInotifyEvent]


class InotifyMoveEventGrouper:
    """A queue-like class for ``Inotify`` that holds ``IN_MOVED_FROM`` events for
    ``delay`` while pairing matching ``IN_MOVED_FROM`` and ``IN_MOVED_TO`` events
    in place via :class:`~watchdog.utils.move_pairer.MovePairer`.

    On heavily loaded hosts, preempted VMs, or slow/network/FUSE filesystems,
    increase ``InotifyMoveEventGrouper.delay`` (e.g. ``0.05``--``0.5``) before
    starting the observer (or pass ``grace_period=`` when instantiating
    ``InotifyMoveEventGrouper`` directly) if renames split into separate delete
    + create events. Because the queue is strictly FIFO, an unmatched
    ``IN_MOVED_FROM`` at the head delays subsequent queued events until it
    pairs or expires. Paired moves emit at the original ``IN_MOVED_FROM`` slot
    except for colliding directory replacements.
    """

    delay: Seconds = DEFAULT_MOVE_GRACE_PERIOD

    def __init__(self, *, grace_period: Seconds | None = None) -> None:
        effective_grace = self.delay if grace_period is None else grace_period
        self._pairer: MovePairer[int, PathedInotifyEvent] = MovePairer(grace_period=effective_grace)

    def read_event(self) -> GroupedInotifyEvent | threading.Event | None:
        """Returns a single event or a tuple of from/to events in case of a
        paired move event, or ``None`` if this grouper has been closed.
        """
        return cast("GroupedInotifyEvent | threading.Event | None", self._pairer.get())

    def put_flush_marker(self, done: threading.Event) -> bool:
        """Enqueue a FIFO flush marker after all currently queued events."""
        return self._pairer.put_flush_marker(done, expire_pending=False)

    def put_event(self, event: PathedInotifyEvent) -> None:
        """Add an event to the queue, pairing an ``IN_MOVED_TO`` event with a
        matching pending ``IN_MOVED_FROM`` event in place.
        """
        logger.debug("in-event %s", event)
        if event.ev.is_moved_from:
            self._pairer.put_move_from(event.ev.cookie, event)
        elif event.ev.is_moved_to:
            # When a directory is moved over another directory whose IN_MOVED_FROM
            # is still pending, keep the pair at the IN_MOVED_TO position so the
            # expiring source event sees the incoming replacement and does not
            # tear down the relocated watch.
            in_place = not (event.ev.is_directory and self.has_pending_moved_from(event.path))
            self._pairer.put_move_to(event.ev.cookie, event, in_place=in_place)
        else:
            self._pairer.put_event(event)

    def get_queued_moved_from_event(self, cookie: int) -> PathedInotifyEvent | None:
        """Finds a queued ``IN_MOVED_FROM`` event with the given cookie in O(1),
        without removing it.
        """
        return self._pairer.get_pending(cookie)

    def has_pending_moved_from(self, path: bytes) -> bool:
        """Check if an IN_MOVED_FROM event for the given directory path is pending."""
        norm_path = os.path.normpath(path)

        def _is_matching_moved_from(item: PathedInotifyEvent) -> bool:
            return item.ev.is_directory and os.path.normpath(item.path) == norm_path

        return self._pairer.find_pending(_is_matching_moved_from) is not None

    def has_pending_move_to_or_create(self, path: bytes) -> bool:
        """Check if an IN_MOVED_TO or IN_CREATE directory event for the given path is pending."""
        norm_path = os.path.normpath(path)

        def _is_matching(item: object) -> bool:
            if isinstance(item, PathedInotifyEvent):
                return (
                    item.ev.is_directory
                    and (item.ev.is_moved_to or item.ev.is_create)
                    and os.path.normpath(item.path) == norm_path
                )
            paired = cast("tuple[PathedInotifyEvent, PathedInotifyEvent]", item)
            return paired[1].ev.is_directory and os.path.normpath(paired[1].path) == norm_path

        return self._pairer.find(_is_matching) is not None

    def purge_events_for_wds(self, wds: set[WatchDescriptor]) -> None:
        """Purge all queued events associated with any of the given watch descriptors."""
        if not wds:
            return

        def _is_matching(item: object) -> bool:
            if isinstance(item, PathedInotifyEvent):
                return item.ev.wd in wds
            # For paired move events (item[0] is from_event, item[1] is to_event),
            # only purge if the destination WD belongs to the removed subtree.
            # If the destination remains watched, the move into the surviving tree
            # is a valid event that must be preserved.
            paired = cast("tuple[PathedInotifyEvent, PathedInotifyEvent]", item)
            return paired[1].ev.wd in wds

        self._pairer.purge(_is_matching)

    def close(self) -> None:
        """Close the grouper and release any blocked flush markers."""
        self._pairer.close()
