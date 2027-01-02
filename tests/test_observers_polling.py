from __future__ import annotations

import errno
import logging
import os
import shutil
import stat
import threading
from queue import Empty, Queue
from time import monotonic, sleep
from typing import TYPE_CHECKING

import pytest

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
from watchdog.observers.api import ObservedWatch
from watchdog.observers.polling import PollingEmitter as Emitter
from watchdog.utils import platform
from watchdog.utils.dirsnapshot import EmptyDirectorySnapshot

from .shell import chmod, mkdir, msize, mv, rm, touch

if TYPE_CHECKING:
    from .utils import P, TestEventQueue

SLEEP_TIME = 0.5


@pytest.fixture
def event_queue():
    return Queue()


@pytest.fixture
def emitter(event_queue, p):
    watch = ObservedWatch(str(p()), recursive=True)
    em = Emitter(event_queue, watch, timeout=0.2)
    em.start()
    yield em
    em.stop()
    em.join(5)


@pytest.mark.flaky(max_runs=3, min_passes=1)
def test___init__(p, event_queue, emitter):
    sleep(SLEEP_TIME)
    mkdir(p("project"))

    sleep(SLEEP_TIME)
    mkdir(p("project", "blah"))

    sleep(SLEEP_TIME)
    touch(p("afile"))

    sleep(SLEEP_TIME)
    touch(p("fromfile"))

    sleep(SLEEP_TIME)
    mv(p("fromfile"), p("project", "tofile"))

    sleep(SLEEP_TIME)
    touch(p("afile"))

    sleep(SLEEP_TIME)
    mv(p("project", "blah"), p("project", "boo"))

    sleep(SLEEP_TIME)
    rm(p("project"), recursive=True)

    sleep(SLEEP_TIME)
    rm(p("afile"))

    sleep(SLEEP_TIME)
    msize(p("bfile"))

    sleep(SLEEP_TIME)
    rm(p("bfile"))

    sleep(SLEEP_TIME)
    emitter.stop()

    # What we need here for the tests to pass is a collection type
    # that is:
    #   * unordered
    #   * non-unique
    # A multiset! Python's collections.Counter class seems appropriate.
    expected = {
        DirModifiedEvent(p()),
        DirCreatedEvent(p("project")),
        DirModifiedEvent(p("project")),
        DirCreatedEvent(p("project", "blah")),
        FileCreatedEvent(p("afile")),
        DirModifiedEvent(p()),
        FileCreatedEvent(p("fromfile")),
        DirModifiedEvent(p()),
        DirModifiedEvent(p()),
        FileModifiedEvent(p("afile")),
        DirModifiedEvent(p("project")),
        DirModifiedEvent(p()),
        FileDeletedEvent(p("project", "tofile")),
        DirDeletedEvent(p("project", "boo")),
        DirDeletedEvent(p("project")),
        DirModifiedEvent(p()),
        FileDeletedEvent(p("afile")),
        DirModifiedEvent(p()),
        FileCreatedEvent(p("bfile")),
        FileModifiedEvent(p("bfile")),
        DirModifiedEvent(p()),
        FileDeletedEvent(p("bfile")),
    }

    expected.add(FileMovedEvent(p("fromfile"), p("project", "tofile")))
    expected.add(DirMovedEvent(p("project", "blah"), p("project", "boo")))

    got = set()

    while True:
        try:
            event, _ = event_queue.get_nowait()
            got.add(event)
        except Empty:
            break

    assert expected == got


def _wait_for_failed_polls(emitter, failures, count=2, timeout=5):
    deadline = monotonic() + timeout
    while len(failures) < count and emitter.should_keep_running() and monotonic() < deadline:
        sleep(0.05)


def _wait_for_event(event_queue, expected, timeout=5):
    got = set()
    while expected not in got:
        event, _ = event_queue.get(timeout=timeout)
        got.add(event)
    return got


@pytest.mark.flaky(max_runs=3, min_passes=1)
@pytest.mark.parametrize("error", ["EACCES", "EBUSY", "EHOSTDOWN", "ESTALE"])
def test_transient_error_on_watched_dir(p, event_queue, caplog, error):
    # A network share that is briefly unreachable must not be reported as
    # deleted, and changes made during the outage must be reported once it
    # is back (#1065).
    code = getattr(errno, error)
    watch = ObservedWatch(p(), recursive=True)
    outage = threading.Event()
    failures = []

    def flaky_stat(path):
        if outage.is_set() and path == watch.path:
            failures.append(path)
            raise OSError(code, os.strerror(code), path)
        return os.stat(path)

    emitter = Emitter(event_queue, watch, timeout=0.2, stat=flaky_stat)
    emitter.start()
    try:
        outage.set()
        touch(p("during_outage"))
        _wait_for_failed_polls(emitter, failures)
        assert emitter.should_keep_running()
        assert len(failures) >= 2
        outage.clear()

        got = _wait_for_event(event_queue, FileCreatedEvent(p("during_outage")))
        assert DirDeletedEvent(p()) not in got
        assert emitter.should_keep_running()
    finally:
        emitter.stop()
        emitter.join(5)

    warnings = [r for r in caplog.records if r.name == "watchdog.observers.polling" and r.levelno == logging.WARNING]
    assert len(warnings) == 1


