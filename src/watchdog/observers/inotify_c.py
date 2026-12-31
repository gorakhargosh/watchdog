from __future__ import annotations

import ctypes
import ctypes.util
import errno
import logging
import os
import select
import struct
import threading
import time
import warnings
from ctypes import c_char_p, c_int, c_uint32
from dataclasses import dataclass, field
from functools import reduce
from queue import Empty, SimpleQueue
from typing import TYPE_CHECKING, ClassVar, NewType, Protocol, cast

from watchdog.utils import BaseThread, UnsupportedLibcError
from watchdog.utils.flush import FlushWakePipe, wait_for_flush, wake_queued_flushes

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Sequence

logger = logging.getLogger(__name__)

libc = ctypes.CDLL(None)

if not hasattr(libc, "inotify_init") or not hasattr(libc, "inotify_add_watch") or not hasattr(libc, "inotify_rm_watch"):
    error = f"Unsupported libc version found: {libc._name}"  # noqa:SLF001
    raise UnsupportedLibcError(error)


WatchDescriptor = NewType("WatchDescriptor", int)
Mask = NewType("Mask", int)

inotify_add_watch = cast(
    "Callable[[int, bytes, int], WatchDescriptor]",
    ctypes.CFUNCTYPE(c_int, c_int, c_char_p, c_uint32, use_errno=True)(("inotify_add_watch", libc)),
)

inotify_rm_watch = cast(
    "Callable[[int, WatchDescriptor], int]",
    ctypes.CFUNCTYPE(c_int, c_int, c_uint32, use_errno=True)(("inotify_rm_watch", libc)),
)

inotify_init = cast("Callable[[], int]", ctypes.CFUNCTYPE(c_int, use_errno=True)(("inotify_init", libc)))


class InotifyConstants:
    # User-space events
    IN_ACCESS: ClassVar[Mask] = Mask(0x00000001)  # File was accessed.
    IN_MODIFY: ClassVar[Mask] = Mask(0x00000002)  # File was modified.
    IN_ATTRIB: ClassVar[Mask] = Mask(0x00000004)  # Meta-data changed.
    IN_CLOSE_WRITE: ClassVar[Mask] = Mask(0x00000008)  # Writable file was closed.
    IN_CLOSE_NOWRITE: ClassVar[Mask] = Mask(0x00000010)  # Unwritable file closed.
    IN_OPEN: ClassVar[Mask] = Mask(0x00000020)  # File was opened.
    IN_MOVED_FROM: ClassVar[Mask] = Mask(0x00000040)  # File was moved from X.
    IN_MOVED_TO: ClassVar[Mask] = Mask(0x00000080)  # File was moved to Y.
    IN_CREATE: ClassVar[Mask] = Mask(0x00000100)  # Subfile was created.
    IN_DELETE: ClassVar[Mask] = Mask(0x00000200)  # Subfile was deleted.
    IN_DELETE_SELF: ClassVar[Mask] = Mask(0x00000400)  # Self was deleted.
    IN_MOVE_SELF: ClassVar[Mask] = Mask(0x00000800)  # Self was moved.

    # Helper user-space events.
    IN_MOVE: ClassVar[Mask] = Mask(IN_MOVED_FROM | IN_MOVED_TO)  # Moves.

    # Events sent by the kernel to a watch.
    IN_UNMOUNT: ClassVar[Mask] = Mask(0x00002000)  # Backing file system was unmounted.
    IN_Q_OVERFLOW: ClassVar[Mask] = Mask(0x00004000)  # Event queued overflowed.
    IN_IGNORED: ClassVar[Mask] = Mask(0x00008000)  # File was ignored.

    # Special flags.
    IN_ONLYDIR: ClassVar[Mask] = Mask(0x01000000)  # Only watch the path if it's a directory.
    IN_DONT_FOLLOW: ClassVar[Mask] = Mask(0x02000000)  # Do not follow a symbolic link.
    IN_EXCL_UNLINK: ClassVar[Mask] = Mask(0x04000000)  # Exclude events on unlinked objects
    IN_MASK_ADD: ClassVar[Mask] = Mask(0x20000000)  # Add to the mask of an existing watch.
    IN_ISDIR: ClassVar[Mask] = Mask(0x40000000)  # Event occurred against directory.
    IN_ONESHOT: ClassVar[Mask] = Mask(0x80000000)  # Only send event once.

    # All user-space events.
    IN_ALL_EVENTS: ClassVar[Mask] = reduce(
        lambda x, y: Mask(x | y),
        [
            IN_ACCESS,
            IN_MODIFY,
            IN_ATTRIB,
            IN_CLOSE_WRITE,
            IN_CLOSE_NOWRITE,
            IN_OPEN,
            IN_MOVED_FROM,
            IN_MOVED_TO,
            IN_DELETE,
            IN_CREATE,
            IN_DELETE_SELF,
            IN_MOVE_SELF,
        ],
    )

    # Flags for ``inotify_init1``
    IN_CLOEXEC: ClassVar[Mask] = Mask(0x02000000)
    IN_NONBLOCK: ClassVar[Mask] = Mask(0x00004000)


