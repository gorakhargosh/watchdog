from __future__ import annotations

import select

import pytest

# Check for kqueue itself, not the platform name: FreeBSD 15+ reports as
# Linux (it has inotify), but kqueue is still available there.
if not hasattr(select, "kqueue") or not hasattr(select, "KQ_NOTE_DELETE"):
    pytest.skip(
        "kqueue (with KQ_NOTE_* constants) is not supported on this platform/interpreter.", allow_module_level=True
    )

import errno
import os
import queue
import shutil
import threading
import time
from queue import Empty, Queue
from time import monotonic
from unittest.mock import patch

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
    FileSystemEventHandler,
)
from watchdog.observers.api import EventQueue, ObservedWatch
from watchdog.observers.kqueue import KqueueEmitter, KqueueObserver

pytestmark = pytest.mark.timeout(10)


@pytest.fixture
def make_emitter(tmp_path):
    emitters = []

    def make(*, recursive=True):
        event_queue = EventQueue()
        emitter = KqueueEmitter(event_queue, ObservedWatch(str(tmp_path), recursive=recursive), timeout=0.05)
        emitters.append(emitter)
        # Construction opens descriptors; control() installs them in the kernel.
        emitter.queue_events(0)
        assert event_queue.empty()
        return emitter, event_queue

    yield make

    for emitter in emitters:
        emitter.stop()
        if emitter.ident is not None:
            emitter.join(5)


def collect_events(emitter_or_queue, *expected, timeout=3):
    """Collect emitter or handler events within one absolute deadline."""
    emitter = emitter_or_queue if isinstance(emitter_or_queue, KqueueEmitter) else None
    event_queue = emitter._event_queue if emitter is not None else emitter_or_queue  # noqa: SLF001
    events = []
    deadline = monotonic() + timeout
    while (remaining := deadline - monotonic()) > 0:
        if emitter is None:
            try:
                events.append(event_queue.get(timeout=remaining))
            except Empty:
                break
        else:
            emitter.queue_events(min(0.05, remaining))
            while True:
                try:
                    event, watch = event_queue.get_nowait()
                except Empty:
                    break
                assert watch == emitter.watch
                events.append(event)
        if expected and set(expected).issubset(events):
            break
    assert set(expected).issubset(events), events
    return events


def test_idle_start_stop(make_emitter):
    emitter, event_queue = make_emitter()
    descriptors = emitter._descriptors  # noqa: SLF001
    fds = [descriptors.get(path).fd for path in descriptors.paths]
    assert collect_events(emitter, timeout=0.1) == []
    emitter.start()
    with patch("os.close", wraps=os.close) as close:
        emitter.stop()
        emitter.join(5)
    for fd in fds:
        close.assert_any_call(fd)
    assert not emitter.is_alive()
    assert emitter._kq.closed  # noqa: SLF001
    assert descriptors.paths == []
    assert descriptors.kevents == []
    assert event_queue.empty()


def test_kqueue_flush(tmp_path, make_emitter):
    """KqueueEmitter.flush() synchronously queues ready kevents and is safe after stop."""
    emitter, event_queue = make_emitter()
    emitter.start()
    try:
        target = tmp_path / "flushed.txt"
        target.write_text("hello")
        emitter.flush()
        queued = []
        while True:
            try:
                ev, _ = event_queue.get_nowait()
            except Empty:
                break
            event_queue.task_done()
            queued.append(ev)
        assert FileCreatedEvent(str(target)) in queued
    finally:
        emitter.stop()
        emitter.join(5)
    # Does nothing after stop.
    emitter.flush()


