from __future__ import annotations

import ctypes
import os
import os.path
import stat
import struct
import threading
from ctypes.wintypes import DWORD
from queue import Empty, Queue, SimpleQueue
from time import monotonic, sleep
from typing import TYPE_CHECKING
from unittest.mock import patch

import pytest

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
    FileMovedEvent,
    FileSystemEventHandler,
)
from watchdog.observers.api import ObservedWatch
from watchdog.utils import platform

from .shell import mkdir, mkdtemp, mv, rm

# make pytest aware this is windows only
if not platform.is_windows():
    pytest.skip("Windows only.", allow_module_level=True)

if TYPE_CHECKING:
    from typing import Any, Self

from watchdog.observers import winapi
from watchdog.observers.read_directory_changes import WindowsApiEmitter, WindowsApiObserver
from watchdog.observers.winapi import (
    FILE_ACTION_CREATED,
    FILE_ACTION_DELETED,
    FILE_ACTION_DELETED_SELF,
    FILE_ACTION_MODIFIED,
    FILE_ACTION_OVERFLOW,
    FILE_ACTION_RENAMED_NEW_NAME,
    FILE_ACTION_RENAMED_OLD_NAME,
    FILE_ATTRIBUTE_DIRECTORY,
    FILE_NOTIFY_CHANGE_DIR_NAME,
    FILE_NOTIFY_CHANGE_FILE_NAME,
    FILE_NOTIFY_CHANGE_LAST_ACCESS,
    FILE_NOTIFY_CHANGE_LAST_WRITE,
    FILE_NOTIFY_CHANGE_SIZE,
    WATCHDOG_FILE_NOTIFY_FLAGS,
    DirectoryChangeReader,
    WinAPINativeEvent,
    _drop_case_only_rename_deletions,
    _generate_observed_path_deleted_event,
    _get_directory_handle,
    _get_final_path_name,
    _is_observed_path_deleted,
    _parse_event_buffer,
    _parse_extended_event_buffer,
)

SLEEP_TIME = 2

# Path with non-ASCII
temp_dir = os.path.join(mkdtemp(), "Strange \N{SNOWMAN}")
os.makedirs(temp_dir)


def p(*args):
    """
    Convenience function to join the temporary directory path
    with the provided arguments.
    """
    return os.path.join(temp_dir, *args)


@pytest.fixture
def event_queue():
    return Queue()


@pytest.fixture
def emitter(event_queue):
    watch = ObservedWatch(temp_dir, recursive=True)
    em = WindowsApiEmitter(event_queue, watch, timeout=0.2)
    yield em
    em.stop()


def test___init__(event_queue, emitter):
    emitter.start()
    sleep(SLEEP_TIME)
    mkdir(p("fromdir"))

    sleep(SLEEP_TIME)
    mv(p("fromdir"), p("todir"))

    sleep(SLEEP_TIME)
    emitter.stop()
    sleep(SLEEP_TIME)  # time for background thread to exit

    # What we need here for the tests to pass is a collection type
    # that is:
    #   * unordered
    #   * non-unique
    # A multiset! Python's collections.Counter class seems appropriate.
    expected = {
        DirCreatedEvent(p("fromdir")),
        DirMovedEvent(p("fromdir"), p("todir")),
    }

    got = set()

    while True:
        try:
            event, _ = event_queue.get_nowait()
        except Empty:
            break
        else:
            if event.event_type == "modified" or event == DirAttribEvent(p("todir")):
                # On Windows can get one or two modified events.  Ignore
                # them to make test more deterministic.
                # Windows can emit an extra metadata change for the rename target.
                continue
            got.add(event)

    assert expected == got


def test_windows_api_emitter_attrib_event(event_queue, emitter):
    file_path = p("attr_file.txt")
    with open(file_path, "w") as f:
        f.write("initial")

    emitter.start()
    sleep(SLEEP_TIME)

    os.chmod(file_path, stat.S_IREAD)
    sleep(SLEEP_TIME)

    emitter.stop()
    sleep(SLEEP_TIME)

    os.chmod(file_path, stat.S_IWRITE)

    got = []
    while True:
        try:
            event, _ = event_queue.get_nowait()
        except Empty:
            break
        else:
            got.append(event)

    assert any(isinstance(ev, FileAttribEvent) and ev.src_path == file_path for ev in got)


def test_root_deleted(event_queue, emitter):
    r"""Test the event got when removing the watched folder.
    The regression to prevent is:

        Exception in thread Thread-1:
        Traceback (most recent call last):
        File "watchdog\observers\winapi.py", line 333, in read_directory_changes
            ctypes.byref(nbytes), None, None)
        File "watchdog\observers\winapi.py", line 105, in _errcheck_bool
            raise ctypes.WinError()
        PermissionError: [WinError 5] Access refused.

        During handling of the above exception, another exception occurred:

        Traceback (most recent call last):
        File "C:\Python37-32\lib\threading.py", line 926, in _bootstrap_inner
            self.run()
        File "watchdog\observers\api.py", line 145, in run
            self.queue_events(self.timeout)
        File "watchdog\observers\read_directory_changes.py", line 76, in queue_events
            winapi_events = self._read_events()
        File "watchdog\observers\read_directory_changes.py", line 73, in _read_events
            return read_events(self._whandle, self.watch.path, recursive=self.watch.is_recursive)
        File "watchdog\observers\winapi.py", line 387, in read_events
            buf, nbytes = read_directory_changes(handle, path, recursive=recursive)
        File "watchdog\observers\winapi.py", line 340, in read_directory_changes
            return _generate_observed_path_deleted_event()
        File "watchdog\observers\winapi.py", line 298, in _generate_observed_path_deleted_event
            event = FileNotifyInformation(0, FILE_ACTION_DELETED_SELF, len(path), path.value)
        TypeError: expected bytes, str found
    """

    emitter.start()
    sleep(SLEEP_TIME)

    # This should not fail
    rm(p(), recursive=True)
    sleep(SLEEP_TIME)

    # The emitter is automatically stopped, with no error
    assert not emitter.should_keep_running()