INOTIFY_ALL_CONSTANTS: dict[str, Mask] = {
    name: getattr(InotifyConstants, name)
    for name in dir(InotifyConstants)
    if name.startswith("IN_") and name not in {"IN_ALL_EVENTS", "IN_MOVE"}
}


# Watchdog's API cares only about these events.
WATCHDOG_ALL_EVENTS: Mask = reduce(
    lambda x, y: Mask(x | y),
    [
        InotifyConstants.IN_MODIFY,
        InotifyConstants.IN_ATTRIB,
        InotifyConstants.IN_MOVED_FROM,
        InotifyConstants.IN_MOVED_TO,
        InotifyConstants.IN_CREATE,
        InotifyConstants.IN_DELETE,
        InotifyConstants.IN_DELETE_SELF,
        InotifyConstants.IN_DONT_FOLLOW,
        InotifyConstants.IN_CLOSE_WRITE,
        InotifyConstants.IN_CLOSE_NOWRITE,
        InotifyConstants.IN_OPEN,
    ],
)


def _get_mask_string(mask: int) -> str:
    return "|".join(name for name, c_val in INOTIFY_ALL_CONSTANTS.items() if mask & c_val)


class InotifyEventStruct(ctypes.Structure):
    """Structure representation of the inotify_event structure
    (used in buffer size calculations)::

        struct inotify_event {
            __s32 wd;            /* watch descriptor */
            __u32 mask;          /* watch mask */
            __u32 cookie;        /* cookie to synchronize two events */
            __u32 len;           /* length (including nulls) of name */
            char  name[0];       /* stub for possible name */
        };
    """

    _fields_ = (
        ("wd", c_int),
        ("mask", c_uint32),
        ("cookie", c_uint32),
        ("len", c_uint32),
        ("name", c_char_p),
    )


EVENT_SIZE = ctypes.sizeof(InotifyEventStruct)
DEFAULT_NUM_EVENTS = 2048
DEFAULT_EVENT_BUFFER_SIZE = DEFAULT_NUM_EVENTS * (EVENT_SIZE + 16)

# Burst-coalescing thresholds to avoid waking the dispatcher on every small read:
# reads arriving within 1 ms of the previous batch enter coalescing until reaching
# the ~16 KB stopping threshold (or approximate 1 ms window), while reads after
# >= 1 ms of idle are enqueued immediately with zero delay.
# Note: _COALESCE_MAX_BYTES is a stopping threshold rather than a strict byte cap.
# TODO: Consider exposing these thresholds as configurable options on InotifyFD.
_COALESCE_MAX_BYTES = 16384
_COALESCE_BURST_GAP_S = 0.001
_COALESCE_WINDOW_S = 0.001
_COALESCE_POLL_TIMEOUT_MS = 1


CallbackId = NewType("CallbackId", int)