@pytest.mark.parametrize("is_directory", [False, True])
def test_create_then_modify(tmp_path, make_emitter, is_directory):
    emitter, _ = make_emitter()
    path = tmp_path / "created"
    if is_directory:
        path.mkdir()
    else:
        path.write_text("first")
    event_type = DirCreatedEvent if is_directory else FileCreatedEvent
    collect_events(emitter, event_type(str(path)), DirModifiedEvent(str(tmp_path)))
    # Install the newly created item's descriptor before the next operation.
    emitter.queue_events(0)
    if is_directory:
        child = path / "child"
        child.touch()
        collect_events(emitter, FileCreatedEvent(str(child)), DirModifiedEvent(str(path)))
    else:
        with path.open("a") as stream:
            stream.write("second")
        collect_events(emitter, FileModifiedEvent(str(path)))


def test_modify_existing_file(tmp_path, make_emitter):
    path = tmp_path / "existing"
    path.write_text("before")
    emitter, _ = make_emitter()
    with path.open("a") as stream:
        stream.write("after")
    events = collect_events(emitter, FileModifiedEvent(str(path)))
    assert not any(isinstance(event, (FileAttribEvent, FileCreatedEvent, FileDeletedEvent)) for event in events)


@pytest.mark.parametrize("is_directory", [False, True])
def test_attribute_change(tmp_path, make_emitter, is_directory):
    path = tmp_path / "attributes"
    if is_directory:
        path.mkdir()
    else:
        path.touch()
    mode = path.stat().st_mode
    emitter, _ = make_emitter()
    event_type = DirAttribEvent if is_directory else FileAttribEvent
    try:
        path.chmod(mode ^ 0o100)
        events = collect_events(emitter, event_type(str(path)))
        assert not any(isinstance(event, FileModifiedEvent) for event in events)
    finally:
        path.chmod(mode)


@pytest.mark.parametrize("is_directory", [False, True])
def test_delete_unregisters_descriptor(tmp_path, make_emitter, is_directory):
    path = tmp_path / "deleted"
    if is_directory:
        path.mkdir()
    else:
        path.touch()
    emitter, _ = make_emitter()
    descriptors = emitter._descriptors  # noqa: SLF001
    fd = descriptors.get(str(path)).fd
    if is_directory:
        path.rmdir()
    else:
        path.unlink()
    event_type = DirDeletedEvent if is_directory else FileDeletedEvent
    with patch("os.close", wraps=os.close) as close:
        collect_events(emitter, event_type(str(path)))
    close.assert_any_call(fd)
    assert str(path) not in descriptors
    with pytest.raises(KeyError):
        descriptors.get_for_fd(fd)


@pytest.mark.parametrize("is_directory", [False, True])
def test_rename_within_watch(tmp_path, make_emitter, is_directory):
    source = tmp_path / "source"
    destination = tmp_path / "destination"
    if is_directory:
        source.mkdir()
    else:
        source.touch()
    emitter, _ = make_emitter()
    descriptors = emitter._descriptors  # noqa: SLF001
    source.rename(destination)
    event_type = DirMovedEvent if is_directory else FileMovedEvent
    collect_events(emitter, event_type(str(source), str(destination)), DirModifiedEvent(str(tmp_path)))
    assert str(source) not in descriptors


@pytest.mark.parametrize("recursive", [False, True])
def test_recursive_child_events(tmp_path, make_emitter, recursive):
    directory = tmp_path / "directory"
    directory.mkdir()
    existing = directory / "existing"
    existing.write_text("before")
    emitter, _ = make_emitter(recursive=recursive)
    with existing.open("a") as stream:
        stream.write("after")
    if recursive:
        events = collect_events(emitter, FileModifiedEvent(str(existing)))
    else:
        events = collect_events(emitter, timeout=0.2)
    child = directory / "child"
    child.touch()
    if recursive:
        events += collect_events(emitter, FileCreatedEvent(str(child)), DirModifiedEvent(str(directory)))
    else:
        events += collect_events(emitter, timeout=0.2)
    sentinel = tmp_path / "sentinel"
    sentinel.touch()
    events += collect_events(emitter, FileCreatedEvent(str(sentinel)))
    if not recursive:
        # Keep a finite negative window after the sentinel, too.
        events += collect_events(emitter, timeout=0.2)
        assert not any(event.src_path in {str(existing), str(child)} for event in events)
        assert DirModifiedEvent(str(directory)) not in events