def test_queue_events_locks_reader_access():
    """Regression test for #1170.

    on_thread_stop() clears _reader while holding self._lock, so queue_events()
    must read _reader under the same lock. Otherwise a concurrent stop could
    leave queue_events() processing events from a reader that is being stopped.
    """

    emitter = WindowsApiEmitter(Queue(), ObservedWatch(temp_dir, recursive=True), timeout=0.05)

    class DummyReader:
        def get_events(self, timeout: float) -> list:
            return []

        def stop(self) -> None:
            pass

    emitter._reader = DummyReader()  # noqa: SLF001

    locked = threading.Event()

    class TrackingLock:
        def __init__(self) -> None:
            self._lock = threading.RLock()

        def __enter__(self) -> Self:
            locked.set()
            self._lock.acquire()
            return self

        def __exit__(self, *exc_info: object) -> None:
            self._lock.release()

    emitter._lock = TrackingLock()  # noqa: SLF001

    emitter.queue_events(0)

    assert locked.is_set()


@pytest.mark.parametrize("extended", [False, True])
def test_read_directory_changes_overflow(monkeypatch, extended):
    """ReadDirectoryChangesW() and ReadDirectoryChangesExW() both signal a buffer
    overflow by succeeding while leaving the bytes-returned out-param at zero
    (see #1019). Left unhandled, that reads as "zero events", so file system
    changes get lost silently. _run_inner() must recognize this and synthesize an
    overflow event in the record layout the reader is actually reading.
    """

    def fake_read_directory_changes(*args, **kwargs):
        # Simulate a successful call that reports zero bytes returned: the
        # real signature writes into nbytes via an out-param, so simply not
        # touching it (it starts at zero) reproduces the overflow condition.
        return True

    monkeypatch.setattr(winapi, "ReadDirectoryChangesW", fake_read_directory_changes)
    monkeypatch.setattr(winapi, "ReadDirectoryChangesExW", fake_read_directory_changes)

    reader = DirectoryChangeReader(temp_dir, recursive=False)
    reader._extended = extended  # noqa: SLF001
    event_buffer = ctypes.create_string_buffer(1024)
    nbytes = DWORD()

    reader._run_inner(1, event_buffer, nbytes)  # noqa: SLF001

    events = reader.get_events(0)
    assert len(events) == 1
    assert events[0].is_overflow
    assert events[0].src_path == "."


def test_get_events_returns_while_buffers_keep_arriving():
    """get_events() returns within its timeout while buffers keep arriving (#1469).

    Restarting the wait after every buffer kept get_events() from returning, so no
    event was dispatched while anything under the watch changed more often than once
    per timeout.
    """
    reader = DirectoryChangeReader(temp_dir, recursive=False)
    stop = threading.Event()

    # Queue the first buffer up front so the result does not depend on how soon
    # the feeder thread gets scheduled.
    reader._buf_queue.put((winapi._generate_overflow_event(), False))  # noqa: SLF001

    def feed():
        # One buffer every 20 ms for up to 3 s, well past the 0.2 s timeout.
        for _ in range(150):
            if stop.is_set():
                return
            reader._buf_queue.put((winapi._generate_overflow_event(), False))  # noqa: SLF001
            sleep(0.02)

    feeder = threading.Thread(target=feed, daemon=True)
    feeder.start()
    try:
        start = monotonic()
        events = reader.get_events(0.2)
        elapsed = monotonic() - start
    finally:
        stop.set()
        feeder.join()

    assert events
    assert all(event.is_overflow for event in events)
    assert elapsed < 1


def test_get_events_keeps_buffers_that_arrive_together_in_one_batch():
    """Buffers arriving close together stay in one batch even late in the timeout.

    Windows can report the two halves of a case-only rename in separate buffers;
    splitting them across batches leaves the extra deletion uncoalesced.
    """
    reader = DirectoryChangeReader(temp_dir, recursive=False)

    def feed():
        # The first buffer lands 0.4 s into the 0.5 s timeout, the second 0.25 s
        # later: past the call's timeout, but well within one from the first.
        sleep(0.4)
        reader._buf_queue.put((winapi._generate_overflow_event(), False))  # noqa: SLF001
        sleep(0.25)
        reader._buf_queue.put((winapi._generate_overflow_event(), False))  # noqa: SLF001

    feeder = threading.Thread(target=feed, daemon=True)
    feeder.start()
    try:
        events = reader.get_events(0.5)
    finally:
        feeder.join()

    assert len(events) == 2


def test_drop_case_only_rename_deletions():
    """A case-only rename is reported with an extra deletion of the old name."""
    events = [
        WinAPINativeEvent(FILE_ACTION_DELETED, "file"),
        WinAPINativeEvent(FILE_ACTION_RENAMED_OLD_NAME, "file"),
        WinAPINativeEvent(FILE_ACTION_RENAMED_NEW_NAME, "FILE"),
    ]

    assert _drop_case_only_rename_deletions(events) == events[1:]


@pytest.mark.parametrize(
    "events",
    [
        # A deletion is only spurious when the very next record renames that same
        # path, so a path deleted, recreated and only then renamed is left alone.
        [
            WinAPINativeEvent(FILE_ACTION_DELETED, "file"),
            WinAPINativeEvent(FILE_ACTION_CREATED, "file"),
            WinAPINativeEvent(FILE_ACTION_RENAMED_OLD_NAME, "file"),
            WinAPINativeEvent(FILE_ACTION_RENAMED_NEW_NAME, "other"),
        ],
        # A deletion followed by the rename of a different path.
        [
            WinAPINativeEvent(FILE_ACTION_DELETED, "file"),
            WinAPINativeEvent(FILE_ACTION_RENAMED_OLD_NAME, "other"),
            WinAPINativeEvent(FILE_ACTION_RENAMED_NEW_NAME, "OTHER"),
        ],
        # A deletion closing the batch, which is how a plain deletion is reported.
        [WinAPINativeEvent(FILE_ACTION_DELETED, "file")],
    ],
)
def test_drop_case_only_rename_deletions_keeps_real_deletions(events):
    assert _drop_case_only_rename_deletions(events) == events


@pytest.mark.parametrize(
    "file_name",
    [
        "plain.txt",
        # U+FEFF is a legal file name character that "utf-16" eats as a byte-order
        # mark, silently reporting the event against a different, possibly existing,
        # file. U+FFFE flips the byte order the rest of the name is decoded with.
        "\ufeffhello.txt",
        "\ufffehello.txt",
    ],
)
def test_parse_event_buffer_reads_the_whole_file_name(file_name):
    """ReadDirectoryChangesW writes UTF-16LE without a byte-order mark."""
    name = file_name.encode("utf-16-le")
    buffer = struct.pack("<III", 0, FILE_ACTION_CREATED, len(name)) + name

    assert _parse_event_buffer(buffer) == [(FILE_ACTION_CREATED, file_name)]