class WatchCallback(Protocol):
    def on_event(self, event: InotifyEvent) -> None:
        """called for every event for each watch this callback is registered at."""
        ...

    def on_watch_deleted(self, wd: WatchDescriptor) -> None:
        """Called when a watch that this callback is registered at is removed.
        This is the case when the watched object is deleted."""
        ...

    def on_queue_overflow(self) -> None:
        """Called when the kernel inotify queue overflows."""
        ...

    def on_events_lost(self) -> None:
        """Called after :meth:`on_queue_overflow` has returned for every callback."""
        ...

    def on_error(self, error: Exception) -> None:
        """Called when the underlying :class:`InotifyFD` thread fails with ``error``."""
        ...


@dataclass
class Watch:
    """Represents an inotify watch"""

    wd: WatchDescriptor
    """the inotify watch descriptor"""
    mask: Mask
    """the mask used"""
    _initial_creation_path: bytes
    """the original(!) path being watched.
    .. NOTE:: Do **NOT** use when creating or interpreting events, finding watches
    or similar. This is purely meant to help debugging.

    If a watched file/folder gets moved and we create a new watch for the
    file/folder at the new path, inotify will give us the same watch descriptor,
    which is still remembered undr the old path.
    """
    callbacks: dict[CallbackId, WatchCallback] = field(default_factory=dict, init=False, compare=False)
    """callbacks to be called when an event for this watch is fired. dict[<some form of id>, Callback]"""

    @property
    def is_used(self) -> bool:
        return bool(self.callbacks)

    def short_str(self) -> str:
        contents = ", ".join(
            [
                f"wd={self.wd}",
                f"mask={_get_mask_string(self.mask)}",
                f"_initial_creation_path={self._initial_creation_path!r}",
            ]
        )
        return f"<{type(self).__name__}: {contents}>"