@pytest.mark.flaky(max_runs=3, min_passes=1)
def test_transient_error_in_subdirectory(p, event_queue):
    mkdir(p("sub"))
    watch = ObservedWatch(p(), recursive=True)
    outage = threading.Event()
    failures = []

    def flaky_listdir(path):
        if outage.is_set() and path == p("sub"):
            failures.append(path)
            raise OSError(errno.EIO, os.strerror(errno.EIO), path)
        return os.scandir(path)

    emitter = Emitter(event_queue, watch, timeout=0.2, listdir=flaky_listdir)
    emitter.start()
    try:
        outage.set()
        touch(p("sub", "during_outage"))
        _wait_for_failed_polls(emitter, failures)
        assert emitter.should_keep_running()
        assert len(failures) >= 2
        outage.clear()

        got = _wait_for_event(event_queue, FileCreatedEvent(p("sub", "during_outage")))
        assert DirDeletedEvent(p()) not in got
        assert emitter.should_keep_running()
    finally:
        emitter.stop()
        emitter.join(5)


@pytest.mark.parametrize("fail_directory", [False, True])
def test_transient_child_stat_error(p, event_queue, caplog, fail_directory):
    mkdir(p("sub"))
    leaf = p("sub", "file")
    touch(leaf)
    touch(p("sibling"))
    target = p("sub") if fail_directory else leaf
    outage = False

    def flaky_stat(path):
        if outage and path == target:
            raise OSError(errno.EIO, os.strerror(errno.EIO), path)
        return os.stat(path)

    emitter = Emitter(event_queue, ObservedWatch(p(), recursive=True), stat=flaky_stat)
    emitter.on_thread_start()
    outage = True
    emitter.queue_events(0)
    assert event_queue.empty()

    with open(leaf, "wb") as f:
        f.write(b"changed")
    rm(p("sibling"))
    emitter.queue_events(0)
    assert event_queue.empty()
    warnings = [r for r in caplog.records if r.name == "watchdog.observers.polling" and r.levelno == logging.WARNING]
    assert len(warnings) == 1

    outage = False
    emitter.queue_events(0)
    events = []
    while not event_queue.empty():
        event, _ = event_queue.get_nowait()
        if not isinstance(event, DirModifiedEvent):
            events.append(event)
    assert sorted(events, key=lambda event: event.event_type) == [
        FileDeletedEvent(p("sibling")),
        FileModifiedEvent(leaf),
    ]
    emitter.queue_events(0)
    assert event_queue.empty()


def test_child_disappears_between_listdir_and_stat(p, event_queue):
    touch(p("file"))
    remove = False

    def racing_stat(path):
        if remove and path == p("file"):
            os.unlink(path)
        return os.stat(path)

    emitter = Emitter(event_queue, ObservedWatch(p(), recursive=True), stat=racing_stat)
    emitter.on_thread_start()
    remove = True
    emitter.queue_events(0)
    assert event_queue.get_nowait()[0] == FileDeletedEvent(p("file"))
    assert emitter.should_keep_running()


@pytest.mark.flaky(max_runs=3, min_passes=1)
def test_delete_watched_dir(p, event_queue, emitter):
    rm(p(), recursive=True)

    sleep(SLEEP_TIME)
    emitter.stop()

    # What we need here for the tests to pass is a collection type
    # that is:
    #   * unordered
    #   * non-unique
    # A multiset! Python's collections.Counter class seems appropriate.
    expected = {
        DirDeletedEvent(p()),
    }

    got = set()

    while True:
        try:
            event, _ = event_queue.get_nowait()
            got.add(event)
        except Empty:
            break

    assert expected == got


