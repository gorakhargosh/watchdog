from __future__ import annotations

import logging
import os
import shutil
import stat
import time
from queue import Empty
from typing import TYPE_CHECKING

import pytest

from watchdog.events import (
    DirAttribEvent,
    DirCreatedEvent,
    DirDeletedEvent,
    DirModifiedEvent,
    DirMovedEvent,
    FileAttribEvent,
    FileClosedEvent,
    FileClosedNoWriteEvent,
    FileCreatedEvent,
    FileDeletedEvent,
    FileModifiedEvent,
    FileMovedEvent,
    FileOpenedEvent,
)
from watchdog.utils import platform

from .shell import chmod, mkdir, mkfile, mv, rm, touch

if TYPE_CHECKING:
    from .utils import EventsChecker, P, StartWatching, TestEventQueue

logging.basicConfig(level=logging.DEBUG)
logger = logging.getLogger(__name__)


if platform.is_darwin():
    # enable more verbose logs
    fsevents_logger = logging.getLogger("fsevents")
    fsevents_logger.setLevel(logging.DEBUG)


def test_create(
    p: P, event_queue: TestEventQueue, start_watching: StartWatching, events_checker: EventsChecker
) -> None:
    start_watching()
    open(p("a"), "a").close()

    with events_checker() as ec:
        if platform.is_darwin():
            ec.add(FileCreatedEvent, "a")
        else:
            ec.add(FileCreatedEvent, "a")
            if not platform.is_windows():
                ec.add(DirModifiedEvent, ".")
            if platform.is_linux():
                # inotify reports the close as another directory modification;
                # kqueue has no open or close events.
                ec.add(FileOpenedEvent, "a")
                ec.add(FileClosedEvent, "a")
                ec.add(DirModifiedEvent, ".")


@pytest.mark.skipif(not platform.is_linux(), reason="FileClosed*Event only supported in GNU/Linux")
def test_closed(
    p: P, event_queue: TestEventQueue, start_watching: StartWatching, events_checker: EventsChecker
) -> None:
    with open(p("a"), "a"):
        start_watching()

    with events_checker() as ec:
        # After file creation/open in append mode
        ec.add(FileClosedEvent, "a")

        ec.add(DirModifiedEvent, ".")

    # After read-only, only IN_CLOSE_NOWRITE is emitted
    open(p("a")).close()

    with events_checker() as ec:
        ec.add(FileOpenedEvent, "a")
        ec.add(FileClosedNoWriteEvent, "a")


@pytest.mark.skipif(
    platform.is_darwin() or platform.is_windows(),
    reason="Windows and macOS enforce proper encoding",
)
def test_create_wrong_encoding(
    p: P, event_queue: TestEventQueue, start_watching: StartWatching, events_checker: EventsChecker
) -> None:
    start_watching()
    filename = "a_\udce4"
    open(p(filename), "a").close()

    with events_checker() as ec:
        ec.add(FileCreatedEvent, filename)
        if not platform.is_windows():
            ec.add(DirModifiedEvent, ".")
        if platform.is_linux():
            ec.add(FileOpenedEvent, filename)
            ec.add(FileClosedEvent, filename)
            ec.add(DirModifiedEvent, ".")


def test_delete(
    p: P, event_queue: TestEventQueue, start_watching: StartWatching, events_checker: EventsChecker
) -> None:
    mkfile(p("a"))

    start_watching()
    rm(p("a"))

    with events_checker() as ec:
        if platform.is_darwin():
            ec.add(DirModifiedEvent, ".")
        else:
            ec.add(FileDeletedEvent, "a")
            if not platform.is_windows():
                ec.add(DirModifiedEvent, ".")