def test_observer_dispatches_created_event(tmp_path):
    received = Queue()

    class Handler(FileSystemEventHandler):
        def on_any_event(self, event):
            received.put(event)

    observer = KqueueObserver(timeout=0.05)
    emitters = []
    try:
        observer.schedule(Handler(), str(tmp_path), recursive=True)
        emitters = list(observer.emitters)
        for emitter in emitters:
            emitter.queue_events(0)
        observer.start()
        path = tmp_path / "created"
        path.touch()
        collect_events(received, FileCreatedEvent(str(path)))
    finally:
        observer.stop()
        if observer.ident is not None:
            observer.join(5)
        assert not observer.is_alive()
        assert not observer.emitters
        for emitter in emitters:
            assert not emitter.is_alive()


@pytest.mark.parametrize("err", [errno.EACCES, errno.EPERM])
def test_register_kevent_ignores_permission_errors(tmpdir, err):
    """A file we are not allowed to open must not kill the emitter thread.

    See https://github.com/gorakhargosh/watchdog/issues/1115
    """
    emitter = KqueueEmitter(EventQueue(), ObservedWatch(str(tmpdir), recursive=False), timeout=1)

    # The file appears after the watch was set up, as in the reported scenario.
    path = os.path.join(str(tmpdir), "denied")
    with open(path, "w"):
        pass

    real_open = os.open

    def fake_open(p, flags, *args, **kwargs):
        if p == path:
            raise PermissionError(err, os.strerror(err), p)
        return real_open(p, flags, *args, **kwargs)

    try:
        with patch("os.open", side_effect=fake_open):
            emitter._register_kevent(path, is_directory=False)  # noqa: SLF001
    finally:
        emitter._descriptors.clear()  # noqa: SLF001


@pytest.mark.parametrize("remove", ["rename", "rmtree"])
@pytest.mark.parametrize("recursive", [False, True])
def test_watched_dir_removed_stops_emitter(tmpdir, remove, recursive):
    """Removing or moving the watched directory must stop the emitter cleanly
    with a DirDeletedEvent, not kill its thread with FileNotFoundError.

    See https://github.com/gorakhargosh/watchdog/issues/1436
    """
    watched = os.path.join(str(tmpdir), "A")
    os.makedirs(os.path.join(watched, "sub"))
    with open(os.path.join(watched, "sub", "f"), "w"):
        pass

    thread_errors = []
    original_excepthook = threading.excepthook
    threading.excepthook = thread_errors.append

    event_queue = EventQueue()
    emitter = KqueueEmitter(event_queue, ObservedWatch(watched, recursive=recursive), timeout=0.1)
    try:
        emitter.start()
        time.sleep(0.2)
        if remove == "rename":
            os.rename(watched, watched + ".1")
        else:
            shutil.rmtree(watched)
        emitter.join(5)
        assert not emitter.is_alive()
    finally:
        emitter.stop()
        threading.excepthook = original_excepthook

    assert thread_errors == []

    events = []
    while not event_queue.empty():
        event, _ = event_queue.get_nowait()
        events.append(event)
    deleted = [e for e in events if e == DirDeletedEvent(watched)]
    assert len(deleted) == 1
    assert events[-1] == DirDeletedEvent(watched)