def test_on_thread_stop_is_idempotent():
    """A second ``on_thread_stop()`` must not stop the reader again.

    ``BaseThread.stop()`` calls ``on_thread_stop()`` unconditionally, and an
    emitter is routinely stopped more than once: ``unschedule_all()`` stops
    every emitter, and the caller may still hold a reference of its own.
    See #1132.

    This builds its own directory instead of using the ``emitter`` fixture,
    because ``test_root_deleted`` removes ``temp_dir``.
    """
    watched = os.path.join(mkdtemp(), "idempotent")
    os.makedirs(watched)
    emitter = WindowsApiEmitter(Queue(), ObservedWatch(watched, recursive=True), timeout=0.2)
    emitter.start()
    sleep(SLEEP_TIME)

    calls = []
    real_stop = DirectoryChangeReader.stop

    def counting_stop(self, *args, **kwargs):
        calls.append(self)
        return real_stop(self, *args, **kwargs)

    try:
        with patch.object(DirectoryChangeReader, "stop", counting_stop):
            emitter.on_thread_stop()
            assert emitter._reader is None  # noqa: SLF001
            assert len(calls) == 1

            emitter.on_thread_stop()
            assert len(calls) == 1
    finally:
        emitter.stop()
        sleep(SLEEP_TIME)  # time for background thread to exit


def test_rename_split_across_two_batches_keeps_the_source_path(event_queue, emitter):
    """A rename keeps its source path when its two halves arrive in different batches.

    ``DirectoryChangeReader`` queues one buffer per ``ReadDirectoryChangesW()``
    completion and ``get_events()`` returns whatever has arrived, so the
    ``FILE_ACTION_RENAMED_OLD_NAME`` and ``FILE_ACTION_RENAMED_NEW_NAME`` records for
    one rename are not guaranteed to reach a single ``queue_events()`` call. Pairing
    state scoped to the call turned the second half into a move event whose
    ``src_path`` was the empty string.
    """

    class SplitReader:
        def __init__(self):
            self.batches = [
                [WinAPINativeEvent(FILE_ACTION_RENAMED_OLD_NAME, "old_name")],
                [WinAPINativeEvent(FILE_ACTION_RENAMED_NEW_NAME, "new_name")],
            ]

        def get_events(self, timeout):
            return self.batches.pop(0) if self.batches else []

        def stop(self):
            pass

    emitter._reader = SplitReader()  # noqa: SLF001

    emitter.queue_events(emitter.timeout)
    assert event_queue.empty()

    emitter.queue_events(emitter.timeout)
    event, _ = event_queue.get_nowait()

    assert event == FileMovedEvent(p("old_name"), p("new_name"))


@pytest.mark.parametrize("is_file", [False, True])
def test_overflow_reports_events_lost(is_file):
    """A ``ReadDirectoryChangesW`` buffer overflow is reported to the watch as lost events.

    This builds its own directory instead of using the ``emitter`` fixture,
    because ``test_root_deleted`` removes ``temp_dir``.
    """
    watched = mkdtemp()
    if is_file:
        watched = os.path.join(watched, "file.txt")
        with open(watched, "w"):
            pass
    watch = ObservedWatch(watched, recursive=False)
    event_queue = Queue()
    emitter = WindowsApiEmitter(event_queue, watch, timeout=0.2)

    class OverflowReader:
        def __init__(self):
            self.batches = [[WinAPINativeEvent(FILE_ACTION_OVERFLOW, ".")]]

        def get_events(self, timeout):
            return self.batches.pop(0) if self.batches else []

        def stop(self):
            pass

    emitter._reader = OverflowReader()  # noqa: SLF001

    emitter.queue_events(0)

    assert event_queue.qsize() == 1
    event, _ = event_queue.get_nowait()
    expected_path = watch.resolved_path if is_file else watched
    assert event == EventsLostEvent(expected_path, is_directory=not is_file)


@pytest.mark.parametrize(
    ("last_change_time", "last_mod_time", "expected_attrib"),
    [
        (200, 100, True),
        (100, 100, False),
        (50, 100, False),
    ],
)
def test_parse_extended_event_buffer_modified(last_change_time, last_mod_time, expected_attrib):
    name = "test.txt".encode("utf-16-le")
    buffer = (
        struct.pack(
            "<IIqqqqqqIIqqI",
            0,
            FILE_ACTION_MODIFIED,
            0,
            last_mod_time,
            last_change_time,
            0,
            0,
            0,
            0,
            0,
            0,
            0,
            len(name),
        )
        + name
    )
    events = _parse_extended_event_buffer(buffer)
    assert events == [WinAPINativeEvent(FILE_ACTION_MODIFIED, "test.txt", is_attrib=expected_attrib, is_directory=None)]


def test_winapi_native_event_is_attrib():
    attrib_event = WinAPINativeEvent(FILE_ACTION_MODIFIED, "test.txt", is_attrib=True)
    assert attrib_event.is_attrib
    assert not attrib_event.is_modified

    modified_event = WinAPINativeEvent(FILE_ACTION_MODIFIED, "test.txt", is_attrib=False)
    assert not modified_event.is_attrib
    assert modified_event.is_modified


# Name and content changes, without the access-time flag that reports reads.
_CONTENT_NOTIFY_FILTER = (
    FILE_NOTIFY_CHANGE_FILE_NAME | FILE_NOTIFY_CHANGE_DIR_NAME | FILE_NOTIFY_CHANGE_SIZE | FILE_NOTIFY_CHANGE_LAST_WRITE
)


def _notify_filter_passed_to_reader(monkeypatch) -> list[int]:
    seen: list[int] = []

    def fake_read_directory_changes(*args, **kwargs):
        seen.append(args[4])
        return True

    monkeypatch.setattr(winapi, "ReadDirectoryChangesW", fake_read_directory_changes)
    monkeypatch.setattr(winapi, "ReadDirectoryChangesExW", fake_read_directory_changes)
    return seen


@pytest.mark.parametrize(
    "notify_filter",
    [
        WATCHDOG_FILE_NOTIFY_FLAGS,
        WATCHDOG_FILE_NOTIFY_FLAGS & ~FILE_NOTIFY_CHANGE_LAST_ACCESS,
        _CONTENT_NOTIFY_FILTER,
    ],
)
@pytest.mark.parametrize("extended", [False, True])
def test_read_directory_changes_honors_notify_filter(monkeypatch, notify_filter, extended):
    """The mask given to the reader is the dwNotifyFilter of both read calls."""
    seen = _notify_filter_passed_to_reader(monkeypatch)

    reader = DirectoryChangeReader(temp_dir, recursive=False, notify_filter=notify_filter)
    reader._extended = extended  # noqa: SLF001
    reader._run_inner(1, ctypes.create_string_buffer(64), DWORD())  # noqa: SLF001

    assert seen == [notify_filter]