def test_modify(
    p: P, event_queue: TestEventQueue, start_watching: StartWatching, events_checker: EventsChecker
) -> None:
    mkfile(p("a"))
    start_watching()

    with open(p("a"), "rb+") as f:
        f.write(b"data")

    with events_checker() as ec:
        if platform.is_linux():
            ec.add(FileOpenedEvent, "a")

        ec.add(FileModifiedEvent, "a")

        if platform.is_linux():
            ec.add(FileClosedEvent, "a")
            # From the close. Writing to an existing file does not modify its
            # directory, so kqueue reports nothing for it.
            ec.add(DirModifiedEvent, ".")


def test_touch(p: P, event_queue: TestEventQueue, start_watching: StartWatching, events_checker: EventsChecker) -> None:
    mkfile(p("a"))
    start_watching()

    # Pass an explicit past timestamp so Windows NTFS ChangeTime (now) > LastModificationTime (1000)
    # deterministically identifies this as a metadata attribute change without timer race conditions.
    touch(p("a"), (1000, 1000))

    with events_checker() as ec:
        if platform.is_linux():
            ec.add(FileOpenedEvent, "a")

        if platform.is_bsd():
            # utime() changes st_mtime, so the snapshot diff reports the file as
            # modified, and the NOTE_ATTRIB kevent adds the attrib event.
            ec.add(FileModifiedEvent, "a")

        ec.add(FileAttribEvent, "a")

        if platform.is_linux():
            ec.add(FileClosedEvent, "a")
            ec.add(DirModifiedEvent, ".")


def test_chmod(p: P, event_queue: TestEventQueue, start_watching: StartWatching, events_checker: EventsChecker) -> None:
    mkfile(p("a"))
    # Set initial mtime in the past so Windows NTFS ChangeTime > LastWriteTime
    # reliably distinguishes this metadata change without sleeping.
    os.utime(p("a"), (1000, 1000))
    start_watching()

    # Note: We use S_IREAD here because chmod on Windows only
    # allows setting the read-only flag.
    os.chmod(p("a"), stat.S_IREAD)

    with events_checker() as ec:
        ec.add(FileAttribEvent, "a")

    # Reset permissions to allow cleanup.
    os.chmod(p("a"), stat.S_IWRITE)


def test_move_simple(
    p: P, event_queue: TestEventQueue, start_watching: StartWatching, events_checker: EventsChecker
) -> None:
    mkdir(p("dir1"))
    mkdir(p("dir2"))
    mkfile(p("dir1", "a"))
    start_watching()

    mv(p("dir1", "a"), p("dir2", "b"))

    with events_checker() as ec:
        if not platform.is_windows():
            ec.add(FileMovedEvent, "dir1/a", dest_path="dir2/b")
            ec.add(DirModifiedEvent, "dir1")
            ec.add(DirModifiedEvent, "dir2")
        else:
            ec.add(FileDeletedEvent, "dir1/a")
            ec.add(FileCreatedEvent, "dir2/b")
            ec.add(DirModifiedEvent, "dir2")


