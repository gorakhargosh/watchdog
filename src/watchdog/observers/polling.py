""":module: watchdog.observers.polling
:synopsis: Polling emitter implementation.
:author: yesudeep@google.com (Yesudeep Mangalapilly)
:author: Mickaël Schoentgen <contact@tiger-222.fr>

Classes
-------
.. autoclass:: PollingEmitter
   :members:
   :show-inheritance:

.. autoclass:: PollingObserver
   :members:
   :show-inheritance:

.. autoclass:: PollingObserverVFS
   :members:
   :show-inheritance:
   :special-members:
"""

from __future__ import annotations

import errno
import logging
import os
import threading
from functools import partial
from typing import TYPE_CHECKING

from watchdog.events import (
    DirAttribEvent,
    DirCreatedEvent,
    DirDeletedEvent,
    DirModifiedEvent,
    DirMovedEvent,
    FileAttribEvent,
    FileCreatedEvent,
    FileDeletedEvent,
    FileModifiedEvent,
    FileMovedEvent,
)
from watchdog.observers.api import DEFAULT_EMITTER_TIMEOUT, DEFAULT_OBSERVER_TIMEOUT, BaseObserver, EventEmitter
from watchdog.utils.dirsnapshot import DirectorySnapshot, DirectorySnapshotDiff, EmptyDirectorySnapshot
from watchdog.utils.sync import ScannedEntry, norm_path_key, resolve_path

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    import watchdog.utils.supervisor
    from watchdog.events import FileSystemEvent
    from watchdog.observers.api import EventQueue, ObservedWatch
    from watchdog.utils import Seconds

logger = logging.getLogger(__name__)


class PollingEmitter(EventEmitter):
    """Platform-independent emitter that polls a directory to detect file
    system changes.
    """

    def __init__(
        self,
        event_queue: EventQueue,
        watch: ObservedWatch,
        *,
        timeout: Seconds = DEFAULT_EMITTER_TIMEOUT,
        event_filter: list[type[FileSystemEvent]] | None = None,
        stat: Callable[[str], os.stat_result] = os.stat,
        listdir: Callable[[str | None], Iterator[os.DirEntry]] = os.scandir,
    ) -> None:
        super().__init__(event_queue, watch, timeout=timeout, event_filter=event_filter)
        self._snapshot: DirectorySnapshot = EmptyDirectorySnapshot()
        self._lock = threading.Lock()
        self._snapshot_failing = False
        self._take_snapshot: Callable[[], DirectorySnapshot] = lambda: DirectorySnapshot(
            self.watch.path,
            recursive=self.watch.is_recursive,
            stat=stat,
            listdir=listdir,
        )

    def on_thread_start(self) -> None:
        """Take the first snapshot of the watched directory.

        Later snapshots are compared against this one to detect changes.
        """
        with self._lock:
            snapshot = self._take_snapshot()
            # DirectorySnapshot._walk swallows ENOTDIR on the root; reject a
            # non-directory here so RestartPolicy retries cleanly instead of
            # falsely reviving and re-emitting DirDeletedEvent.
            if not snapshot.isdir(self.watch.path):
                raise NotADirectoryError(errno.ENOTDIR, os.strerror(errno.ENOTDIR), self.watch.path)
            self._snapshot = snapshot

    def _enqueue_snapshot_sync(
        self,
        enqueue_barrier: Callable[[list[ScannedEntry]], None],
    ) -> bool:
        """Copy the current in-memory snapshot and enqueue the startup barrier
        under ``self._lock``.

        Because :meth:`queue_events` holds ``self._lock`` while diffing and
        enqueueing events, every event from snapshots up to ``self._snapshot``
        is strictly ahead of the barrier and every subsequent poll diff is
        strictly behind it — with zero extra disk scans and full support for
        :class:`PollingObserverVFS`.

        Lock ordering when called from :class:`BaseObserver`:
        ``BaseObserver._lock`` -> ``PollingEmitter._lock`` ->
        ``BaseObserver._drain_lock`` -> ``EventQueue.mutex`` (avoid bounded
        ``EventQueue`` sizes that can block while ``BaseObserver._lock`` is held).
        """
        with self._lock:
            root_norm = norm_path_key(self.watch.path)
            entries: list[ScannedEntry] = []
            for raw_path in self._snapshot.paths:
                path_str = os.fsdecode(raw_path)
                is_dir = self._snapshot.isdir(raw_path)
                if self.watch.is_file:
                    if is_dir:
                        continue
                    if resolve_path(path_str, follow_symlink=self.watch.follow_symlink) != self.watch.resolved_path:
                        continue
                elif norm_path_key(path_str) == root_norm:
                    continue
                entries.append(ScannedEntry(path_str, is_directory=is_dir))
            enqueue_barrier(entries)
        return True

    def queue_events(self, timeout: Seconds) -> None:
        """Wait ``timeout`` seconds, then queue events for any changes.

        Takes a new snapshot of the watched directory and compares it with the
        previous one. An event is queued for each file or directory that was
        created, deleted, modified or moved. Returns early if the emitter is
        stopped while waiting.

        If the watched directory no longer exists or is not a directory, a
        :class:`~watchdog.events.DirDeletedEvent` is queued (or a
        :class:`~watchdog.events.FileDeletedEvent` for a single-file watch if
        the file was present in the previous snapshot) and the emitter stops.
        Other :class:`OSError` exceptions are logged and retried on the next
        poll.

        :param timeout:
            Seconds to wait between successive snapshots. Polling emitters use
            this as the polling interval.
        """

        # We don't want to hit the disk continuously.
        # timeout behaves like an interval for polling emitters.
        if self.stopped_event.wait(timeout):
            return

        with self._lock:
            if not self.should_keep_running():
                return

            # Get event diff between fresh snapshot and previous snapshot.
            # Update snapshot.
            new_snapshot: DirectorySnapshot | None = None
            try:
                new_snapshot = self._take_snapshot()
            except (FileNotFoundError, NotADirectoryError):
                pass
            except OSError as exc:
                # Other errors (EIO, ESTALE, EHOSTDOWN, ...) are often temporary,
                # e.g. a network share that is briefly unreachable. Keep the last
                # snapshot and try again on the next poll, so that changes made
                # in the meantime are still reported.
                if not self._snapshot_failing:
                    self._snapshot_failing = True
                    logger.warning("Cannot take a snapshot of %r, will retry: %s", self.watch.path, exc)
                return

            # DirectorySnapshot._walk swallows ENOTDIR on the root, so check
            # directly to detect a watched dir (or file parent) replaced by a file.
            if new_snapshot is None or not new_snapshot.isdir(self.watch.path):
                if not self.watch.is_file:
                    self.queue_event(DirDeletedEvent(self.watch.path))
                elif self.watch.resolved_path in self._snapshot.paths:
                    self.queue_event(FileDeletedEvent(self.watch.resolved_path))
                self.stop()
                return

            if self._snapshot_failing:
                self._snapshot_failing = False
                logger.info("Snapshot of %r succeeded again, resuming", self.watch.path)

            events = DirectorySnapshotDiff(self._snapshot, new_snapshot)
            self._snapshot = new_snapshot

            # Files.
            for src_path in events.files_deleted:
                self.queue_event(FileDeletedEvent(src_path))
            for src_path in events.files_modified:
                self.queue_event(FileModifiedEvent(src_path))
            for src_path in events.files_created:
                self.queue_event(FileCreatedEvent(src_path))
            for src_path, dest_path in events.files_moved:
                self.queue_event(FileMovedEvent(src_path, dest_path))
            for src_path in events.files_attrib:
                self.queue_event(FileAttribEvent(src_path))

            # Directories.
            for src_path in events.dirs_deleted:
                self.queue_event(DirDeletedEvent(src_path))
            for src_path in events.dirs_modified:
                self.queue_event(DirModifiedEvent(src_path))
            for src_path in events.dirs_created:
                self.queue_event(DirCreatedEvent(src_path))
            for src_path, dest_path in events.dirs_moved:
                self.queue_event(DirMovedEvent(src_path, dest_path))
            for src_path in events.dirs_attrib:
                self.queue_event(DirAttribEvent(src_path))