def test_directory_change_reader_defaults_to_watchdog_file_notify_flags(monkeypatch):
    """Omitting notify_filter keeps the historical mask, including last access."""
    seen = _notify_filter_passed_to_reader(monkeypatch)

    reader = DirectoryChangeReader(temp_dir, recursive=False)
    reader._extended = False  # noqa: SLF001
    reader._run_inner(1, ctypes.create_string_buffer(64), DWORD())  # noqa: SLF001

    assert WATCHDOG_FILE_NOTIFY_FLAGS & FILE_NOTIFY_CHANGE_LAST_ACCESS
    assert seen == [WATCHDOG_FILE_NOTIFY_FLAGS]


def test_extended_fallback_keeps_the_notify_filter(monkeypatch):
    """A fallback from ReadDirectoryChangesExW uses the same mask."""
    seen: list[int] = []
    notify_filter = WATCHDOG_FILE_NOTIFY_FLAGS & ~FILE_NOTIFY_CHANGE_LAST_ACCESS

    def fake_read_directory_changes_ex(*args, **kwargs):
        seen.append(args[4])
        error = OSError("extended notifications are not supported")
        error.winerror = winapi.ERROR_INVALID_FUNCTION
        raise error

    def fake_read_directory_changes(*args, **kwargs):
        seen.append(args[4])
        return True

    monkeypatch.setattr(winapi, "ReadDirectoryChangesExW", fake_read_directory_changes_ex)
    monkeypatch.setattr(winapi, "ReadDirectoryChangesW", fake_read_directory_changes)

    reader = DirectoryChangeReader(temp_dir, recursive=True, notify_filter=notify_filter)
    reader._extended = True  # noqa: SLF001
    reader._run_inner(1, ctypes.create_string_buffer(64), DWORD())  # noqa: SLF001

    assert seen == [notify_filter, notify_filter]
    assert reader._extended is False  # noqa: SLF001


def test_emitter_passes_notify_filter_to_reader(monkeypatch):
    captured = {}

    class FakeReader:
        def __init__(self, path, *, recursive, notify_filter=WATCHDOG_FILE_NOTIFY_FLAGS):
            captured["path"] = path
            captured["recursive"] = recursive
            captured["notify_filter"] = notify_filter

        def start(self):
            pass

    monkeypatch.setattr("watchdog.observers.read_directory_changes.DirectoryChangeReader", FakeReader)
    emitter = WindowsApiEmitter(
        Queue(),
        ObservedWatch(temp_dir, recursive=True),
        timeout=0.2,
        notify_filter=_CONTENT_NOTIFY_FILTER,
    )

    emitter.on_thread_start()

    assert captured == {"path": temp_dir, "recursive": True, "notify_filter": _CONTENT_NOTIFY_FILTER}


def test_observer_forwards_notify_filter_to_emitters():
    """Every watch created by the observer uses the mask given at construction."""
    notify_filter = WATCHDOG_FILE_NOTIFY_FLAGS & ~FILE_NOTIFY_CHANGE_LAST_ACCESS
    observer = WindowsApiObserver(notify_filter=notify_filter)
    watch = observer.schedule(FileSystemEventHandler(), temp_dir, recursive=True)

    emitter = next(iter(observer.emitters))
    assert emitter.watch == watch
    assert emitter.notify_filter == notify_filter


def test_observer_defaults_to_watchdog_file_notify_flags():
    observer = WindowsApiObserver()
    observer.schedule(FileSystemEventHandler(), temp_dir)

    assert next(iter(observer.emitters)).notify_filter == WATCHDOG_FILE_NOTIFY_FLAGS


def _construct_with_notify_filter(factory: str, notify_filter: int):
    if factory == "reader":
        DirectoryChangeReader(temp_dir, recursive=False, notify_filter=notify_filter)
    elif factory == "emitter":
        WindowsApiEmitter(Queue(), ObservedWatch(temp_dir, recursive=False), notify_filter=notify_filter)
    else:
        WindowsApiObserver(notify_filter=notify_filter)


@pytest.mark.parametrize(
    ("notify_filter", "error_type"),
    [
        (True, TypeError),
        (False, TypeError),
        (None, TypeError),
        ("1", TypeError),
        (1.5, TypeError),
        (0, ValueError),
        (-1, ValueError),
        (0x200, ValueError),
        (FILE_NOTIFY_CHANGE_FILE_NAME | 0x200, ValueError),
    ],
)
@pytest.mark.parametrize("factory", ["reader", "emitter", "observer"])
def test_notify_filter_rejects_unusable_values(notify_filter, error_type, factory):
    with pytest.raises(error_type, match="notify_filter"):
        _construct_with_notify_filter(factory, notify_filter)


def test_generate_observed_path_deleted_event():
    buf_extended = _generate_observed_path_deleted_event(extended=True)
    events_extended = _parse_extended_event_buffer(buf_extended)
    assert events_extended == [WinAPINativeEvent(FILE_ACTION_DELETED_SELF, ".", is_attrib=False, is_directory=None)]

    buf_standard = _generate_observed_path_deleted_event(extended=False)
    events_standard = _parse_event_buffer(buf_standard)
    assert events_standard == [(FILE_ACTION_DELETED_SELF, ".")]


def test_directory_change_reader_is_a_daemon_thread():
    """The reader must not keep the interpreter alive.

    ``BaseThread.start()`` runs ``on_thread_start()`` before the observer
    thread exists, so the reader is created on the caller's thread and
    inherits its ``daemon`` flag. Started from the main thread it used to be
    non-daemon, which blocked interpreter exit even after every test finished.
    See #1470.
    """
    watched = os.path.join(mkdtemp(), "daemon")
    os.makedirs(watched)
    reader = DirectoryChangeReader(watched, recursive=False)
    reader.start()
    try:
        assert reader._reader_thread is not None  # noqa: SLF001
        assert reader._reader_thread.daemon  # noqa: SLF001
    finally:
        reader.stop()