@pytest.mark.parametrize("change", ["delete", "chmod"])
def test_changes_before_start_are_reported(tmpdir, change):
    """Changes made between creating the emitter and its thread's first
    kqueue.control() call must still be reported.

    Deletes and attribute changes come from kevents only. If the kevents are
    handed to the kernel only in the emitter thread, these changes are lost
    (always with free-threaded Python, which runs both threads at once).
    """
    path = os.path.join(str(tmpdir), "a")
    with open(path, "w"):
        pass
    os.chmod(path, 0o644)

    event_queue = EventQueue()
    emitter = KqueueEmitter(event_queue, ObservedWatch(str(tmpdir), recursive=False), timeout=0.1)
    if change == "delete":
        os.remove(path)
        expected = FileDeletedEvent(path)
    else:
        os.chmod(path, 0o600)
        expected = FileAttribEvent(path)

    emitter.start()
    try:
        events = []
        deadline = time.monotonic() + 5
        while expected not in events and time.monotonic() < deadline:
            try:
                event, _ = event_queue.get(timeout=0.1)
            except queue.Empty:
                continue
            events.append(event)
    finally:
        emitter.stop()
        emitter.join(5)

    assert expected in events


def test_coalesced_write_and_delete_emits_both_and_unregisters(tmp_path, make_emitter):
    """macOS kqueue coalesces write+unlink into one kevent; both must emit and clean up the fd."""
    path = tmp_path / "temp.txt"
    path.write_text("first")
    emitter, _ = make_emitter()
    with path.open("a") as stream:
        stream.write("second")
    path.unlink()

    events = collect_events(emitter, FileModifiedEvent(str(path)), FileDeletedEvent(str(path)))
    assert events.index(FileModifiedEvent(str(path))) < events.index(FileDeletedEvent(str(path)))
    assert str(path) not in emitter._descriptors  # noqa: SLF001


def test_coalesced_attrib_write_and_delete_flags(tmp_path, make_emitter):
    """A single kevent carrying ATTRIB | WRITE | DELETE must yield all three events."""
    path = tmp_path / "all_flags.txt"
    path.write_text("hello")
    emitter, _ = make_emitter()
    descriptor = emitter._descriptors.get(str(path))  # noqa: SLF001
    assert descriptor is not None
    kev = select.kevent(
        descriptor.fd,
        filter=select.KQ_FILTER_VNODE,
        fflags=select.KQ_NOTE_ATTRIB | select.KQ_NOTE_WRITE | select.KQ_NOTE_DELETE,
    )
    ref_snapshot = emitter._snapshot  # noqa: SLF001
    events = list(emitter._gen_kqueue_events(kev, ref_snapshot, ref_snapshot))  # noqa: SLF001
    assert events == [
        FileAttribEvent(str(path)),
        FileModifiedEvent(str(path)),
        FileDeletedEvent(str(path)),
    ]


def test_os_replace_keeps_watching_destination_inode(tmp_path, make_emitter):
    """Replacing a watched file must watch the replacement inode without emitting a delete."""
    dst = tmp_path / "dst.txt"
    src = tmp_path / "src.txt"
    moved = tmp_path / "moved.txt"
    dst.write_text("old")
    src.write_text("new")
    emitter, _ = make_emitter()

    os.replace(src, dst)
    replace_events = collect_events(emitter, FileMovedEvent(str(src), str(dst)))
    assert FileDeletedEvent(str(dst)) not in replace_events

    os.chmod(dst, 0o600)
    collect_events(emitter, FileAttribEvent(str(dst)))

    os.replace(dst, moved)
    collect_events(emitter, FileMovedEvent(str(dst), str(moved)))