class InotifyFD(BaseThread):
    """Linux inotify(7) API wrapper class.
    Allows adding and removing callbacks to specific inotify watches, keeps
    track of them, and automatically calls the appropriate callbacks for each
    event.

    Watches are created and removed as needed.
    """

    # get_instance() returns a shared instance; direct construction creates independent instances.
    _instance: ClassVar[InotifyFD | None] = None
    _global_lock: ClassVar[threading.Lock] = threading.Lock()

    def __init__(self) -> None:
        super().__init__()

        # The file descriptor associated with the inotify instance.
        self._inotify_fd: int = self._create_inotify_fd()

        self._lock = threading.Lock()
        self._closed = False
        self._is_reading = True
        self._kill_r, self._kill_w = os.pipe()
        # Separate wake pipe so flush() can wake poll() without closing the FD.
        self._flush_pipe = FlushWakePipe()

        # used by _check_inotify_fd to tell if we can read _inotify_fd without blocking
        if hasattr(select, "poll"):
            self._poller: select.poll | None = select.poll()
            self._poller.register(self._inotify_fd, select.POLLIN)
            self._poller.register(self._kill_r, select.POLLIN)
            self._poller.register(self._flush_pipe.fileno(), select.POLLIN)
        else:
            self._poller = None

        # Stores the callbacks for a given watch descriptor.
        self._watch_for_wd: dict[WatchDescriptor, Watch] = {}

        # Unbounded FIFO queue decoupling kernel FD reads from callback dispatch;
        # absorbs bursts without IN_Q_OVERFLOW (grows if producer permanently outpaces dispatch).
        self._raw_queue: SimpleQueue[bytes | threading.Event] = SimpleQueue()
        self._dispatch_error: BaseException | None = None
        self._error: Exception | None = None
        self._dispatch_thread: threading.Thread | None = None

    @classmethod
    def _create_inotify_fd(cls) -> int:
        inotify_fd = inotify_init()
        if inotify_fd == -1:
            InotifyFD._raise_error()
        return inotify_fd

    @classmethod
    def get_instance(cls) -> InotifyFD:
        """Use this class method to get the shared running InotifyFD instance."""
        with cls._global_lock:
            # Create and start the shared instance only once.
            if cls._instance is None:
                cls._instance = InotifyFD()
                cls._instance.start()
            return cls._instance

    def add_callback(
        self,
        path: bytes,
        mask: Mask,
        callback: WatchCallback,
        id_: CallbackId,
        *,
        idempotent: bool = False,
    ) -> WatchDescriptor:
        """Adds a callback for the given path to monitor events specified by the
        mask. If a watch already exists for the given path, it is reused.
        If a callback with the given id_ already exists for this watch, it is overwritten and a warning is generated.

        :param path:
            Path to begin monitoring.
        :param mask:
            Event bit mask.
        :param callback:
            Function to be called when an event for this watch is fired
        :param id_:
            Some form of id usd to identify the callback (for example to remove it later on...).
            The id must be unique only within a given watch.
        :param idempotent:
            Do not warn or replace an existing identical callback.
        """
        with self._lock:
            return self._add_callback(path, mask, callback, id_, idempotent=idempotent)

    def watch_descriptor_for(self, path: bytes, mask: Mask) -> WatchDescriptor:
        """Return the kernel's watch descriptor for ``path``.

        A path whose inode is already watched gets its existing descriptor back, with ``mask``
        added to the events it reports and none removed, so the other callbacks on the watch
        keep theirs: no callback changes. Otherwise the kernel creates a watch that no callback
        owns yet, so pass the path to :meth:`add_callback` next.

        :param path:
            Path to look up.
        :param mask:
            Event bit mask, as passed to :meth:`add_callback`.
        """
        with self._lock:
            wd = inotify_add_watch(self._inotify_fd, path, Mask(InotifyConstants.IN_MASK_ADD | mask))
            if wd == -1:
                InotifyFD._raise_error()
            return WatchDescriptor(wd)

    def remove_callbacks(self, callbacks: list[tuple[WatchDescriptor, CallbackId]]) -> None:
        """Removes callbacks from WatchDescriptors. If a callback was the last
        callback on a watch, the watch is removed. Otherwise, just the callback
        is removed from the watch.

        If no watch for a given WatchDescriptor exists or no callback with the
        given id_ for the watch exists, a warning is generated.

        Implementation Note:
        This does not use the path to identify a watch, because the _actual_
        path of a watch can change if the watched file/folder is moved.

        :param callbacks:
            a list of (WatchDescriptor, callback id)-tuples for each of which
            the callback will be removed from the WatchDescriptor.
        """
        with self._lock:
            for wd, id_ in callbacks:
                self._remove_callback(wd, id_)

    def on_thread_stop(self) -> None:
        self.close()

    def is_internal_thread(self) -> bool:
        """Return True if called from the inotify reader or dispatcher thread."""
        return threading.current_thread() in (self, self._dispatch_thread)

    def flush(self) -> None:
        """Drain all currently readable kernel inotify bytes through callback dispatch."""
        if self.is_internal_thread():
            return
        if self._closed or not self.is_alive():
            return
        done = self._flush_pipe.request()
        if done is not None:
            wait_for_flush(done, lambda: not self._closed and self.is_alive())

    def _wake_pending_flushes(self) -> None:
        flush_pipe = getattr(self, "_flush_pipe", None)
        if flush_pipe is not None:
            flush_pipe.disable()
        wake_queued_flushes(self._raw_queue)

    def _unique_callbacks_locked(self) -> tuple[WatchCallback, ...]:
        """Return deduplicated registered callbacks; caller must hold ``self._lock``."""
        return tuple(
            {
                id(callback): callback for watch in self._watch_for_wd.values() for callback in watch.callbacks.values()
            }.values()
        )

    def _notify_fatal_error(self, error: Exception) -> None:
        """Record ``error`` once (unless already closed) and notify registered callbacks."""
        with self._lock:
            if self._error is not None or self._closed:
                return
            self._error = error
            callbacks = self._unique_callbacks_locked()
        for callback in callbacks:
            try:
                callback.on_error(error)
            except Exception:
                logger.exception("Error notifying callback %r of inotify failure", callback)

    def run(self) -> None:
        """Read raw event chunks from `inotify` into C-extension SimpleQueue and dispatch on worker thread."""
        dispatch_thread = threading.Thread(
            target=self._dispatch_raw_buffers,
            name="InotifyFD-Dispatcher",
            daemon=True,
        )
        self._dispatch_thread = dispatch_thread
        dispatch_started = False
        reader_error: Exception | None = None
        try:
            dispatch_thread.start()
            dispatch_started = True
            last_read_t = 0.0
            while self.should_keep_running() and not self._closed:
                event_buffer = self._read_event_buffer(DEFAULT_EVENT_BUFFER_SIZE)
                if event_buffer:
                    now = time.perf_counter()
                    # If this read arrived shortly after the previous batch, coalesce trailing
                    # burst chunks up to _COALESCE_MAX_BYTES before waking the dispatcher.
                    if (now - last_read_t) < _COALESCE_BURST_GAP_S and len(event_buffer) < _COALESCE_MAX_BYTES:
                        event_buffer = self._coalesce_event_buffer(event_buffer, now + _COALESCE_WINDOW_S)
                        now = time.perf_counter()
                    last_read_t = now
                    self._raw_queue.put(event_buffer)
                flush_requests = self._flush_pipe.drain()
                if flush_requests:
                    try:
                        # Drain all remaining kernel-buffered events before enqueuing flush fences.
                        while self.should_keep_running() and not self._closed:
                            more = self._read_event_buffer(DEFAULT_EVENT_BUFFER_SIZE, timeout_ms=0)
                            if not more:
                                break
                            self._raw_queue.put(more)
                        for done in flush_requests:
                            self._raw_queue.put(done)
                        flush_requests = []
                    finally:
                        for done in flush_requests:
                            done.set()
        except Exception as exc:
            reader_error = exc
            raise
        finally:
            if dispatch_started:
                # Wake and stop the dispatcher thread.
                self._raw_queue.put(b"")
                dispatch_thread.join(timeout=5)
                if reader_error is not None:
                    self._notify_fatal_error(reader_error)
            else:
                if reader_error is not None:
                    self._notify_fatal_error(reader_error)
                self._wake_pending_flushes()
                self.close()
        if self._dispatch_error is not None:
            raise self._dispatch_error

    def _coalesce_event_buffer(self, first_chunk: bytes, deadline: float) -> bytes:
        """Coalesce consecutive burst reads up to `_COALESCE_MAX_BYTES` within a bounded deadline."""
        chunks = [first_chunk]
        total_len = len(first_chunk)
        while (
            total_len < _COALESCE_MAX_BYTES
            and time.perf_counter() < deadline
            and self.should_keep_running()
            and not self._closed
        ):
            more = self._read_event_buffer(DEFAULT_EVENT_BUFFER_SIZE, timeout_ms=_COALESCE_POLL_TIMEOUT_MS)
            if not more:
                break
            chunks.append(more)
            total_len += len(more)
        return b"".join(chunks) if len(chunks) > 1 else first_chunk

    def _dispatch_raw_buffers(self) -> None:
        """Consume raw byte chunks from SimpleQueue, unpack structs, and invoke callbacks."""
        try:
            while True:
                item = self._raw_queue.get()
                while True:
                    if isinstance(item, threading.Event):
                        item.set()
                    elif not item:
                        return
                    elif not self._closed:
                        for wd, mask, cookie, name in InotifyFD._parse_event_buffer(item):
                            if wd != -1 or mask & InotifyConstants.IN_Q_OVERFLOW:
                                self.handle_event(InotifyEvent(wd, mask, cookie, name))
                    else:
                        # Skip dispatching trailing events after instance has closed
                        break
                    try:
                        item = self._raw_queue.get_nowait()
                    except Empty:
                        break
        except BaseException as exc:
            self._dispatch_error = exc
            if isinstance(exc, Exception):
                self._notify_fatal_error(exc)
            self.stop()
        finally:
            self._wake_pending_flushes()

    def close(self) -> None:
        """Closes the inotify instance and removes all associated watches."""
        delete_callbacks = []
        with self._lock:
            if not self._closed:
                self._closed = True
                for wd in self._watch_for_wd.copy():
                    inotify_rm_watch(self._inotify_fd, wd)
                    delete_callbacks.append((wd, self._remove_watch(wd)))
                self._watch_for_wd.clear()

                if self._is_reading:
                    # inotify_rm_watch() should write data to _inotify_fd and wake
                    # the thread, but writing to the kill channel will guarantee this
                    os.write(self._kill_w, b"!")
                else:
                    self._close_resources()

        # Unblock any in-flight flush() waiters and reject new ones without closing
        # the pipe FDs yet (the reader thread may still be inside poll()/select();
        # _close_resources() closes the FDs once reading has stopped).
        self._flush_pipe.disable()

        # execute callbacks outside of lock, as they might attempt to register / unregister watches:
        for wd, callbacks in delete_callbacks:
            for callback in callbacks:
                callback.on_watch_deleted(wd)

    def handle_event(self, event: InotifyEvent) -> None:
        if event.is_queue_overflow:
            with self._lock:
                overflow_callbacks = self._unique_callbacks_locked()
            logger.warning("Inotify queue overflowed; filesystem events were lost")
            for callback in overflow_callbacks:
                callback.on_queue_overflow()
            # Report the loss only once every watch has recovered, so a rescan sees them repaired.
            for callback in overflow_callbacks:
                callback.on_events_lost()
            return

        with self._lock:
            if event.is_ignored:
                # Clean up book-keeping for deleted watches.
                delete_callbacks: Sequence[WatchCallback] = self._remove_watch(event.wd)
                callbacks: Sequence[WatchCallback] = ()
            else:
                delete_callbacks = ()
                watch = self._watch_for_wd.get(event.wd)

                # watch might have been removed already. Also copy, because
                # watch.callbacks might change during later iteration
                callbacks = list(watch.callbacks.values()) if watch is not None else ()

        # execute callbacks outside of lock, as they might need to register / unregister watches:
        for callback in callbacks:
            callback.on_event(event)
        for callback in delete_callbacks:
            callback.on_watch_deleted(event.wd)

    def read_events(self, *, event_buffer_size: int = DEFAULT_EVENT_BUFFER_SIZE) -> list[InotifyEvent]:
        """
        Reads events from inotify and yields them.
        All appropriate exiting watches are automatically moved when a move event occurs.
        """
        event_buffer = self._read_event_buffer(event_buffer_size)
        return [
            InotifyEvent(wd, mask, cookie, name)
            for wd, mask, cookie, name in InotifyFD._parse_event_buffer(event_buffer)
            # The kernel reports IN_Q_OVERFLOW with wd=-1. Other global events remain ignored.
            if wd != -1 or mask & InotifyConstants.IN_Q_OVERFLOW
        ]

    # Non-synchronized methods.

    def _check_inotify_fd(self, timeout_ms: int | None = None) -> bool:
        """return true if we can read _inotify_fd without blocking"""
        if self._poller is not None:
            return any(fd == self._inotify_fd for fd, _ in self._poller.poll(timeout_ms))

        timeout_s = None if timeout_ms is None else timeout_ms / 1000.0
        result = select.select([self._inotify_fd, self._kill_r, self._flush_pipe.fileno()], [], [], timeout_s)
        return self._inotify_fd in result[0]

    def _read_event_buffer(self, event_buffer_size: int, timeout_ms: int | None = None) -> bytes:
        """
        Reads from inotify and returns what was read.
        If inotify got closed or if an errno.EBADF occurred during reading, None is returned.
        """
        event_buffer = b""
        while True:
            try:
                with self._lock:
                    if self._closed:
                        return b""

                    self._is_reading = True

                if self._check_inotify_fd(timeout_ms):
                    event_buffer = os.read(self._inotify_fd, event_buffer_size)

                with self._lock:
                    self._is_reading = False

                    if self._closed:
                        self._close_resources()
                        return b""
            except OSError as e:
                if e.errno == errno.EINTR:
                    continue

                if e.errno == errno.EBADF:
                    return b""

                raise
            break
        return event_buffer

    def _close_resources(self) -> None:
        os.close(self._inotify_fd)
        os.close(self._kill_r)
        os.close(self._kill_w)
        self._flush_pipe.close()

    def _add_callback(
        self,
        path: bytes,
        mask: Mask,
        callback: WatchCallback,
        id_: CallbackId,
        *,
        idempotent: bool = False,
    ) -> WatchDescriptor:
        """Adds a callback for the given path to monitor events specified by the
        mask. If a watch already exists for the given path, it is reused.
        If a callback with the given id_ already exists for this watch, it is overwritten and a warning is generated.

        :param path:
            Path to begin monitoring.
        :param mask:
            Event bit mask.
        :param callback:
            Function to be called when an event for this watch is fired
        :param id_:
            Some form of id usd to identify the callback (for example to remove it later on...).
            The id must be unique only within a given watch.
        """
        if self._error is not None:
            raise self._error
        watch = self._get_or_create_watch(path, mask)

        existing_callback = watch.callbacks.get(id_)
        if idempotent and existing_callback is callback:
            return watch.wd
        if existing_callback is not None:
            msg = f"Callback with id '{id_}' already exists for watch {watch.short_str()}, it will be overwritten."
            warnings.warn(msg, RuntimeWarning, stacklevel=3)
        watch.callbacks[id_] = callback
        return watch.wd

    def _get_or_create_watch(self, path: bytes, mask: Mask) -> Watch:
        """Creates a watch for the given path to monitor events specified by the
        mask.

        :param path:
            Path to monitor
        :param mask:
            Event bit mask.
        """
        # returns an existing watch descriptor, if one already exists for path:
        # IN_MASK_ADD adds mask to an existing watch in the same syscall, so a
        # later registration cannot narrow the events of an earlier one and
        # there is no window where the old bits are dropped.
        wd = inotify_add_watch(self._inotify_fd, path, Mask(InotifyConstants.IN_MASK_ADD | mask))
        if wd == -1:
            InotifyFD._raise_error()
        watch = self._watch_for_wd.get(wd)
        if watch is None:
            watch = Watch(wd, mask, path)
            self._watch_for_wd[wd] = watch
        elif watch.mask != mask:
            # Extra bits are harmless: each emitter filters events per its own
            # event_filter when queueing.
            watch.mask = Mask(watch.mask | mask)
        return watch

    def _remove_callback(self, wd: WatchDescriptor, id_: CallbackId) -> None:
        """Removes a callback for the given WatchDescriptor. If it was the last callback on
        the watch, the watch is removed. Otherwise, just the callback is removed
        from the watch.
        If no watch for the given WatchDescriptor exists or no callback with the given id_ for the watch exists, a
        warning is generated.

        :param wd:
            WatchDescriptor for which the callback will be removed.
        :param id_:
            Some form of id usd to identify the callback.
        """
        watch = self._watch_for_wd.get(wd)
        if watch is None:
            msg = "Trying to remove callback from a watch that does not exist. WatchDescriptor: %s, callback id: '%s'."
            logger.debug(msg, wd, id_)
            return

        if watch.callbacks.pop(id_, None) is None:
            msg = (
                f"Callback with id '{id_}' does not exist for watch {watch.short_str()}"
                ", and therefore cannot be removed."
            )
            warnings.warn(msg, RuntimeWarning, stacklevel=3)

        if not watch.is_used:
            delete_callbacks = self._remove_watch(watch.wd)
            if inotify_rm_watch(self._inotify_fd, watch.wd) == -1:
                InotifyFD._raise_error(ignore_invalid_argument=True)  # ignore if a watch doesn't exist anymore
            assert not delete_callbacks, f"delete_callbacks should be empty, but was: {delete_callbacks}"

    def _remove_watch(self, wd: WatchDescriptor) -> Sequence[WatchCallback]:
        """Notifies all necessary objects of deleted watches and cleans up book-keeping.
        This does NOT call inotify_rm_watch."""
        watch = self._watch_for_wd.pop(wd, None)
        return list(watch.callbacks.values()) if watch is not None else []

    @staticmethod
    def _raise_error(*, ignore_invalid_argument: bool = False) -> None:
        """Raises errors for inotify failures."""
        err = ctypes.get_errno()

        if err == errno.ENOSPC:
            raise OSError(errno.ENOSPC, "inotify watch limit reached")

        if err == errno.EMFILE:
            raise OSError(errno.EMFILE, "inotify instance limit reached")

        if ignore_invalid_argument and err == errno.EINVAL:
            return  # ignore

        raise OSError(err, os.strerror(err))

    @staticmethod
    def _parse_event_buffer(event_buffer: bytes) -> Generator[tuple[WatchDescriptor, Mask, int, bytes]]:
        """Parses an event buffer of ``inotify_event`` structs returned by
        inotify::

            struct inotify_event {
                __s32 wd;            /* watch descriptor */
                __u32 mask;          /* watch mask */
                __u32 cookie;        /* cookie to synchronize two events */
                __u32 len;           /* length (including nulls) of name */
                char  name[0];       /* stub for possible name */
            };

        The ``cookie`` member of this struct is used to pair two related
        events, for example, it pairs an IN_MOVED_FROM event with an
        IN_MOVED_TO event.
        """
        i = 0
        while i + 16 <= len(event_buffer):
            wd, mask, cookie, length = struct.unpack_from("iIII", event_buffer, i)
            name = event_buffer[i + 16 : i + 16 + length].rstrip(b"\0")
            i += 16 + length
            yield wd, mask, cookie, name