def _pack_notify_record(
    action: int,
    filename: str,
    *,
    extended: bool,
    has_next: bool,
    attrib: bool = False,
    file_attributes: int = 0,
) -> bytes:
    """Pack one 4-byte-aligned standard or extended notification record."""
    name_bytes = filename.encode("utf-16-le")
    header_struct = winapi._FNEI_HEADER if extended else winapi._FNI_HEADER  # noqa: SLF001
    unpadded = header_struct.size + len(name_bytes)
    # ReadDirectoryChangesW aligns every entry to a 4-byte DWORD boundary.
    padded = (unpadded + 3) & ~3
    next_offset = padded if has_next else 0
    if extended:
        header = header_struct.pack(
            next_offset, action, 0, 100, 200 if attrib else 100, 0, 0, 0, file_attributes, 0, 0, 0, len(name_bytes)
        )
    else:
        header = header_struct.pack(next_offset, action, len(name_bytes))
    return header + name_bytes + (b"\x00" * (padded - unpadded))


def test_parse_buffers() -> None:
    """Verify offset-based multi-record parsing, layout parity, and truncated-header bounds."""
    assert winapi._FNI_HEADER.size == winapi.FileNotifyInformation.FileName.offset  # noqa: SLF001
    assert winapi._FNEI_HEADER.size == winapi.FileNotifyExtendedInformation.FileName.offset  # noqa: SLF001
    assert _parse_event_buffer(b"") == []
    assert _parse_extended_event_buffer(b"") == []

    standard_buf = _pack_notify_record(
        FILE_ACTION_CREATED, "a.txt", extended=False, has_next=True
    ) + _pack_notify_record(FILE_ACTION_MODIFIED, "\ufeffbom.txt", extended=False, has_next=False)
    assert _parse_event_buffer(standard_buf) == [
        (FILE_ACTION_CREATED, "a.txt"),
        (FILE_ACTION_MODIFIED, "\ufeffbom.txt"),
    ]

    extended_buf = (
        _pack_notify_record(
            FILE_ACTION_MODIFIED, "meta.txt", extended=True, has_next=True, attrib=True, file_attributes=0x20
        )
        + _pack_notify_record(
            FILE_ACTION_DELETED,
            "old_dir",
            extended=True,
            has_next=True,
            attrib=False,
            file_attributes=FILE_ATTRIBUTE_DIRECTORY,
        )
        + _pack_notify_record(
            FILE_ACTION_CREATED, "unknown.txt", extended=True, has_next=False, attrib=False, file_attributes=0
        )
    )
    assert _parse_extended_event_buffer(extended_buf) == [
        WinAPINativeEvent(FILE_ACTION_MODIFIED, "meta.txt", is_attrib=True, is_directory=False),
        WinAPINativeEvent(FILE_ACTION_DELETED, "old_dir", is_attrib=False, is_directory=True),
        WinAPINativeEvent(FILE_ACTION_CREATED, "unknown.txt", is_attrib=False, is_directory=None),
    ]

    # Truncated headers must fail predictably with struct.error.
    with pytest.raises(struct.error):
        _parse_event_buffer(b"\x00\x00\x00\x00")
    with pytest.raises(struct.error):
        _parse_extended_event_buffer(b"\x00\x00\x00\x00")


def test_event_slots() -> None:
    """Verify ``WinAPINativeEvent`` uses ``__slots__`` while preserving value hashing."""
    event = WinAPINativeEvent(FILE_ACTION_CREATED, "example.txt")
    assert hasattr(WinAPINativeEvent, "__slots__")
    assert not hasattr(event, "__dict__")
    assert hash(event) == hash(WinAPINativeEvent(FILE_ACTION_CREATED, "example.txt"))
    with pytest.raises(AttributeError):
        event.extra_attr = True  # type: ignore[attr-defined]


def test_reader_queue() -> None:
    """Verify ``DirectoryChangeReader._buf_queue`` uses ``SimpleQueue`` and drains batches."""
    reader = DirectoryChangeReader(temp_dir, recursive=False)
    assert isinstance(reader._buf_queue, SimpleQueue)  # noqa: SLF001
    assert reader.get_events(0) == []

    reader._buf_queue.put((_pack_notify_record(FILE_ACTION_CREATED, "one.txt", extended=False, has_next=False), False))  # noqa: SLF001
    reader._buf_queue.put(  # noqa: SLF001
        (_pack_notify_record(FILE_ACTION_MODIFIED, "two.txt", extended=True, has_next=False, attrib=True), True)
    )
    assert reader.get_events(0) == [
        WinAPINativeEvent(FILE_ACTION_CREATED, "one.txt", is_attrib=False, is_directory=None),
        WinAPINativeEvent(FILE_ACTION_MODIFIED, "two.txt", is_attrib=True, is_directory=None),
    ]


def test_emitter_isdir_attrs() -> None:
    """Verify ``WindowsApiEmitter`` uses ``is_directory`` without ``os.path.isdir()`` syscalls (#92, #1153)."""
    watched = mkdtemp()
    existing_dir = os.path.join(watched, "fallback_dir")
    os.makedirs(existing_dir)
    watch = ObservedWatch(watched, recursive=False)
    event_queue: Queue = Queue()
    emitter = WindowsApiEmitter(event_queue, watch, timeout=0.1)

    class StubReader:
        def __init__(self, batches: list[list[WinAPINativeEvent]]) -> None:
            self.batches = batches

        def get_events(self, timeout: float) -> list[WinAPINativeEvent]:
            return self.batches.pop(0) if self.batches else []

        def stop(self) -> None:
            pass

    # Batch 1: FileAttributes known -> must not call os.path.isdir() at all.
    known_batch = [
        WinAPINativeEvent(FILE_ACTION_CREATED, "new_dir", is_directory=True),
        WinAPINativeEvent(FILE_ACTION_CREATED, "new_file.txt", is_directory=False),
        WinAPINativeEvent(FILE_ACTION_MODIFIED, "new_dir", is_attrib=False, is_directory=True),
        WinAPINativeEvent(FILE_ACTION_MODIFIED, "new_dir", is_attrib=True, is_directory=True),
        WinAPINativeEvent(FILE_ACTION_RENAMED_OLD_NAME, "old_d", is_directory=True),
        WinAPINativeEvent(FILE_ACTION_RENAMED_NEW_NAME, "ren_d", is_directory=True),
        WinAPINativeEvent(FILE_ACTION_DELETED, "gone_dir", is_directory=True),
        WinAPINativeEvent(FILE_ACTION_DELETED, "gone_file.txt", is_directory=False),
    ]
    # Batch 2: Legacy ReadDirectoryChangesW fallback (is_directory=None).
    fallback_batch = [
        WinAPINativeEvent(FILE_ACTION_CREATED, "fallback_dir", is_directory=None),
        WinAPINativeEvent(FILE_ACTION_DELETED, "unknown_gone", is_directory=None),
    ]
    emitter._reader = StubReader([known_batch, fallback_batch])  # noqa: SLF001

    with patch("os.path.isdir", side_effect=AssertionError("os.path.isdir should not be called")):
        emitter.queue_events(0)

    emitter.queue_events(0)

    emitted = []
    while not event_queue.empty():
        emitted.append(event_queue.get_nowait()[0])

    assert emitted == [
        DirCreatedEvent(os.path.join(watched, "new_dir")),
        FileCreatedEvent(os.path.join(watched, "new_file.txt")),
        DirModifiedEvent(os.path.join(watched, "new_dir")),
        DirAttribEvent(os.path.join(watched, "new_dir")),
        DirMovedEvent(os.path.join(watched, "old_d"), os.path.join(watched, "ren_d")),
        DirDeletedEvent(os.path.join(watched, "gone_dir")),
        FileDeletedEvent(os.path.join(watched, "gone_file.txt")),
        DirCreatedEvent(existing_dir),
        FileDeletedEvent(os.path.join(watched, "unknown_gone")),
    ]