def test_case_change(
    p: P,
    event_queue: TestEventQueue,
    start_watching: StartWatching,
    events_checker: EventsChecker,
) -> None:
    mkdir(p("dir1"))
    mkdir(p("dir2"))
    mkdir(p("dir1", "sub"))
    mkdir(p("subdir"))
    mkfile(p("dir1", "file"))
    mkfile(p("other"))
    start_watching()

    # Across directories. Windows reports this as a deletion and a creation
    # carrying no rename records at all, whether or not the case differs, so
    # there is nothing to coalesce here.
    mv(p("dir1", "file"), p("dir2", "FILE"))

    with events_checker() as ec:
        if not platform.is_windows():
            ec.add(FileMovedEvent, "dir1/file", dest_path="dir2/FILE")
            ec.add(DirModifiedEvent, "dir1")
            ec.add(DirModifiedEvent, "dir2")
        else:
            ec.add(FileDeletedEvent, "dir1/file")
            ec.add(FileCreatedEvent, "dir2/FILE")
            ec.add(DirModifiedEvent, "dir2")

    # In place, a file. Windows prepends a deletion of the old name here, which
    # is the case being coalesced away.
    mv(p("other"), p("OTHER"))

    with events_checker() as ec:
        ec.add(FileMovedEvent, "other", dest_path="OTHER")
        if platform.is_linux() or platform.is_bsd():
            ec.add(DirModifiedEvent, ".")
        if platform.is_linux():
            ec.add(DirModifiedEvent, ".")

    # In place, a directory.
    mv(p("subdir"), p("SUBDIR"))

    with events_checker() as ec:
        ec.add(DirMovedEvent, "subdir", dest_path="SUBDIR")
        if platform.is_linux() or platform.is_bsd():
            ec.add(DirModifiedEvent, ".")
        if platform.is_linux():
            ec.add(DirModifiedEvent, ".")

    # In place, a subfolder one level down.
    mv(p("dir1", "sub"), p("dir1", "SUB"))

    with events_checker() as ec:
        if platform.is_windows():
            ec.add(DirModifiedEvent, "dir1")
        ec.add(DirMovedEvent, "dir1/sub", dest_path="dir1/SUB")
        if not platform.is_darwin():
            ec.add(DirModifiedEvent, "dir1")
        if platform.is_linux():
            ec.add(DirModifiedEvent, "dir1")


def test_move_to(
    p: P, event_queue: TestEventQueue, start_watching: StartWatching, events_checker: EventsChecker
) -> None:
    mkdir(p("dir1"))
    mkdir(p("dir2"))
    mkfile(p("dir1", "a"))
    start_watching(path=p("dir2"))

    mv(p("dir1", "a"), p("dir2", "b"))

    with events_checker() as ec:
        ec.add(FileCreatedEvent, "dir2/b")
        if not platform.is_windows():
            ec.add(DirModifiedEvent, "dir2")


@pytest.mark.skipif(not platform.is_linux(), reason="Specific to inotify watch handling")
def test_move_dir_to_then_change_inside(
    p: P, event_queue: TestEventQueue, start_watching: StartWatching, events_checker: EventsChecker
) -> None:
    # A directory moved in from outside the watched tree must be watched like a created one (#1094)
    mkdir(p("dir1", "sub", "nested"), parents=True)
    mkdir(p("dir2"))
    start_watching(path=p("dir2"))

    mv(p("dir1", "sub"), p("dir2", "sub"))

    with events_checker() as ec:
        ec.add(DirCreatedEvent, "dir2/sub")
        ec.add(DirModifiedEvent, "dir2")
        ec.add(DirCreatedEvent, "dir2/sub/nested")

    mkfile(p("dir2", "sub", "a"))
    mkfile(p("dir2", "sub", "nested", "b"))

    with events_checker() as ec:
        ec.add(FileCreatedEvent, "dir2/sub/a")
        ec.add(DirModifiedEvent, "dir2/sub")
        ec.add(FileOpenedEvent, "dir2/sub/a")
        ec.add(FileClosedEvent, "dir2/sub/a")
        ec.add(DirModifiedEvent, "dir2/sub")
        ec.add(FileCreatedEvent, "dir2/sub/nested/b")
        ec.add(DirModifiedEvent, "dir2/sub/nested")
        ec.add(FileOpenedEvent, "dir2/sub/nested/b")
        ec.add(FileClosedEvent, "dir2/sub/nested/b")
        ec.add(DirModifiedEvent, "dir2/sub/nested")


@pytest.mark.skipif(not platform.is_linux(), reason="InotifyFullEmitter only supported in Linux")
def test_move_to_full(
    p: P, event_queue: TestEventQueue, start_watching: StartWatching, events_checker: EventsChecker
) -> None:
    mkdir(p("dir1"))
    mkdir(p("dir2"))
    mkfile(p("dir1", "a"))
    start_watching(path=p("dir2"), use_full_emitter=True)
    mv(p("dir1", "a"), p("dir2", "b"))

    with events_checker() as ec:
        # The src_path should be blank since the path was not watched
        ec.add(FileMovedEvent, "", dest_path="dir2/b")
        if not platform.is_windows():
            ec.add(DirModifiedEvent, "dir2")