def test_polling_emitter_attrib(event_queue, tmp_path):
    # Use tmp_path so this test runs in an isolated directory and is not
    # impacted by test_delete_watched_dir removing the module-level TEMP_DIR.
    temp_dir = str(tmp_path)
    file_path = os.path.join(temp_dir, "attr_file.txt")
    dir_path = os.path.join(temp_dir, "attr_dir")
    touch(file_path)
    mkdir(dir_path)

    watch = ObservedWatch(temp_dir, recursive=True)
    emitter = Emitter(event_queue, watch, timeout=0.1)
    emitter.start()

    # Wait until the emitter thread finishes its initial snapshot before modifying attributes
    while isinstance(emitter._snapshot, EmptyDirectorySnapshot):  # noqa: SLF001
        sleep(0.01)

    mode = stat.S_IREAD if platform.is_windows() else 0o777
    try:
        chmod(file_path, mode)
        chmod(dir_path, mode)

        # Wait for both attribute events with a timeout to prevent flakiness on slow/busy CI runners
        got = set()
        while len(got) < 2:
            event, _ = event_queue.get(timeout=5)
            got.add(event)

        assert FileAttribEvent(file_path) in got
        assert DirAttribEvent(dir_path) in got
        assert FileModifiedEvent(file_path) not in got
        assert DirModifiedEvent(dir_path) not in got
    finally:
        if platform.is_windows():
            chmod(file_path, stat.S_IWRITE)
            chmod(dir_path, stat.S_IWRITE)
        emitter.stop()
        emitter.join(5)


@pytest.mark.parametrize(("source", "destination"), [("a", "c"), ("c", "a")])
def test_hard_link_rename_emits_only_move(p, source, destination):
    touch(p(source))
    try:
        os.link(p(source), p("b"))
    except OSError as e:
        pytest.skip(f"Hard links are unavailable: {e}")

    def listdir(path):
        with os.scandir(path) as entries:
            yield from sorted(entries, key=lambda entry: entry.name)

    queue = Queue()
    emitter = Emitter(queue, ObservedWatch(p(""), recursive=True), listdir=listdir)
    emitter.on_thread_start()
    mv(p(source), p(destination))
    emitter.queue_events(0)
    events = []
    while not queue.empty():
        event, _ = queue.get_nowait()
        if not event.is_directory:
            events.append(event)

    assert events == [FileMovedEvent(p(source), p(destination))]


@pytest.mark.parametrize(
    ("was_dir", "deleted_cls", "created_cls"),
    [(False, FileDeletedEvent, DirCreatedEvent), (True, DirDeletedEvent, FileCreatedEvent)],
)
def test_reused_inode_replacement_emits_delete_and_create(p, event_queue, was_dir, deleted_cls, created_cls):
    path = p("entry")
    (mkdir if was_dir else touch)(path)

    def reused_inode_stat(name):
        result = os.stat(name)
        if name != path:
            return result
        # Model an inode reused after deletion through the supported VFS hook.
        values = list(result)
        values[1] = 42
        return os.stat_result(values)

    emitter = Emitter(event_queue, ObservedWatch(p(""), recursive=True), stat=reused_inode_stat)
    emitter.on_thread_start()
    (os.rmdir if was_dir else os.unlink)(path)
    (touch if was_dir else mkdir)(path)
    emitter.queue_events(0)
    events = set()
    while not event_queue.empty():
        event, _ = event_queue.get_nowait()
        if event.src_path == path:
            events.add(event)

    assert events == {deleted_cls(path), created_cls(path)}


def test_recursive_off_nested_dir(p: P, event_queue: TestEventQueue) -> None:
    """Copying a nested directory into a non-recursive polling watch only reports the top-level directory (#585)."""
    mkdir(p("watched"))
    mkdir(p("outside", "outer", "inner"), parents=True)
    touch(p("outside", "outer", "inner", "file.txt"))

    emitter = Emitter(event_queue, ObservedWatch(p("watched"), recursive=False))
    emitter.on_thread_start()
    shutil.copytree(p("outside", "outer"), p("watched", "outer"))
    emitter.queue_events(0)

    found = []
    while not event_queue.empty():
        found.append(event_queue.get_nowait()[0])

    outer = p("watched", "outer")
    assert DirCreatedEvent(outer) in found
    nested_prefix = outer + os.sep
    nested = [event for event in found if str(event.src_path).startswith(nested_prefix)]
    assert not nested, f"unexpected nested events for recursive=False: {nested!r}"