def test_path_deleted_live() -> None:
    """Verify ``_is_observed_path_deleted`` on existing, deleted, renamed, and replaced dirs (#1154)."""
    base = mkdtemp()
    watched = os.path.join(base, "watched")
    os.mkdir(watched)
    handle = _get_directory_handle(watched)
    try:
        initial_nt = _get_final_path_name(handle)
        assert not _is_observed_path_deleted(handle, initial_nt)
        os.rmdir(watched)
        assert _is_observed_path_deleted(handle, initial_nt)
    finally:
        winapi._close_directory_handle(handle)  # noqa: SLF001

    # Atomic replace: moving watched away and creating a fresh dir at the same path
    # still marks the old handle as deleted/moved rather than silently watching the moved dir.
    replaced = os.path.join(base, "replaced")
    backup = os.path.join(base, "replaced_bak")
    os.mkdir(replaced)
    handle2 = _get_directory_handle(replaced)
    try:
        initial_nt2 = _get_final_path_name(handle2)
        os.rename(replaced, backup)
        os.mkdir(replaced)
        assert _is_observed_path_deleted(handle2, initial_nt2)
    finally:
        winapi._close_directory_handle(handle2)  # noqa: SLF001


def test_path_deleted_errors() -> None:
    """Verify ``_is_observed_path_deleted`` error handling and long-path buffer retry."""
    with patch("watchdog.observers.winapi._get_final_path_name", side_effect=ctypes.WinError(2)):
        assert _is_observed_path_deleted(ctypes.c_void_p(), r"\Device\HarddiskVolume1\dir")
    # ERROR_NETNAME_DELETED (64) is a network/SMB disconnect, not a confirmed deletion.
    with patch("watchdog.observers.winapi._get_final_path_name", side_effect=ctypes.WinError(64)):
        assert not _is_observed_path_deleted(ctypes.c_void_p(), r"\Device\HarddiskVolume1\dir")

    # Verify _get_final_path_name() retries with a larger buffer when the path exceeds PATH_BUFFER_SIZE.
    long_path = r"\Device\HarddiskVolume1" + (r"\segment" * 300)
    calls: list[int] = []

    def fake_final_path(handle: object, buff: ctypes.Array[ctypes.c_wchar], buf_size: int, flags: int) -> int:
        calls.append(buf_size)
        if buf_size <= len(long_path):
            return len(long_path) + 1
        buff.value = long_path
        return len(long_path)

    with patch("watchdog.observers.winapi.GetFinalPathNameByHandleW", side_effect=fake_final_path):
        assert _get_final_path_name(ctypes.c_void_p()) == long_path
    assert len(calls) == 2
    assert calls[1] > calls[0]


def test_run_inner_errors() -> None:
    """Verify ``_run_inner`` stop-race handling, real-error propagation, and root deletion."""
    watched = os.path.join(mkdtemp(), "watched")
    os.mkdir(watched)
    reader = DirectoryChangeReader(watched, recursive=True)
    reader._extended = False  # noqa: SLF001
    event_buffer = ctypes.create_string_buffer(1024)
    nbytes = DWORD()

    # WinError(0) is only suppressed when stop() has been requested.
    with (
        patch("watchdog.observers.winapi.ReadDirectoryChangesW", side_effect=ctypes.WinError(0)),
        pytest.raises(OSError, match="WinError 0"),
    ):
        reader._run_inner(ctypes.c_void_p(), event_buffer, nbytes)  # noqa: SLF001

    reader._should_stop = True  # noqa: SLF001
    with patch("watchdog.observers.winapi.ReadDirectoryChangesW", side_effect=ctypes.WinError(0)):
        reader._run_inner(ctypes.c_void_p(), event_buffer, nbytes)  # noqa: SLF001
    reader._should_stop = False  # noqa: SLF001

    handle = _get_directory_handle(watched)
    try:
        reader._observed_nt_path = _get_final_path_name(handle)  # noqa: SLF001
        with (
            patch("watchdog.observers.winapi.ReadDirectoryChangesW", side_effect=ctypes.WinError(5)),
            pytest.raises(OSError, match="WinError 5"),
        ):
            reader._run_inner(handle, event_buffer, nbytes)  # noqa: SLF001

        # Deleting the root directory causes _run_inner() to stop and emit FILE_ACTION_DELETED_SELF.
        os.rmdir(watched)
        with patch("watchdog.observers.winapi.ReadDirectoryChangesW", side_effect=ctypes.WinError(5)):
            reader._run_inner(handle, event_buffer, nbytes)  # noqa: SLF001
        assert reader._should_stop  # noqa: SLF001
        assert reader.get_events(0) == [WinAPINativeEvent(FILE_ACTION_DELETED_SELF, ".")]
    finally:
        winapi._close_directory_handle(handle)  # noqa: SLF001