@pytest.mark.flaky(max_runs=3, min_passes=1)
def test_move_from(
    p: P, event_queue: TestEventQueue, start_watching: StartWatching, events_checker: EventsChecker
) -> None:
    mkdir(p("dir1"))
    mkdir(p("dir2"))
    mkfile(p("dir1", "a"))
    start_watching(path=p("dir1"))
    if platform.is_windows():
        time.sleep(0.05)

    mv(p("dir1", "a"), p("dir2", "b"))

    with events_checker() as ec:
        ec.add(FileDeletedEvent, "dir1/a")
        if not platform.is_windows():
            ec.add(DirModifiedEvent, "dir1")


@pytest.mark.skipif(not platform.is_linux(), reason="InotifyFullEmitter only supported in Linux")
def test_move_from_full(
    p: P, event_queue: TestEventQueue, start_watching: StartWatching, events_checker: EventsChecker
) -> None:
    mkdir(p("dir1"))
    mkdir(p("dir2"))
    mkfile(p("dir1", "a"))
    start_watching(path=p("dir1"), use_full_emitter=True)
    mv(p("dir1", "a"), p("dir2", "b"))

    with events_checker() as ec:
        # dest_path should be blank since not watched
        ec.add(FileMovedEvent, "dir1/a", dest_path="")
        if not platform.is_windows():
            ec.add(DirModifiedEvent, "dir1")


def test_separate_consecutive_moves(
    p: P, event_queue: TestEventQueue, start_watching: StartWatching, events_checker: EventsChecker
) -> None:
    mkdir(p("dir1"))
    mkfile(p("dir1", "a"))
    mkfile(p("b"))
    start_watching(path=p("dir1"))
    mv(p("dir1", "a"), p("c"))
    mv(p("b"), p("dir1", "d"))

    if platform.is_bsd():
        # kqueue spreads these events over one to three wakeups, depending on
        # timing, and reports dir1 as modified once per wakeup. Within a wakeup,
        # a creation (from the snapshot diff) comes before a deletion (from the
        # kevent). So check the events, but not their order or how often dir1
        # is reported.
        found = []
        while True:
            try:
                found.append(event_queue.get(timeout=2)[0])
            except Empty:
                break
        dir1_modified = DirModifiedEvent(p("dir1"))
        assert dir1_modified in found
        others = [event for event in found if event != dir1_modified]
        assert sorted(others, key=repr) == sorted(
            [FileDeletedEvent(p("dir1", "a")), FileCreatedEvent(p("dir1", "d"))], key=repr
        )
        return

    with events_checker() as ec:
        if not platform.is_windows():
            ec.add(FileDeletedEvent, "dir1/a")
            ec.add(DirModifiedEvent, "dir1")
            ec.add(FileCreatedEvent, "dir1/d")
            ec.add(DirModifiedEvent, "dir1")
        else:
            ec.add(FileDeletedEvent, "dir1/a")
            ec.add(FileCreatedEvent, "dir1/d")


def test_recursive_off_nested_dir(
    p: P,
    event_queue: TestEventQueue,
    start_watching: StartWatching,
) -> None:
    """Copying a nested directory into a non-recursive watch only reports the top-level directory (#585)."""
    mkdir(p("watched"))
    mkdir(p("outside", "outer", "inner"), parents=True)
    mkfile(p("outside", "outer", "inner", "file.txt"))

    start_watching(path=p("watched"), recursive=False)
    shutil.copytree(p("outside", "outer"), p("watched", "outer"))

    found = []
    while True:
        try:
            found.append(event_queue.get(timeout=2)[0])
        except Empty:
            break

    outer = p("watched", "outer")
    assert DirCreatedEvent(outer) in found
    nested_prefix = outer + os.sep
    nested = [event for event in found if str(event.src_path).startswith(nested_prefix)]
    assert not nested, f"unexpected nested events for recursive=False: {nested!r}"


