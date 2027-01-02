""":module: watchdog.observers.fsevents
:synopsis: FSEvents based emitter implementation.
:author: yesudeep@google.com (Yesudeep Mangalapilly)
:author: Mickaël Schoentgen <contact@tiger-222.fr>
:platforms: macOS
"""

from __future__ import annotations

import logging
import os
import threading
import time
import unicodedata
from typing import TYPE_CHECKING

import _watchdog_fsevents as _fsevents

from watchdog.events import (
    DirAttribEvent,
    DirCreatedEvent,
    DirDeletedEvent,
    DirModifiedEvent,
    DirMovedEvent,
    EventsLostEvent,
    FileAttribEvent,
    FileCreatedEvent,
    FileDeletedEvent,
    FileModifiedEvent,
    FileMovedEvent,
    generate_sub_created_events,
    generate_sub_moved_events,
)
from watchdog.observers.api import DEFAULT_EMITTER_TIMEOUT, DEFAULT_OBSERVER_TIMEOUT, BaseObserver, EventEmitter
from watchdog.utils.dirsnapshot import DirectorySnapshot

if TYPE_CHECKING:
    from collections.abc import Iterable
    from pathlib import Path

    import watchdog.utils.supervisor
    from watchdog.events import FileSystemEvent, FileSystemEventHandler
    from watchdog.observers.api import EventQueue, ObservedWatch
    from watchdog.utils import Seconds


logger = logging.getLogger("fsevents")

#: Default seconds the FSEvents API waits after an event before delivering it,
#: coalescing any further events in that window into the same batch. This has
#: been the value baked into the stream since it was first created.
DEFAULT_FSEVENTS_LATENCY: Seconds = 0.01

# TODO: FSEvents pairs renames by inode/history flag so it does not use
# MovePairer directly; out-of-order create/delete bursts need a normalizer.

_EVENTS_LOST_FLAGS: tuple[tuple[str, str], ...] = (
    ("must_scan_subdirs", "must_scan_subdirs"),
    ("is_user_dropped", "user_dropped"),
    ("is_kernel_dropped", "kernel_dropped"),
    ("is_event_ids_wrapped", "event_ids_wrapped"),
)