@pytest.mark.parametrize(
    "steps",
    [
        lambda emitter, parent, target: rm(parent, recursive=True),
        lambda emitter, parent, target: (os.unlink(target), emitter.queue_events(0), rm(parent, recursive=True)),
        lambda emitter, parent, target: (rm(parent, recursive=True), touch(parent)),
    ],
    ids=["parent_removed", "file_removed_before_parent", "parent_replaced_by_file"],
)
def test_file_watch_emits_deleted_and_stops_when_parent_gone(p, event_queue, steps):
    parent = p("parent")
    target = p("parent", "watched.txt")
    mkdir(parent)
    touch(target)

    watch = ObservedWatch(target, recursive=False)
    emitter = Emitter(event_queue, watch)
    emitter.on_thread_start()
    steps(emitter, parent, target)
    emitter.queue_events(0)

    events = []
    while not event_queue.empty():
        event, _ = event_queue.get_nowait()
        events.append(event)

    assert [e for e in events if isinstance(e, FileDeletedEvent)] == [FileDeletedEvent(watch.resolved_path)]
    assert not any(isinstance(e, DirDeletedEvent) for e in events)
    assert not emitter.should_keep_running()


def test_polling_observer_delivers_file_deleted_when_parent_removed(p):
    from watchdog.events import FileSystemEventHandler
    from watchdog.observers.polling import PollingObserver

    parent = p("parent")
    target = p("parent", "watched.txt")
    mkdir(parent)
    touch(target)

    received = []

    class Handler(FileSystemEventHandler):
        def on_any_event(self, event):
            received.append(event)

    observer = PollingObserver(timeout=0.05)
    watch = observer.schedule(Handler(), target, recursive=False)
    observer.start()
    try:
        ready_deadline = monotonic() + 2
        while monotonic() < ready_deadline:
            emitters = observer.emitters
            if emitters and not isinstance(next(iter(emitters))._snapshot, EmptyDirectorySnapshot):  # noqa: SLF001
                break
            sleep(0.01)
        assert observer.emitters
        assert not isinstance(next(iter(observer.emitters))._snapshot, EmptyDirectorySnapshot)  # noqa: SLF001
        rm(parent, recursive=True)
        deadline = monotonic() + 2
        while not received and monotonic() < deadline:
            sleep(0.02)
    finally:
        observer.stop()
        observer.join()

    assert received == [FileDeletedEvent(watch.resolved_path)]


def test_dir_watch_stops_with_dir_deleted_when_replaced_by_file(p, event_queue):
    watched_dir = p("watched")
    mkdir(watched_dir)
    touch(p("watched", "child.txt"))

    watch = ObservedWatch(watched_dir, recursive=False)
    emitter = Emitter(event_queue, watch)
    emitter.on_thread_start()
    rm(watched_dir, recursive=True)
    touch(watched_dir)
    emitter.queue_events(0)

    events = []
    while not event_queue.empty():
        event, _ = event_queue.get_nowait()
        events.append(event)

    assert events == [DirDeletedEvent(watch.path)]
    assert not emitter.should_keep_running()


def test_polling_emitter_on_thread_start_rejects_file_root(p, event_queue):
    parent = p("parent")
    target = p("parent", "watched.txt")
    mkdir(parent)
    touch(target)
    watch = ObservedWatch(target, recursive=False)
    rm(parent, recursive=True)
    touch(parent)
    emitter = Emitter(event_queue, watch)
    with pytest.raises(NotADirectoryError):
        emitter.on_thread_start()


def test_dir_watch_replaced_by_file_with_restart_policy_does_not_loop(p):
    from watchdog.events import EventsLostEvent, FileSystemEventHandler
    from watchdog.observers.polling import PollingObserver
    from watchdog.utils.supervisor import RestartPolicy

    watched_dir = p("watched")
    mkdir(watched_dir)
    received = []

    class Handler(FileSystemEventHandler):
        def on_any_event(self, event):
            received.append(event)

    policy = RestartPolicy(initial_delay=0.02, max_delay=0.05, max_retries=2)
    observer = PollingObserver(timeout=0.05, restart_policy=policy)
    watch = observer.schedule(Handler(), watched_dir, recursive=False)
    observer.start()
    try:
        ready_deadline = monotonic() + 2
        while monotonic() < ready_deadline:
            emitters = observer.emitters
            if emitters and not isinstance(next(iter(emitters))._snapshot, EmptyDirectorySnapshot):  # noqa: SLF001
                break
            sleep(0.01)
        assert observer.emitters
        assert not isinstance(next(iter(observer.emitters))._snapshot, EmptyDirectorySnapshot)  # noqa: SLF001
        rm(watched_dir, recursive=True)
        touch(watched_dir)
        deadline = monotonic() + 2
        while not received and monotonic() < deadline:
            sleep(0.01)
        # Allow multiple retry attempts to run; none should falsely revive.
        sleep(0.25)
    finally:
        observer.stop()
        observer.join()

    assert [e for e in received if isinstance(e, DirDeletedEvent)] == [DirDeletedEvent(watch.path)]
    assert not any(isinstance(e, EventsLostEvent) for e in received)