class _FakeWinEvents:
    """In-memory Win32 manual-reset event handles backed by a Condition for overlapped reader tests."""

    def __init__(self) -> None:
        self._cond = threading.Condition()
        self._next_handle = 100
        self._states: dict[int, bool] = {}

    def create(self, *_args: Any) -> int:
        with self._cond:
            self._next_handle += 1
            self._states[self._next_handle] = False
            return self._next_handle

    def set(self, handle: int) -> bool:
        with self._cond:
            if handle in self._states:
                self._states[handle] = True
                self._cond.notify_all()
        return True

    def reset(self, handle: int) -> bool:
        with self._cond:
            if handle in self._states:
                self._states[handle] = False
        return True

    def wait_multiple(self, count: int, handles: Any, _wait_all: Any, _timeout_ms: int) -> int:
        handle_list = [handles[i] for i in range(count)]
        with self._cond:
            while True:
                # Match Win32 priority: return the lowest-indexed signalled handle first.
                for idx, handle in enumerate(handle_list):
                    if self._states.get(handle, False):
                        return winapi.WAIT_OBJECT_0 + idx
                self._cond.wait(timeout=0.05)

    def patch_winapi(self, monkeypatch: pytest.MonkeyPatch, **overrides: Any) -> None:
        defaults: dict[str, Any] = {
            "_get_directory_handle": lambda _path: 1,
            "_get_final_path_name": lambda _handle: r"\Device\HarddiskVolume1\fake",
            "_close_directory_handle": lambda _handle: None,
            "_cancel_handle_io": lambda _handle: None,
            "CreateEvent": self.create,
            "SetEvent": self.set,
            "ResetEvent": self.reset,
            "WaitForMultipleObjects": self.wait_multiple,
            "ReadDirectoryChangesExW": None,
        }
        defaults.update(overrides)
        for attr, replacement in defaults.items():
            monkeypatch.setattr(winapi, attr, replacement)