class FSEventsEmitter(EventEmitter):
    """macOS FSEvents Emitter class.

    :param event_queue:
        The event queue to fill with events.
    :param watch:
        A watch object representing the directory to monitor.
    :type watch:
        :class:`watchdog.observers.api.ObservedWatch`
    :param timeout:
        Read events blocking timeout.
    :param event_filter:
        Collection of event types to emit, or None for no filtering (default).
    :param suppress_history:
        The FSEvents API may emit historic events up to 30 sec before the watch was
        started. When ``suppress_history`` is ``True``, those events will be suppressed
        by creating a directory snapshot of the watched path before starting the stream
        as a reference to suppress old events. Warning: This may result in significant
        memory usage in case of a large number of items in the watched path.
    :param latency:
        Seconds the FSEvents API waits after an event before delivering it,
        coalescing any further events in that window into the same batch.
        Defaults to :data:`DEFAULT_FSEVENTS_LATENCY`. Raising it trades
        notification delay for fewer duplicate events: a single logical write
        that arrives as several ``modified`` events at the default latency (an
        editor saving a file, for instance) is more likely to coalesce into
        one. Must not be negative.
    :type timeout:
        ``Seconds``
    """

    def __init__(
        self,
        event_queue: EventQueue,
        watch: ObservedWatch,
        *,
        timeout: Seconds = DEFAULT_EMITTER_TIMEOUT,
        event_filter: list[type[FileSystemEvent]] | None = None,
        suppress_history: bool = False,
        latency: Seconds = DEFAULT_FSEVENTS_LATENCY,
    ) -> None:
        super().__init__(event_queue, watch, timeout=timeout, event_filter=event_filter)
        if latency < 0:
            msg = "Latency must be a non-negative number."
            raise ValueError(msg)
        self._fs_view: set[int] = set()
        self.suppress_history = suppress_history
        self.latency = latency
        self._start_time = 0.0
        self._starting_state: DirectorySnapshot | None = None
        self._lock = threading.Lock()
        self._stream = _fsevents.Stream([self.watch.path], latency=latency)
        # Thread._started is set before run(), so native readiness needs its own event.
        self._stream_started = threading.Event()
        self._startup_error: BaseException | None = None
        self._absolute_watch_path = os.path.realpath(os.path.abspath(os.path.expanduser(self.watch.path)))

    def on_thread_stop(self) -> None:
        self._stream.stop()

    def queue_event(self, event: FileSystemEvent) -> None:
        # fsevents defaults to be recursive, so if the watch was meant to be non-recursive then we need to drop
        # all the events here which do not have a src_path / dest_path that matches the watched path.
        # EventsLostEvent is a watch-level signal and must bypass recursion filtering.
        if isinstance(event, EventsLostEvent) or self._watch.is_recursive or not self._is_recursive_event(event):
            logger.debug("queue_event %s", event)
            EventEmitter.queue_event(self, event)
        else:
            logger.debug("drop event %s", event)

    def _is_recursive_event(self, event: FileSystemEvent) -> bool:
        src_path = event.src_path if event.is_directory else os.path.dirname(event.src_path)
        if src_path == self._absolute_watch_path:
            return False

        # Entry creation, deletion and moves affect the parent directory.
        # Directory modifications instead describe the contents of that directory.
        if (
            isinstance(event, DirCreatedEvent | DirDeletedEvent | DirMovedEvent)
            and os.path.dirname(event.src_path) == self._absolute_watch_path
        ):
            return False

        if isinstance(event, FileMovedEvent | DirMovedEvent):
            # when moving something into the watch path we must always take the dirname,
            # otherwise we miss out on `DirMovedEvent`s
            dest_path = os.path.dirname(event.dest_path)
            if dest_path == self._absolute_watch_path:
                return False

        return True

    def _queue_created_event(self, event: FileSystemEvent, src_path: bytes | str, dirname: bytes | str) -> None:
        cls = DirCreatedEvent if event.is_directory else FileCreatedEvent
        self.queue_event(cls(src_path))
        self.queue_event(DirModifiedEvent(dirname))

    def _queue_deleted_event(self, event: FileSystemEvent, src_path: bytes | str, dirname: bytes | str) -> None:
        cls = DirDeletedEvent if event.is_directory else FileDeletedEvent
        self.queue_event(cls(src_path))
        self.queue_event(DirModifiedEvent(dirname))

    def _queue_modified_event(self, event: FileSystemEvent, src_path: bytes | str, dirname: bytes | str) -> None:
        cls = DirModifiedEvent if event.is_directory else FileModifiedEvent
        self.queue_event(cls(src_path))

    def _queue_attrib_event(self, event: FileSystemEvent, src_path: bytes | str, dirname: bytes | str) -> None:
        cls = DirAttribEvent if event.is_directory else FileAttribEvent
        self.queue_event(cls(src_path))

    def _queue_renamed_event(
        self,
        src_event: FileSystemEvent,
        src_path: bytes | str,
        dst_path: bytes | str,
        src_dirname: bytes | str,
        dst_dirname: bytes | str,
    ) -> None:
        cls = DirMovedEvent if src_event.is_directory else FileMovedEvent
        dst_path = self._encode_path(dst_path)
        self.queue_event(cls(src_path, dst_path))
        self.queue_event(DirModifiedEvent(src_dirname))
        self.queue_event(DirModifiedEvent(dst_dirname))

    def _is_historic_created_event(self, event: _fsevents.NativeEvent) -> bool:
        # We only queue a created event if the item was created after we
        # started the FSEventsStream.

        in_history = event.inode in self._fs_view

        if self._starting_state:
            try:
                old_inode = self._starting_state.inode(event.path)[0]
                before_start = old_inode == event.inode
            except KeyError:
                before_start = False
        else:
            before_start = False

        return in_history or before_start

    @staticmethod
    def _is_meta_mod(event: _fsevents.NativeEvent) -> bool:
        """Returns True if the event indicates a change in metadata."""
        return event.is_inode_meta_mod or event.is_xattr_mod or event.is_owner_change

    @staticmethod
    def _events_lost_flags(event: _fsevents.NativeEvent) -> tuple[str, ...]:
        """Return diagnostic flag names when FSEvents signals dropped events or a required rescan."""
        if not (
            event.must_scan_subdirs or event.is_user_dropped or event.is_kernel_dropped or event.is_event_ids_wrapped
        ):
            return ()
        return tuple(label for attr, label in _EVENTS_LOST_FLAGS if getattr(event, attr))

    def queue_events(self, timeout: Seconds, events: list[_fsevents.NativeEvent]) -> None:  # type: ignore[override]
        if logger.getEffectiveLevel() <= logging.DEBUG:
            for event in events:
                flags = ", ".join(attr for attr in dir(event) if getattr(event, attr) is True)
                logger.debug("%s: %s", event, flags)

        if time.monotonic() - self._start_time > 60:
            # Event history is no longer needed, let's free some memory.
            self._starting_state = None

        events_lost_emitted = False
        while events:
            event = events.pop(0)

            lost_flags = self._events_lost_flags(event)
            if lost_flags:
                logger.warning(
                    "FSEvents reported dropped/rescan flags (%s) while watching %s",
                    ", ".join(lost_flags),
                    self.watch.path,
                )
                if not events_lost_emitted:
                    lost_path = self._encode_path(self.watch.resolved_path if self.watch.is_file else self.watch.path)
                    self.queue_event(EventsLostEvent(lost_path, is_directory=not self.watch.is_file))
                    events_lost_emitted = True
                continue

            src_path = self._encode_path(event.path)
            src_dirname = os.path.dirname(src_path)

            try:
                stat = os.stat(src_path)
            except OSError:
                stat = None

            exists = stat and stat.st_ino == event.inode

            # FSevents may coalesce multiple events for the same item + path into a
            # single event. However, events are never coalesced for different items at
            # the same path or for the same item at different paths. Therefore, the
            # event chains "removed -> created" and "created -> renamed -> removed" will
            # never emit a single native event and a deleted event *always* means that
            # the item no longer existed at the end of the event chain.

            # Some events will have a spurious `is_created` flag set, coalesced from an
            # already emitted and processed CreatedEvent. To filter those, we keep track
            # of all inodes which we know to be already created. This is safer than
            # keeping track of paths since paths are more likely to be reused than
            # inodes.

            # Likewise, some events will have a spurious `is_modified`,
            # `is_inode_meta_mod` or `is_xattr_mod` flag set. We currently do not
            # suppress those but could do so if the item still exists by caching the
            # stat result and verifying that it did change.

            if event.is_created and event.is_removed:
                # Events will only be coalesced for the same item / inode.
                # The sequence deleted -> created therefore cannot occur.
                # Any combination with renamed cannot occur either.

                if not self._is_historic_created_event(event):
                    self._queue_created_event(event, src_path, src_dirname)

                self._fs_view.add(event.inode)

                if event.is_modified:
                    self._queue_modified_event(event, src_path, src_dirname)
                elif self._is_meta_mod(event):
                    self._queue_attrib_event(event, src_path, src_dirname)

                self._queue_deleted_event(event, src_path, src_dirname)
                self._fs_view.discard(event.inode)

            else:
                if event.is_created and not self._is_historic_created_event(event):
                    self._queue_created_event(event, src_path, src_dirname)

                self._fs_view.add(event.inode)

                if event.is_modified:
                    self._queue_modified_event(event, src_path, src_dirname)
                elif self._is_meta_mod(event):
                    self._queue_attrib_event(event, src_path, src_dirname)

                if event.is_renamed:
                    # Check if we have a corresponding destination event in the watched path.
                    dst_event = next(
                        iter(e for e in events if e.is_renamed and e.inode == event.inode),
                        None,
                    )

                    if dst_event:
                        # Item was moved within the watched folder.
                        logger.debug("Destination event for rename is %s", dst_event)

                        dst_path = self._encode_path(dst_event.path)
                        dst_dirname = os.path.dirname(dst_path)

                        self._queue_renamed_event(event, src_path, dst_path, src_dirname, dst_dirname)
                        self._fs_view.add(event.inode)

                        for sub_moved_event in generate_sub_moved_events(src_path, dst_path):
                            self.queue_event(sub_moved_event)

                        # Process any coalesced flags for the dst_event.

                        events.remove(dst_event)

                        if dst_event.is_modified:
                            self._queue_modified_event(dst_event, dst_path, dst_dirname)
                        elif self._is_meta_mod(dst_event):
                            self._queue_attrib_event(dst_event, dst_path, dst_dirname)

                        if dst_event.is_removed:
                            self._queue_deleted_event(dst_event, dst_path, dst_dirname)
                            self._fs_view.discard(dst_event.inode)

                    elif exists:
                        # This is the destination event, item was moved into the watched
                        # folder.
                        self._queue_created_event(event, src_path, src_dirname)
                        self._fs_view.add(event.inode)

                        for sub_created_event in generate_sub_created_events(src_path):
                            self.queue_event(sub_created_event)

                    else:
                        # This is the source event, item was moved out of the watched
                        # folder.
                        self._queue_deleted_event(event, src_path, src_dirname)
                        self._fs_view.discard(event.inode)

                        # Skip further coalesced processing.
                        continue

                if event.is_removed:
                    # Won't occur together with renamed.
                    self._queue_deleted_event(event, src_path, src_dirname)
                    self._fs_view.discard(event.inode)

            if event.is_root_changed:
                # This will be set if root or any of its parents is renamed or deleted.
                # TODO: find out new path and generate DirMovedEvent?
                self.queue_event(DirDeletedEvent(self.watch.path))
                logger.debug("Stopping because root path was changed")
                self.stop()

                self._fs_view.clear()

    def events_callback(self, paths: list[bytes], inodes: list[int], flags: list[int], ids: list[int]) -> None:
        """Callback passed to FSEventStreamCreate(), it will receive all
        FS events and queue them.
        """
        cls = _fsevents.NativeEvent
        try:
            events = [
                cls(path, inode, event_flags, event_id)
                for path, inode, event_flags, event_id in zip(paths, inodes, flags, ids, strict=False)
            ]
            with self._lock:
                self.queue_events(self.timeout, events)
        except Exception:
            logger.exception("Unhandled exception in fsevents callback")

    def flush(self) -> None:
        """Flush buffered FSEvents without waiting for the stream latency window."""
        # Skip flushing from the run-loop thread itself to avoid re-entering the callback.
        if threading.current_thread() is self:
            return
        self._stream.flush()

    def start(self) -> None:
        super().start()
        self._stream_started.wait()
        error = self._startup_error
        self._startup_error = None
        if error is not None:
            self.join()
            raise error

    def run(self) -> None:
        self._start_time = time.monotonic()
        exit_error: Exception | None = None
        is_startup_failure = False
        try:
            self._stream.run(self.events_callback, self._stream_started.set)
        except BaseException as error:
            if not self._stream_started.is_set():
                # Startup failures are raised synchronously by start(); do not also
                # route them as asynchronous post-start exits through _notify_exit().
                is_startup_failure = True
                self._startup_error = error
                if isinstance(error, Exception):
                    self._exception = error
            elif isinstance(error, Exception):
                exit_error = error
                self._exception = error
                logger.exception("Unhandled exception in FSEventsEmitter")
            else:
                raise
        finally:
            self._stream_started.set()
            if not is_startup_failure:
                self._notify_exit(exit_error)

    def on_thread_start(self) -> None:
        if self.suppress_history:
            self._starting_state = DirectorySnapshot(os.fsdecode(self._absolute_watch_path))

    def _encode_path(self, path: bytes | str) -> bytes | str:
        """Encode path only if bytes were passed to this emitter."""
        return os.fsencode(path) if isinstance(self.watch.path, bytes) else path


