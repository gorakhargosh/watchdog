from __future__ import annotations

import logging
import os.path
import platform
import threading
from typing import TYPE_CHECKING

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
    _select_event_type,
    generate_sub_created_events,
    generate_sub_moved_events,
)
from watchdog.observers.api import DEFAULT_EMITTER_TIMEOUT, DEFAULT_OBSERVER_TIMEOUT, BaseObserver, EventEmitter
from watchdog.observers.winapi import WATCHDOG_FILE_NOTIFY_FLAGS, DirectoryChangeReader, _require_notify_filter
from watchdog.utils.flush import wait_for_flush

if TYPE_CHECKING:
    import watchdog.utils.supervisor
    from watchdog.events import FileSystemEvent
    from watchdog.observers.api import EventQueue, ObservedWatch
    from watchdog.observers.winapi import WinAPINativeEvent
    from watchdog.utils import Seconds


logger = logging.getLogger(__name__)

_NAMED_PIPE_ROOTS = ("\\\\.\\pipe\\", "\\\\?\\pipe\\")


def _is_directory(winapi_event: WinAPINativeEvent, path: str) -> bool:
    """Return whether ``winapi_event`` refers to a directory.

    Prefer ``FileAttributes`` from ``ReadDirectoryChangesExW`` to avoid
    racy per-event ``os.path.isdir()`` syscalls; fall back to ``os.path.isdir()``
    when ``ReadDirectoryChangesW`` is used or attributes are unavailable.

    Events for named pipes carry no attributes, but a pipe is never a directory.
    It must not reach ``os.path.isdir()``, which opens the path: that connects to
    the pipe as a client and takes the instance its server is waiting on.
    """
    if winapi_event.is_directory is not None:
        return winapi_event.is_directory
    normalized = path.replace("/", "\\").lower()
    if normalized.startswith(_NAMED_PIPE_ROOTS) and normalized not in _NAMED_PIPE_ROOTS:
        return False
    return os.path.isdir(path)


class WindowsApiEmitter(EventEmitter):
    """Windows API-based emitter that uses ``ReadDirectoryChangesW`` or
    ``ReadDirectoryChangesExW`` to detect file system changes for a watch.

    :param notify_filter:
        ``dwNotifyFilter`` bitmask for this watch. See :class:`WindowsApiObserver`.
    :type notify_filter:
        ``int``
    """

    def __init__(
        self,
        event_queue: EventQueue,
        watch: ObservedWatch,
        *,
        timeout: Seconds = DEFAULT_EMITTER_TIMEOUT,
        event_filter: list[type[FileSystemEvent]] | None = None,
        notify_filter: int = WATCHDOG_FILE_NOTIFY_FLAGS,
    ) -> None:
        super().__init__(event_queue, watch, timeout=timeout, event_filter=event_filter)
        self.notify_filter = _require_notify_filter(notify_filter)
        self._lock = threading.RLock()
        self._reader: DirectoryChangeReader | None = None
        # The two halves of a rename are not guaranteed to reach one
        # get_events() batch, so the pairing outlives a queue_events() call.
        self._last_renamed_src_path = ""

    def on_thread_start(self) -> None:
        with self._lock:
            assert self._reader is None
            reader = DirectoryChangeReader(
                self.watch.path,
                recursive=self.watch.is_recursive,
                notify_filter=self.notify_filter,
            )
            self._reader = reader
        reader.start()

    if platform.python_implementation() == "PyPy":

        def start(self) -> None:
            """PyPy needs some time before receiving events, see #792."""
            super().start()
            # Avoid time.sleep() so callers/tests patching time.sleep do not abort startup.
            threading.Event().wait(0.01)

    def on_thread_stop(self) -> None:
        with self._lock:
            reader = self._reader
            self._reader = None
        if reader is not None:
            reader.stop()

    def flush(self) -> None:
        """Flush currently completed Windows directory-change events into the event queue.

        Drains all already-completed overlapped ``ReadDirectoryChanges*`` buffers
        without cancelling the active watch or blocking on an idle pending read.
        On local NTFS volumes, prior filesystem operations are observed to complete
        the armed notification before ``flush()`` returns, though Win32 does not
        document an unconditional synchronous guarantee across all filesystems.
        This barrier does not wait for future changes, cannot recover events
        already lost to kernel buffer overflow, and on remote SMB/network shares
        remains subject to server/network delivery latency.
        """
        if threading.current_thread() is self or not self.should_keep_running() or not self.is_alive():
            return
        with self._lock:
            reader = self._reader
        if reader is None:
            return
        done = threading.Event()
        if not reader.enqueue_flush(done):
            return
        wait_for_flush(done, lambda: self.is_alive() and self.should_keep_running())

    def queue_events(self, timeout: Seconds) -> None:
        with self._lock:
            reader = self._reader
        if reader is None:
            return  # reader has been stopped
        get_batch = getattr(reader, "_get_events_with_flushes", None)
        if get_batch is not None:
            winapi_events, flushes = get_batch(timeout)
        else:
            winapi_events, flushes = reader.get_events(timeout), []
        should_stop = False
        try:
            for winapi_event in winapi_events:
                src_path = os.path.join(self.watch.path, winapi_event.src_path)

                if winapi_event.is_renamed_old:
                    self._last_renamed_src_path = src_path
                elif winapi_event.is_renamed_new:
                    dest_path = src_path
                    src_path = self._last_renamed_src_path
                    self._last_renamed_src_path = ""
                    if _is_directory(winapi_event, dest_path):
                        self.queue_event(DirMovedEvent(src_path, dest_path))
                        if self.watch.is_recursive:
                            for sub_moved_event in generate_sub_moved_events(src_path, dest_path):
                                self.queue_event(sub_moved_event)
                    else:
                        self.queue_event(FileMovedEvent(src_path, dest_path))
                elif winapi_event.is_attrib:
                    cls = _select_event_type(
                        DirAttribEvent, FileAttribEvent, is_directory=_is_directory(winapi_event, src_path)
                    )
                    self.queue_event(cls(src_path))
                elif winapi_event.is_modified:
                    cls = _select_event_type(
                        DirModifiedEvent, FileModifiedEvent, is_directory=_is_directory(winapi_event, src_path)
                    )
                    self.queue_event(cls(src_path))
                elif winapi_event.is_added:
                    isdir = _is_directory(winapi_event, src_path)
                    cls = _select_event_type(DirCreatedEvent, FileCreatedEvent, is_directory=isdir)
                    self.queue_event(cls(src_path))
                    if isdir and self.watch.is_recursive:
                        for sub_created_event in generate_sub_created_events(src_path):
                            self.queue_event(sub_created_event)
                elif winapi_event.is_removed:
                    # ReadDirectoryChangesExW (Windows 10 1709+ / Server 2019+ on NTFS)
                    # includes FileAttributes even for deleted paths, allowing deleted
                    # directories to emit DirDeletedEvent (#92, #1153). On older Windows
                    # versions or non-NTFS/network volumes that fall back to legacy
                    # ReadDirectoryChangesW (is_directory is None), FileDeletedEvent is
                    # still emitted because os.path.isdir() cannot inspect a deleted path.
                    cls = _select_event_type(
                        DirDeletedEvent, FileDeletedEvent, is_directory=bool(winapi_event.is_directory)
                    )
                    self.queue_event(cls(src_path))
                elif winapi_event.is_removed_self:
                    self.queue_event(DirDeletedEvent(self.watch.path))
                    should_stop = True
                elif winapi_event.is_overflow:
                    logger.warning(
                        "Some file system events were lost due to a buffer overflow while watching %s",
                        self.watch.path,
                    )
                    self.queue_event(
                        EventsLostEvent(
                            self.watch.resolved_path if self.watch.is_file else self.watch.path,
                            is_directory=not self.watch.is_file,
                        )
                    )
        finally:
            # Always release flush waiters even if translation raises so callers
            # never deadlock; EventEmitter.run() records any exception on self.exception.
            for done in flushes:
                done.set()
        if should_stop:
            # watched directory was deleted, stop observer threads
            self.stop()