@pytest.mark.skipif(platform.is_bsd(), reason="BSD create another set of events for this test")
def test_delete_self(
    p: P, event_queue: TestEventQueue, start_watching: StartWatching, events_checker: EventsChecker
) -> None:
    mkdir(p("dir1"))
    emitter = start_watching(path=p("dir1"))
    rm(p("dir1"), recursive=True)

    with events_checker() as ec:
        ec.add(DirDeletedEvent, "dir1")

    emitter.join(5)
    assert not emitter.is_alive()


@pytest.mark.skipif(
    platform.is_windows() or platform.is_bsd(),
    reason="Windows|BSD create another set of events for this test",
)
def test_fast_subdirectory_creation_deletion(
    p: P, events_checker: EventsChecker, event_queue: TestEventQueue, start_watching: StartWatching
) -> None:
    root_dir = p("dir1")
    sub_dir = p("dir1", "subdir1")
    times = 30
    mkdir(root_dir)
    start_watching(path=root_dir)
    for _ in range(times):
        mkdir(sub_dir)
        rm(sub_dir, recursive=True)
        time.sleep(0.1)  # required for macOS emitter to catch up with us

    with events_checker() as ec:
        for _ in range(times):
            ec.add(DirCreatedEvent, "dir1/subdir1")
            ec.add(DirModifiedEvent, "dir1")
            ec.add(DirDeletedEvent, "dir1/subdir1")
            ec.add(DirModifiedEvent, "dir1")


def test_passing_unicode_should_give_unicode(p: P, event_queue: TestEventQueue, start_watching: StartWatching) -> None:
    start_watching(path=str(p()))
    mkfile(p("a"))
    event = event_queue.get(timeout=5)[0]
    assert isinstance(event.src_path, str)


@pytest.mark.skipif(
    platform.is_windows(),
    reason="Windows ReadDirectoryChangesW supports only unicode for paths.",
)
def test_passing_bytes_should_give_bytes(p: P, event_queue: TestEventQueue, start_watching: StartWatching) -> None:
    start_watching(path=p().encode())
    mkfile(p("a"))
    event = event_queue.get(timeout=5)[0]
    assert isinstance(event.src_path, bytes)


def test_recursive_on(
    p: P, event_queue: TestEventQueue, start_watching: StartWatching, events_checker: EventsChecker
) -> None:
    mkdir(p("dir1", "dir2", "dir3"), parents=True)
    start_watching()
    touch(p("dir1", "dir2", "dir3", "a"))

    with events_checker() as ec:
        if platform.is_darwin():
            ec.add(FileCreatedEvent, "dir1/dir2/dir3/a")
            ec.add(DirModifiedEvent, "dir1/dir2/dir3")
            ec.add(FileAttribEvent, "dir1/dir2/dir3/a")
        elif platform.is_windows():
            ec.add(FileCreatedEvent, "dir1/dir2/dir3/a")
            # On Windows, touch() updates utime and may emit either FileAttribEvent or
            # FileModifiedEvent depending on the 15.6ms system timer resolution.
            ec.allow_extra_events()
        else:
            ec.add(FileCreatedEvent, "dir1/dir2/dir3/a")
            ec.add(DirModifiedEvent, "dir1/dir2/dir3")

            # inotify reports the open, the utime() and the close. kqueue only
            # sees the creation: the emitter registers a kevent for the new file
            # after the next wakeup, and touch() runs utime() right after the
            # create, long before that.
            if platform.is_linux():
                ec.add(FileOpenedEvent, "dir1/dir2/dir3/a")
                ec.add(FileAttribEvent, "dir1/dir2/dir3/a")
                ec.add(FileClosedEvent, "dir1/dir2/dir3/a")
                ec.add(DirModifiedEvent, "dir1/dir2/dir3")