@pytest.mark.parametrize("delete_first", [False, True])
def test_os_replace_handles_kevent_order_and_fd_reuse(tmp_path, make_emitter, delete_first):
    """Both [rename, delete] (with dst.fd < src.fd) and [delete, rename] keep watching dst."""
    first = tmp_path / "first.txt"
    second = tmp_path / "second.txt"
    first.write_text("one")
    second.write_text("two")
    emitter, event_queue = make_emitter()
    first_fd = emitter._descriptors.get(str(first)).fd  # noqa: SLF001
    second_fd = emitter._descriptors.get(str(second)).fd  # noqa: SLF001
    # Pick the lower fd as dst so POSIX open() can reuse it after closing old dst.
    dst, dst_fd, src, src_fd = (
        (first, first_fd, second, second_fd) if first_fd < second_fd else (second, second_fd, first, first_fd)
    )
    assert dst_fd < src_fd
    kev_dst = select.kevent(dst_fd, filter=select.KQ_FILTER_VNODE, fflags=select.KQ_NOTE_DELETE)
    kev_src = select.kevent(src_fd, filter=select.KQ_FILTER_VNODE, fflags=select.KQ_NOTE_RENAME)

    # _read_events() output is reversed inside queue_events(), so feed the opposite order here.
    ordered = [kev_src, kev_dst] if delete_first else [kev_dst, kev_src]
    os.replace(src, dst)
    with patch.object(emitter, "_read_events", return_value=ordered):
        emitter.queue_events(0)

    events = []
    while not event_queue.empty():
        events.append(event_queue.get_nowait()[0])
    assert FileMovedEvent(str(src), str(dst)) in events
    assert FileDeletedEvent(str(dst)) not in events
    assert str(dst) in emitter._descriptors  # noqa: SLF001

    os.chmod(dst, 0o600)
    collect_events(emitter, FileAttribEvent(str(dst)))


def test_same_poll_temp_file_os_replace_keeps_watching_destination(tmp_path, make_emitter):
    """A new temp file created and os.replace'd onto dst in one poll keeps watching dst."""
    dst = tmp_path / "dst.txt"
    dst.write_text("old")
    emitter, event_queue = make_emitter()
    old_fd = emitter._descriptors.get(str(dst)).fd  # noqa: SLF001

    tmp = tmp_path / "dst.tmp"
    tmp.write_text("new")
    os.replace(tmp, dst)
    kev_dst = select.kevent(old_fd, filter=select.KQ_FILTER_VNODE, fflags=select.KQ_NOTE_DELETE)
    with patch.object(emitter, "_read_events", return_value=[kev_dst]):
        emitter.queue_events(0)

    events = []
    while not event_queue.empty():
        events.append(event_queue.get_nowait()[0])
    assert FileDeletedEvent(str(dst)) not in events

    os.chmod(dst, 0o600)
    collect_events(emitter, FileAttribEvent(str(dst)))


def test_same_poll_rename_chain_keeps_all_moves_and_watches(tmp_path, make_emitter):
    """mv b c && mv a b in one poll emits both moves and watches both b and c."""
    a = tmp_path / "a.txt"
    b = tmp_path / "b.txt"
    c = tmp_path / "c.txt"
    a.write_text("alpha")
    b.write_text("beta")
    emitter, event_queue = make_emitter()
    a_fd = emitter._descriptors.get(str(a)).fd  # noqa: SLF001
    b_fd = emitter._descriptors.get(str(b)).fd  # noqa: SLF001
    os.replace(b, c)
    os.replace(a, b)
    kev_a = select.kevent(a_fd, filter=select.KQ_FILTER_VNODE, fflags=select.KQ_NOTE_RENAME)
    kev_b = select.kevent(b_fd, filter=select.KQ_FILTER_VNODE, fflags=select.KQ_NOTE_RENAME)
    # Reversed inside queue_events() so kev_a is processed before kev_b.
    with patch.object(emitter, "_read_events", return_value=[kev_b, kev_a]):
        emitter.queue_events(0)

    events = []
    while not event_queue.empty():
        events.append(event_queue.get_nowait()[0])
    assert FileMovedEvent(str(a), str(b)) in events
    assert FileMovedEvent(str(b), str(c)) in events
    assert str(b) in emitter._descriptors  # noqa: SLF001
    assert str(c) in emitter._descriptors  # noqa: SLF001

    os.chmod(b, 0o600)
    os.chmod(c, 0o600)
    collect_events(emitter, FileAttribEvent(str(b)), FileAttribEvent(str(c)))