def test_flush_inflight(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify flush() waits for an in-flight overlapped read to queue and translate events."""
    in_flight_entered = threading.Event()
    release_read = threading.Event()
    read_released = False
    fake_events = _FakeWinEvents()

    # Build a synthetic FILE_NOTIFY_INFORMATION payload for FILE_ACTION_ADDED "inflight.txt".
    name_bytes = "inflight.txt".encode("utf-16-le")
    header = winapi.FileNotifyInformation(0, FILE_ACTION_CREATED, len(name_bytes), b"")
    offset = winapi.FileNotifyInformation.FileName.offset
    raw_buf = ctypes.create_string_buffer(offset + len(name_bytes))
    ctypes.memmove(raw_buf, ctypes.addressof(header), offset)
    ctypes.memmove(ctypes.addressof(raw_buf) + offset, name_bytes, len(name_bytes))
    payload = raw_buf.raw

    issued_count = 0

    def fake_read_directory_changes(
        _handle: Any,
        event_buffer: Any,
        _buffer_len: Any,
        _recursive: Any,
        _notify_filter: Any,
        _nbytes: Any,
        ov_ptr: Any,
        _completion_routine: Any,
    ) -> bool:
        nonlocal issued_count
        issued_count += 1
        if issued_count == 1:
            ctypes.memmove(event_buffer, payload, len(payload))
            # Signal read completion so the reader enters GetOverlappedResult for this buffer.
            fake_events.set(ov_ptr._obj.hEvent)  # noqa: SLF001
        return True

    def fake_get_overlapped_result(_handle: Any, _ov_ptr: Any, transferred_ptr: Any, wait: Any) -> bool:
        nonlocal read_released
        if not read_released:
            in_flight_entered.set()
            assert release_read.wait(timeout=5.0)
            read_released = True
            transferred_ptr._obj.value = len(payload)  # noqa: SLF001
            return True
        # Subsequent non-blocking checks report ERROR_IO_INCOMPLETE; shutdown wait reports aborted.
        err = OSError("aborted" if wait else "incomplete")
        err.winerror = winapi.ERROR_OPERATION_ABORTED if wait else winapi.ERROR_IO_INCOMPLETE
        raise err

    fake_events.patch_winapi(
        monkeypatch,
        ReadDirectoryChangesW=fake_read_directory_changes,
        GetOverlappedResult=fake_get_overlapped_result,
    )

    event_queue: Queue[Any] = Queue()
    emitter = WindowsApiEmitter(event_queue, ObservedWatch(temp_dir, recursive=False), timeout=5.0)
    emitter.start()
    try:
        assert in_flight_entered.wait(timeout=2.0)

        # Request flush while the first OS read is still in flight; flush() must not overtake it.
        flusher = threading.Thread(target=emitter.flush, daemon=True)
        flusher.start()
        flusher.join(timeout=0.1)
        assert flusher.is_alive(), "flush() returned before the in-flight read completed"

        release_read.set()
        flusher.join(timeout=2.0)
        assert not flusher.is_alive(), "flush() did not complete after the in-flight read finished"

        # Immediately upon flush() returning, the translated event must already be queued.
        queued_event, _watch = event_queue.get_nowait()
        assert isinstance(queued_event, FileCreatedEvent)
        assert queued_event.src_path == os.path.join(temp_dir, "inflight.txt")
    finally:
        release_read.set()
        emitter.stop()
        emitter.join(timeout=2.0)

    # Verify stop() wakes pending markers on an unstarted reader and rejects later flushes.
    unstarted = DirectoryChangeReader(temp_dir, recursive=False)
    pending = threading.Event()
    assert unstarted.enqueue_flush(pending)
    unstarted.stop()
    assert pending.is_set()

    after_stop = threading.Event()
    assert not unstarted.enqueue_flush(after_stop)
    assert after_stop.is_set()


def test_flush() -> None:
    """Verify WindowsApiEmitter.flush() delivers buffered events without waiting for timeout."""
    watched = mkdtemp()
    event_queue: Queue[Any] = Queue()
    emitter = WindowsApiEmitter(event_queue, ObservedWatch(watched, recursive=False), timeout=5.0)
    # Calling flush() before start() must be a safe no-op.
    emitter.flush()
    emitter.start()
    try:
        # NTFS completes armed ReadDirectoryChanges* IRPs synchronously inside the
        # syscall (FsRtlNotifyFullReportChange), so a single flush() call after a
        # burst of file creations must deliver every event immediately without
        # waiting for the 5.0s batching timeout.
        for round_idx in range(5):
            expected = set()
            for file_idx in range(10):
                target = os.path.join(watched, f"flushed_{round_idx}_{file_idx}.txt")
                with open(target, "wb") as f:
                    f.write(b"ok")
                expected.add(target)

            start = monotonic()
            emitter.flush()
            assert monotonic() - start < 2.0

            seen = set()
            while True:
                try:
                    event, _watch = event_queue.get_nowait()
                except Empty:
                    break
                if isinstance(event, FileCreatedEvent):
                    seen.add(event.src_path)
            assert expected <= seen

        # Concurrent flush() and stop() must both finish cleanly without hanging.
        flusher = threading.Thread(target=emitter.flush, daemon=True)
        flusher.start()
        emitter.stop()
        flusher.join(timeout=2.0)
        assert not flusher.is_alive()
    finally:
        emitter.stop()
        emitter.join(timeout=2.0)
        rm(watched, recursive=True)

    # Calling flush() after stop() must also be a safe no-op.
    emitter.flush()


def test_flush_pending_and_init_fail(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify flush with genuinely pending reads (ERROR_IO_INCOMPLETE) and init handle cleanup."""
    # Part 1: CreateEvent failure on the 2nd handle must close both dir handle and 1st event handle.
    closed: list[int] = []
    create_calls = 0

    def failing_create_event(*_args: Any) -> int:
        nonlocal create_calls
        create_calls += 1
        if create_calls == 1:
            return 101
        raise OSError("CreateEvent failed")

    monkeypatch.setattr(winapi, "_get_directory_handle", lambda _path: 99)
    monkeypatch.setattr(winapi, "_close_directory_handle", lambda h: closed.append(h))
    monkeypatch.setattr(winapi, "CreateEvent", failing_create_event)

    failing_reader = DirectoryChangeReader(temp_dir, recursive=False)
    with pytest.raises(OSError, match="CreateEvent failed"):
        failing_reader._run()  # noqa: SLF001
    assert set(closed) == {99, 101}

    # Part 2: Concurrent flushes while overlapped read remains genuinely pending (ERROR_IO_INCOMPLETE)
    # must complete cleanly without cancelling the active watch.
    cancel_count = 0

    def fake_get_overlapped(_handle: Any, _ov: Any, _transferred: Any, wait: Any) -> bool:
        err = OSError("aborted" if wait else "incomplete")
        err.winerror = winapi.ERROR_OPERATION_ABORTED if wait else winapi.ERROR_IO_INCOMPLETE
        raise err

    def fake_cancel(_handle: Any) -> None:
        nonlocal cancel_count
        cancel_count += 1

    _FakeWinEvents().patch_winapi(
        monkeypatch,
        _cancel_handle_io=fake_cancel,
        ReadDirectoryChangesW=lambda *_args: True,
        GetOverlappedResult=fake_get_overlapped,
    )

    event_queue: Queue[Any] = Queue()
    emitter = WindowsApiEmitter(event_queue, ObservedWatch(temp_dir, recursive=False), timeout=5.0)
    emitter.start()
    try:
        flushers = [threading.Thread(target=emitter.flush, daemon=True) for _ in range(3)]
        for t in flushers:
            t.start()
        for t in flushers:
            t.join(timeout=2.0)
            assert not t.is_alive()
        # Active watch must not be cancelled during flush().
        assert cancel_count == 0
    finally:
        emitter.stop()
        emitter.join(timeout=2.0)


@pytest.mark.parametrize(("winerror", "recoverable"), [(2, False), (64, True)])
def test_reader_error_reaches_on_exception(
    monkeypatch: pytest.MonkeyPatch, winerror: int, *, recoverable: bool
) -> None:
    """An error ending the reader thread must be reported to the handler and stop the emitter."""
    error = ctypes.WinError(winerror)

    def fail(*_args: Any) -> None:
        raise error

    # ERROR_FILE_NOT_FOUND: the directory cannot be opened. ERROR_NETNAME_DELETED: a read fails later on.
    failing_call = "_get_directory_handle" if winerror == 2 else "ReadDirectoryChangesW"
    _FakeWinEvents().patch_winapi(monkeypatch, **{failing_call: fail})

    reported: list[tuple[Exception, bool]] = []
    called = threading.Event()

    class Handler(FileSystemEventHandler):
        def on_exception(self, _event: Any, exc: Exception, *, recoverable: bool, **_kwargs: Any) -> None:
            reported.append((exc, recoverable))
            called.set()

    observer = WindowsApiObserver(timeout=0.1)
    watch = observer.schedule(Handler(), temp_dir)
    (emitter,) = observer.emitters
    observer.start()
    try:
        assert called.wait(5)
        emitter.join(5)
        assert not emitter.is_alive()
        assert observer.exceptions == {watch: error}
    finally:
        observer.stop()
        observer.join(5)
    assert reported == [(error, recoverable)]


@pytest.mark.parametrize("flush", [False, True])
def test_get_events_returns_collected_events_before_reader_error(
    monkeypatch: pytest.MonkeyPatch, *, flush: bool
) -> None:
    """Events read before the failure must survive the teardown of the real reader thread."""
    fake_events = _FakeWinEvents()
    error = OSError("read failed")
    record = struct.pack("<III", 0, FILE_ACTION_CREATED, 2) + "a".encode("utf-16-le")
    reads = 0
    release = threading.Event()

    def read(_handle: Any, event_buffer: Any, *args: Any) -> bool:
        nonlocal reads
        reads += 1
        if reads > 1:
            assert release.wait(5)
            raise error
        ctypes.memmove(event_buffer, record, len(record))
        fake_events.set(args[4]._obj.hEvent)  # noqa: SLF001
        return True

    def get_result(_handle: Any, _ov_ptr: Any, transferred_ptr: Any, _wait: Any) -> bool:
        transferred_ptr._obj.value = len(record)  # noqa: SLF001
        return True

    fake_events.patch_winapi(monkeypatch, ReadDirectoryChangesW=read, GetOverlappedResult=get_result)
    reader = DirectoryChangeReader(temp_dir, recursive=False)
    reader._extended = False  # noqa: SLF001
    reader.start()
    done = threading.Event()
    try:
        if flush:
            assert reader.enqueue_flush(done)
        release.set()
        thread = reader._reader_thread  # noqa: SLF001
        assert thread is not None
        thread.join(5)
        assert not thread.is_alive()

        assert reader.get_events(0.1) == [WinAPINativeEvent(FILE_ACTION_CREATED, "a")]
        with pytest.raises(OSError, match="read failed"):
            reader.get_events(0.1)
        assert done.is_set() is flush
    finally:
        reader.stop()


def test_reader_error_during_stop_is_ignored(monkeypatch: pytest.MonkeyPatch) -> None:
    """A read failing because stop() is tearing the reader down is not an emitter error."""
    reader = DirectoryChangeReader(temp_dir, recursive=False)

    def read(*_args: Any) -> None:
        reader._should_stop = True  # noqa: SLF001  # stop() is called while the read is in flight
        msg = "handle closed"
        raise OSError(msg)

    _FakeWinEvents().patch_winapi(monkeypatch, ReadDirectoryChangesW=read)
    reader._extended = False  # noqa: SLF001
    reader._run_thread()  # noqa: SLF001

    # Nothing is left in the queue that would reach on_exception().
    assert reader.get_events(0.1) == []
    assert reader.get_events(0.1) == []