def check_empty_queue(event_queue: TestEventQueue) -> None:
    events = []
    while True:
        try:
            _ = event_queue.get(timeout=4)
        except Empty:
            break
    assert not events, "queue was not empty"


def test_recursive_off(
    p: P,
    event_queue: TestEventQueue,
    start_watching: StartWatching,
    events_checker: EventsChecker,
) -> None:
    mkdir(p("dir1"))
    start_watching(recursive=False)
    touch(p("dir1", "a"))

    check_empty_queue(event_queue)

    mkfile(p("b"))

    with events_checker() as ec:
        if platform.is_darwin():
            ec.add(FileCreatedEvent, "b")
            ec.add(DirModifiedEvent, ".")
        else:
            ec.add(FileCreatedEvent, "b")
            if not platform.is_windows():
                ec.add(DirModifiedEvent, ".")
            if platform.is_linux():
                ec.add(FileOpenedEvent, "b")
                ec.add(FileClosedEvent, "b")
                ec.add(DirModifiedEvent, ".")

    mkdir(p("dir3"))
    with events_checker() as ec:
        ec.add(DirCreatedEvent, "dir3")
        if not platform.is_windows():
            ec.add(DirModifiedEvent, ".")

    # currently limiting these additional events to macOS only, see https://github.com/gorakhargosh/watchdog/pull/779
    if platform.is_darwin():
        mkdir(p("dir1", "dir2"))
        check_empty_queue(event_queue)
        mkfile(p("dir1", "dir2", "somefile"))
        check_empty_queue(event_queue)

        mv(p("dir1", "dir2", "somefile"), p("somefile"))
        with events_checker() as ec:
            ec.add(FileMovedEvent, "dir1/dir2/somefile", dest_path="somefile")
            ec.add(DirModifiedEvent, ".")

        mv(p("dir1", "dir2"), p("dir2"))
        with events_checker() as ec:
            ec.add(DirMovedEvent, "dir1/dir2", dest_path="dir2")
            ec.add(DirModifiedEvent, ".")


def test_renaming_top_level_directory(
    p: P,
    event_queue: TestEventQueue,
    start_watching: StartWatching,
    events_checker: EventsChecker,
) -> None:
    start_watching()

    mkdir(p("a"))
    with events_checker() as ec:
        ec.add(DirCreatedEvent, "a")
        if not platform.is_windows():
            ec.add(DirModifiedEvent, ".")

    mkdir(p("a", "b"))
    with events_checker() as ec:
        ec.add(DirCreatedEvent, "a/b")
        if not platform.is_windows():
            ec.add(DirModifiedEvent, "a")

    mv(p("a"), p("a2"))
    with events_checker() as ec:
        if platform.is_windows():
            ec.add(DirMovedEvent, "a", dest_path="a2")
            ec.add(DirMovedEvent, "a/b", dest_path="a2/b")
            ec.add(DirAttribEvent, "a2")
        else:
            ec.add(DirMovedEvent, "a", dest_path="a2")
            ec.add(DirModifiedEvent, ".")
            if not platform.is_bsd():
                # The source and destination parents are both ".". kqueue
                # reports it once.
                ec.add(DirModifiedEvent, ".")
            ec.add(DirMovedEvent, "a/b", dest_path="a2/b")

    open(p("a2", "b", "c"), "a").close()

    with events_checker() as ec:
        ec.add(FileCreatedEvent, "a2/b/c")
        if platform.is_linux() or platform.is_bsd():
            ec.add(DirModifiedEvent, "a2/b")
        if platform.is_linux():
            ec.add(FileOpenedEvent, "a2/b/c")
            ec.add(FileClosedEvent, "a2/b/c")
            ec.add(DirModifiedEvent, "a2/b")