class WindowsApiObserver(BaseObserver):
    """Observer thread that schedules watching directories and dispatches
    calls to event handlers.

    .. note::
        Accurate directory classification for deleted paths (``DirDeletedEvent``)
        and syscall-free directory detection rely on ``ReadDirectoryChangesExW``
        (Windows 10 version 1709+ / Windows Server 2019+ on NTFS). On older
        Windows versions or non-NTFS/network volumes, Watchdog automatically
        falls back to ``ReadDirectoryChangesW``, where ``os.path.isdir()`` is
        used for existing paths and deleted entries emit ``FileDeletedEvent``.

    :param timeout:
        Timeout for the observer to wait on events.
    :type timeout:
        ``Seconds``
    :param notify_filter:
        ``dwNotifyFilter`` bitmask passed to ``ReadDirectoryChangesW`` and
        ``ReadDirectoryChangesExW`` for every watch this observer creates.
        Combine the ``FILE_NOTIFY_CHANGE_*`` constants in
        :mod:`watchdog.observers.winapi`. Defaults to
        :data:`~watchdog.observers.winapi.WATCHDOG_FILE_NOTIFY_FLAGS`, which
        includes ``FILE_NOTIFY_CHANGE_LAST_ACCESS``. Access-time updates can
        be far more frequent than content changes; mask that flag out when
        they are not useful, for example
        ``WATCHDOG_FILE_NOTIFY_FLAGS & ~FILE_NOTIFY_CHANGE_LAST_ACCESS``.
        Watches that need different masks belong on different observers.
    :type notify_filter:
        ``int``
    """

    def __init__(
        self,
        *,
        timeout: Seconds = DEFAULT_OBSERVER_TIMEOUT,
        notify_filter: int = WATCHDOG_FILE_NOTIFY_FLAGS,
        restart_policy: watchdog.utils.supervisor.RestartPolicy | None = None,
    ) -> None:
        super().__init__(
            WindowsApiEmitter,
            timeout=timeout,
            notify_filter=_require_notify_filter(notify_filter),
            restart_policy=restart_policy,
        )