@dataclass(unsafe_hash=True, frozen=True)
class InotifyEvent:
    """Inotify event struct wrapper."""

    wd: WatchDescriptor
    """Watch descriptor"""
    mask: Mask
    """Event mask"""
    cookie: int
    """Event cookie"""
    name: bytes
    """Base name of the event source path. might be empty"""
    # src_path: bytes; We cannot set the src_path.
    # See 'Challenges With inotify' section in the description of inotify.py

    @property
    def is_modify(self) -> bool:
        return self.mask & InotifyConstants.IN_MODIFY > 0

    @property
    def is_close_write(self) -> bool:
        return self.mask & InotifyConstants.IN_CLOSE_WRITE > 0

    @property
    def is_close_nowrite(self) -> bool:
        return self.mask & InotifyConstants.IN_CLOSE_NOWRITE > 0

    @property
    def is_open(self) -> bool:
        return self.mask & InotifyConstants.IN_OPEN > 0

    @property
    def is_access(self) -> bool:
        return self.mask & InotifyConstants.IN_ACCESS > 0

    @property
    def is_delete(self) -> bool:
        return self.mask & InotifyConstants.IN_DELETE > 0

    @property
    def is_delete_self(self) -> bool:
        return self.mask & InotifyConstants.IN_DELETE_SELF > 0

    @property
    def is_create(self) -> bool:
        return self.mask & InotifyConstants.IN_CREATE > 0

    @property
    def is_moved_from(self) -> bool:
        return self.mask & InotifyConstants.IN_MOVED_FROM > 0

    @property
    def is_moved_to(self) -> bool:
        return self.mask & InotifyConstants.IN_MOVED_TO > 0

    @property
    def is_move(self) -> bool:
        return self.mask & InotifyConstants.IN_MOVE > 0

    @property
    def is_move_self(self) -> bool:
        return self.mask & InotifyConstants.IN_MOVE_SELF > 0

    @property
    def is_attrib(self) -> bool:
        return self.mask & InotifyConstants.IN_ATTRIB > 0

    @property
    def is_ignored(self) -> bool:
        return self.mask & InotifyConstants.IN_IGNORED > 0

    @property
    def is_queue_overflow(self) -> bool:
        return self.mask & InotifyConstants.IN_Q_OVERFLOW > 0

    @property
    def is_directory(self) -> bool:
        # It looks like the kernel does not provide this information for
        # IN_DELETE_SELF and IN_MOVE_SELF. In this case, assume it's a dir.
        # See also: https://github.com/seb-m/pyinotify/blob/2c7e8f8/python2/pyinotify.py#L897
        return self.is_delete_self or self.is_move_self or self.mask & InotifyConstants.IN_ISDIR > 0

    def __repr__(self) -> str:
        contents = ", ".join(
            [
                f"wd={self.wd}",
                f"mask={_get_mask_string(self.mask)}",
                f"cookie={self.cookie}",
                f"name={os.fsdecode(self.name)!r}",
            ]
        )
        return f"<{type(self).__name__}: {contents}>"