class FSEventsObserver(BaseObserver):
    """macOS FSEvents observer.

    :param timeout:
        The timeout (in seconds) for the observer to wait on events.
    :param latency:
        Seconds the FSEvents API waits after an event before delivering it,
        applied to every stream this observer creates. See
        :class:`FSEventsEmitter` for what raising it buys.
    """

    def __init__(
        self,
        *,
        timeout: Seconds = DEFAULT_OBSERVER_TIMEOUT,
        latency: Seconds = DEFAULT_FSEVENTS_LATENCY,
        restart_policy: watchdog.utils.supervisor.RestartPolicy | None = None,
    ) -> None:
        super().__init__(FSEventsEmitter, timeout=timeout, latency=latency, restart_policy=restart_policy)

    def schedule(
        self,
        event_handler: FileSystemEventHandler | None,
        path: str | Path,
        *,
        recursive: bool = False,
        follow_symlink: bool = False,
        event_filter: Iterable[type[FileSystemEvent]] | None = None,
        emit_existing: bool = False,
    ) -> ObservedWatch:
        # Fix for issue #26: Trace/BPT error when given a unicode path
        # string. https://github.com/gorakhargosh/watchdog/issues#issue/26
        if isinstance(path, str):
            path = unicodedata.normalize("NFC", path)

        return super().schedule(
            event_handler,
            path,
            recursive=recursive,
            follow_symlink=follow_symlink,
            event_filter=event_filter,
            emit_existing=emit_existing,
        )