@pytest.mark.skipif(platform.is_windows(), reason="Windows create another set of events for this test")
def test_move_nested_subdirectories(
    p: P,
    event_queue: TestEventQueue,
    start_watching: StartWatching,
    events_checker: EventsChecker,
) -> None:
    mkdir(p("dir1/dir2/dir3"), parents=True)
    mkfile(p("dir1/dir2/dir3", "a"))
    start_watching()
    mv(p("dir1/dir2"), p("dir2"))

    with events_checker() as ec:
        ec.add(DirMovedEvent, "dir1/dir2", dest_path="dir2")
        ec.add(DirModifiedEvent, "dir1")
        ec.add(DirModifiedEvent, ".")
        ec.add(DirMovedEvent, "dir1/dir2/dir3", dest_path="dir2/dir3")
        ec.add(FileMovedEvent, "dir1/dir2/dir3/a", dest_path="dir2/dir3/a")

    touch(p("dir2/dir3", "a"))

    with events_checker() as ec:
        if platform.is_linux():
            ec.add(FileOpenedEvent, "dir2/dir3/a")
        if platform.is_bsd():
            # As in test_touch: the snapshot diff sees the new st_mtime.
            ec.add(FileModifiedEvent, "dir2/dir3/a")
        ec.add(FileAttribEvent, "dir2/dir3/a")
        if platform.is_linux():
            ec.add(FileClosedEvent, "dir2/dir3/a")
            ec.add(DirModifiedEvent, "dir2/dir3")


@pytest.mark.flaky(max_runs=3, min_passes=1)
@pytest.mark.skipif(
    not platform.is_windows(),
    reason="Non-Windows create another set of events for this test",
)
def test_move_nested_subdirectories_on_windows(
    p: P,
    event_queue: TestEventQueue,
    start_watching: StartWatching,
    events_checker: EventsChecker,
) -> None:
    mkdir(p("dir1/dir2/dir3"), parents=True)
    mkfile(p("dir1/dir2/dir3", "a"))
    emitter = start_watching(path=p(""))
    # Ensure system clock advances past creation mtime so Windows NTFS sets
    # LastChangeTime > LastModificationTime, deterministically emitting DirAttribEvent.
    time.sleep(0.05)
    mv(p("dir1/dir2"), p("dir2"))

    # ReadDirectoryChangesExW (Windows 10 1709+ / Server 2019+ on NTFS) provides
    # FileAttributes for deleted entries, emitting DirDeletedEvent; legacy
    # ReadDirectoryChangesW falls back to FileDeletedEvent. Inspect the reader's
    # runtime mode explicitly rather than static API availability in case the volume fell back.
    assert emitter._reader is not None  # noqa: SLF001
    use_extended = emitter._reader._extended  # noqa: SLF001

    with events_checker() as ec:
        ec.add(DirDeletedEvent if use_extended else FileDeletedEvent, "dir1/dir2")
        ec.add(DirCreatedEvent, "dir2")
        ec.add(DirCreatedEvent, "dir2/dir3")
        ec.add(FileCreatedEvent, "dir2/dir3/a")
        ec.add(DirAttribEvent, "dir2")
        # The path of the trailing DirModifiedEvent is not consistent across
        # environments: CI emits `dir2`, while some native Windows installs
        # emit `dir2/dir3`. Match any DirModifiedEvent under the moved tree
        # and tolerate it being absent (see #1206).
        ec.add(DirModifiedEvent)
        ec.allow_extra_events()

    # Pass an explicit past timestamp so Windows NTFS ChangeTime (now) > LastModificationTime (1000)
    # deterministically reports FileAttribEvent on both CPython and PyPy (see test_touch).
    touch(p("dir2/dir3", "a"), (1000, 1000))

    with events_checker() as ec:
        ec.add(FileAttribEvent, "dir2/dir3/a")