class PollingObserver(BaseObserver):
    """Platform-independent observer that polls a directory to detect file
    system changes.

    If a poll fails because the watched directory no longer exists
    (``FileNotFoundError`` or ``NotADirectoryError``), a
    :class:`~watchdog.events.DirDeletedEvent` is emitted (or a
    :class:`~watchdog.events.FileDeletedEvent` for a single-file watch if it
    was present in the previous snapshot) and watching stops. Any other
    ``OSError``, for instance while a network share is briefly unreachable, is
    logged once and the next poll tries again. Changes made
    in the meantime are reported once the directory can be read again. An
    outage that the OS reports as ``ENOENT`` still looks like a deletion.
    """

    def __init__(
        self,
        *,
        timeout: Seconds = DEFAULT_OBSERVER_TIMEOUT,
        restart_policy: watchdog.utils.supervisor.RestartPolicy | None = None,
    ) -> None:
        super().__init__(PollingEmitter, timeout=timeout, restart_policy=restart_policy)


class PollingObserverVFS(BaseObserver):
    """File system independent observer that polls a directory to detect changes."""

    def __init__(
        self,
        stat: Callable[[str], os.stat_result],
        listdir: Callable[[str | None], Iterator[os.DirEntry]],
        *,
        polling_interval: Seconds = 1,
        restart_policy: watchdog.utils.supervisor.RestartPolicy | None = None,
    ) -> None:
        """:param stat: stat function. See ``os.stat`` for details.
        :param listdir: listdir function. See ``os.scandir`` for details.
        :type polling_interval: Seconds
        :param polling_interval: interval between polling the file system.
        """
        emitter_cls = partial(PollingEmitter, stat=stat, listdir=listdir)
        super().__init__(emitter_cls, timeout=polling_interval, restart_policy=restart_policy)  # type: ignore[arg-type]