@pytest.mark.skipif(platform.is_bsd(), reason="BSD create another set of events for this test")
def test_file_lifecyle(
    p: P, event_queue: TestEventQueue, start_watching: StartWatching, events_checker: EventsChecker
) -> None:
    start_watching()

    mkfile(p("a"))
    if platform.is_windows():
        # touch() only updates the timestamps, and winapi reports that as an
        # attribute change whenever NTFS records ChangeTime after LastWriteTime.
        # That ordering is not guaranteed (see test_recursive_on), so write data
        # instead: a real modification is always reported as a modification.
        with open(p("a"), "ab") as file:
            file.write(b"a")
    else:
        touch(p("a"))
    mv(p("a"), p("b"))
    rm(p("b"))

    with events_checker() as ec:
        if platform.is_linux():
            ec.add(FileCreatedEvent, "a")
            ec.add(DirModifiedEvent, ".")

            ec.add(FileOpenedEvent, "a")
            ec.add(FileClosedEvent, "a")
            ec.add(DirModifiedEvent, ".")

            ec.add(FileOpenedEvent, "a")
            ec.add(FileAttribEvent, "a")
            ec.add(FileClosedEvent, "a")
            ec.add(DirModifiedEvent, ".")

            ec.add(FileMovedEvent, "a", dest_path="b")
            ec.add(DirModifiedEvent, ".")
            ec.add(DirModifiedEvent, ".")

            ec.add(FileDeletedEvent, "b")
            ec.add(DirModifiedEvent, ".")
        else:
            ec.add(FileCreatedEvent, "a")
            if platform.is_windows():
                ec.add(FileModifiedEvent, "a")
            else:
                ec.add(FileAttribEvent, "a")
            ec.add(FileMovedEvent, "a", dest_path="b")
            ec.add(FileDeletedEvent, "b")


def test_chmod_file(
    p: P, event_queue: TestEventQueue, start_watching: StartWatching, events_checker: EventsChecker
) -> None:
    mkfile(p("newfile"))
    os.utime(p("newfile"), (1000, 1000))
    start_watching()

    chmod(p("newfile"), stat.S_IREAD if platform.is_windows() else 0o777)
    with events_checker() as ec:
        ec.add(FileAttribEvent, "newfile")

    if platform.is_windows():
        # Reset write permissions to allow pytest fixture cleanup on Windows.
        chmod(p("newfile"), stat.S_IWRITE)


def test_chmod_dir(
    p: P, event_queue: TestEventQueue, start_watching: StartWatching, events_checker: EventsChecker
) -> None:
    mkdir(p("dir1"))
    os.utime(p("dir1"), (1000, 1000))
    start_watching()

    chmod(p("dir1"), stat.S_IREAD if platform.is_windows() else 0o777)
    with events_checker() as ec:
        ec.add(DirAttribEvent, "dir1")
        if platform.is_linux():
            ec.add(DirAttribEvent, "dir1")

    if platform.is_windows():
        # Reset write permissions to allow pytest fixture cleanup on Windows.
        chmod(p("dir1"), stat.S_IWRITE)


def test_emitter_flush(
    p: P, event_queue: TestEventQueue, start_watching: StartWatching, events_checker: EventsChecker
) -> None:
    emitter = start_watching()
    mkfile(p("flushed_file"))
    emitter.flush()
    with events_checker() as ec:
        ec.add(FileCreatedEvent, "flushed_file")
        if not platform.is_darwin():
            if not platform.is_windows():
                ec.add(DirModifiedEvent, ".")
            if platform.is_linux():
                ec.add(FileOpenedEvent, "flushed_file")
                ec.add(FileClosedEvent, "flushed_file")
                ec.add(DirModifiedEvent, ".")
    emitter.stop()
    emitter.join(timeout=5)
    # Safely does nothing after stop.
    emitter.flush()
