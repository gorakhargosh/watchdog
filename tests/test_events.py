from __future__ import annotations

import os
import tempfile

from watchdog.events import (
    EVENT_TYPE_ATTRIB,
    EVENT_TYPE_CLOSED,
    EVENT_TYPE_CLOSED_NO_WRITE,
    EVENT_TYPE_CREATED,
    EVENT_TYPE_DELETED,
    EVENT_TYPE_EVENTS_LOST,
    EVENT_TYPE_MODIFIED,
    EVENT_TYPE_MOVED,
    EVENT_TYPE_OPENED,
    DirAttribEvent,
    DirCreatedEvent,
    DirDeletedEvent,
    DirModifiedEvent,
    DirMovedEvent,
    EventsLostEvent,
    FileAttribEvent,
    FileClosedEvent,
    FileClosedNoWriteEvent,
    FileCreatedEvent,
    FileDeletedEvent,
    FileModifiedEvent,
    FileMovedEvent,
    FileOpenedEvent,
    FileSystemEventHandler,
    generate_sub_moved_events,
)

path_1 = "/path/xyz"
path_2 = "/path/abc"


def test_file_deleted_event():
    event = FileDeletedEvent(path_1)
    assert path_1 == event.src_path
    assert event.event_type == EVENT_TYPE_DELETED
    assert not event.is_directory
    assert not event.is_synthetic


def test_file_delete_event_is_directory():
    # Inherited properties.
    event = FileDeletedEvent(path_1)
    assert not event.is_directory
    assert not event.is_synthetic


def test_file_modified_event():
    event = FileModifiedEvent(path_1)
    assert path_1 == event.src_path
    assert event.event_type == EVENT_TYPE_MODIFIED
    assert not event.is_directory
    assert not event.is_synthetic


def test_file_modified_event_is_directory():
    # Inherited Properties
    event = FileModifiedEvent(path_1)
    assert not event.is_directory
    assert not event.is_synthetic


def test_file_created_event():
    event = FileCreatedEvent(path_1)
    assert path_1 == event.src_path
    assert event.event_type == EVENT_TYPE_CREATED
    assert not event.is_directory
    assert not event.is_synthetic


def test_file_moved_event():
    event = FileMovedEvent(path_1, path_2)
    assert path_1 == event.src_path
    assert path_2 == event.dest_path
    assert event.event_type == EVENT_TYPE_MOVED
    assert not event.is_directory
    assert not event.is_synthetic


def test_file_closed_event():
    event = FileClosedEvent(path_1)
    assert path_1 == event.src_path
    assert event.event_type == EVENT_TYPE_CLOSED
    assert not event.is_directory
    assert not event.is_synthetic


def test_file_closed_no_write_event():
    event = FileClosedNoWriteEvent(path_1)
    assert path_1 == event.src_path
    assert event.event_type == EVENT_TYPE_CLOSED_NO_WRITE
    assert not event.is_directory
    assert not event.is_synthetic


def test_file_opened_event():
    event = FileOpenedEvent(path_1)
    assert path_1 == event.src_path
    assert event.event_type == EVENT_TYPE_OPENED
    assert not event.is_directory
    assert not event.is_synthetic


def test_file_attrib_event():
    event = FileAttribEvent(path_1)
    assert path_1 == event.src_path
    assert event.event_type == EVENT_TYPE_ATTRIB
    assert not event.is_directory
    assert not event.is_synthetic


def test_dir_deleted_event():
    event = DirDeletedEvent(path_1)
    assert path_1 == event.src_path
    assert event.event_type == EVENT_TYPE_DELETED
    assert event.is_directory
    assert not event.is_synthetic


def test_dir_attrib_event():
    event = DirAttribEvent(path_1)
    assert path_1 == event.src_path
    assert event.event_type == EVENT_TYPE_ATTRIB
    assert event.is_directory
    assert not event.is_synthetic


def test_dir_modified_event():
    event = DirModifiedEvent(path_1)
    assert path_1 == event.src_path
    assert event.event_type == EVENT_TYPE_MODIFIED
    assert event.is_directory
    assert not event.is_synthetic


def test_dir_created_event():
    event = DirCreatedEvent(path_1)
    assert path_1 == event.src_path
    assert event.event_type == EVENT_TYPE_CREATED
    assert event.is_directory
    assert not event.is_synthetic


def test_file_system_event_handler_dispatch():
    dir_del_event = DirDeletedEvent("/path/blah.py")
    file_del_event = FileDeletedEvent("/path/blah.txt")
    dir_cre_event = DirCreatedEvent("/path/blah.py")
    file_cre_event = FileCreatedEvent("/path/blah.txt")
    file_cls_event = FileClosedEvent("/path/blah.txt")
    file_cls_nw_event = FileClosedNoWriteEvent("/path/blah.txt")
    file_opened_event = FileOpenedEvent("/path/blah.txt")
    dir_mod_event = DirModifiedEvent("/path/blah.py")
    file_mod_event = FileModifiedEvent("/path/blah.txt")
    dir_mov_event = DirMovedEvent("/path/blah.py", "/path/blah")
    file_mov_event = FileMovedEvent("/path/blah.txt", "/path/blah")
    file_attr_event = FileAttribEvent("/path/blah.py")
    dir_attr_event = DirAttribEvent("/path/dir")

    all_events = [
        dir_mod_event,
        dir_del_event,
        dir_cre_event,
        dir_mov_event,
        file_mod_event,
        file_del_event,
        file_cre_event,
        file_mov_event,
        file_cls_event,
        file_cls_nw_event,
        file_opened_event,
        file_attr_event,
        dir_attr_event,
    ]

    checkpoint = 0

    class TestableEventHandler(FileSystemEventHandler):
        def on_any_event(self, event):
            nonlocal checkpoint
            checkpoint += 1

        def on_modified(self, event):
            nonlocal checkpoint
            checkpoint += 1
            assert event.event_type == EVENT_TYPE_MODIFIED

        def on_deleted(self, event):
            nonlocal checkpoint
            checkpoint += 1
            assert event.event_type == EVENT_TYPE_DELETED

        def on_moved(self, event):
            nonlocal checkpoint
            checkpoint += 1
            assert event.event_type == EVENT_TYPE_MOVED

        def on_created(self, event):
            nonlocal checkpoint
            checkpoint += 1
            assert event.event_type == EVENT_TYPE_CREATED

        def on_closed(self, event):
            nonlocal checkpoint
            checkpoint += 1
            assert event.event_type == EVENT_TYPE_CLOSED

        def on_closed_no_write(self, event):
            nonlocal checkpoint
            checkpoint += 1
            assert event.event_type == EVENT_TYPE_CLOSED_NO_WRITE

        def on_opened(self, event):
            nonlocal checkpoint
            checkpoint += 1
            assert event.event_type == EVENT_TYPE_OPENED

        def on_attrib(self, event):
            nonlocal checkpoint
            checkpoint += 1
            assert event.event_type == EVENT_TYPE_ATTRIB

    handler = TestableEventHandler()

    for event in all_events:
        assert not event.is_synthetic
        handler.dispatch(event)

    assert checkpoint == len(all_events) * 2  # `on_any_event()` + specific `on_XXX()`


def test_event_comparison():
    creation1 = FileCreatedEvent("foo")
    creation2 = FileCreatedEvent("foo")
    creation3 = FileCreatedEvent("bar")
    assert creation1 == creation2
    assert creation1 != creation3
    assert creation2 != creation3

    move1 = FileMovedEvent("a", "b")
    move2 = FileMovedEvent("a", "b")
    move3 = FileMovedEvent("a", "c")
    move4 = FileMovedEvent("b", "a")
    assert creation1 != move1  # type: ignore[comparison-overlap]
    assert move1 == move2
    assert move1 != move3
    assert move1 != move4
    assert move2 != move3
    assert move2 != move4
    assert move3 != move4


def test_generate_sub_moved_events_repeated_dirname():
    """Paths with repeated directory names should not have all occurrences replaced.

    Regression test: str.replace() was used to swap src_dir_path for
    dest_dir_path, which replaces every occurrence of the substring.
    When a directory name appears more than once in the full path,
    the extra occurrences get corrupted.
    """
    with tempfile.TemporaryDirectory() as tmpdir:
        # Build a structure like: <tmp>/data/data/file.txt
        # where "data" appears twice in the path.
        dest = os.path.join(tmpdir, "data", "data")
        os.makedirs(dest)
        with open(os.path.join(dest, "file.txt"), "w") as f:
            f.write("")

        dest_root = os.path.join(tmpdir, "data")
        src_root = os.path.join(tmpdir, "src_data")

        events = list(generate_sub_moved_events(src_root, dest_root))

        # The inner "data" subdir should remain untouched.
        dir_events = [e for e in events if isinstance(e, DirMovedEvent)]
        file_events = [e for e in events if isinstance(e, FileMovedEvent)]

        assert len(dir_events) == 1
        assert dir_events[0].src_path == os.path.join(src_root, "data")

        assert len(file_events) == 1
        assert file_events[0].src_path == os.path.join(src_root, "data", "file.txt")


def test_generate_sub_moved_events_trailing_separator():
    """A trailing separator on either root must not corrupt the source paths.

    With a trailing separator on the destination only, the file name used to
    be glued onto the source root (``oldfile.txt`` instead of
    ``old/file.txt``); with one on the source only, the result contained a
    doubled separator.
    """
    with tempfile.TemporaryDirectory() as tmpdir:
        dest_root = os.path.join(tmpdir, "new")
        os.makedirs(os.path.join(dest_root, "sub"))
        with open(os.path.join(dest_root, "sub", "file.txt"), "w") as f:
            f.write("")
        src_root = os.path.join(tmpdir, "old")

        for src, dest in [
            (src_root, dest_root + os.sep),
            (src_root + os.sep, dest_root),
            (src_root + os.sep, dest_root + os.sep),
        ]:
            events = list(generate_sub_moved_events(src, dest))
            src_paths = sorted(event.src_path for event in events)
            assert src_paths == [
                os.path.join(src_root, "sub"),
                os.path.join(src_root, "sub", "file.txt"),
            ]

        # Bytes paths get the same treatment.
        events = list(
            generate_sub_moved_events(
                os.fsencode(src_root + os.sep),
                os.fsencode(dest_root + os.sep),
            )
        )
        assert sorted(event.src_path for event in events) == [
            os.fsencode(os.path.join(src_root, "sub")),
            os.fsencode(os.path.join(src_root, "sub", "file.txt")),
        ]


def test_attrib_event_dispatch():
    attrib_called = None

    class Handler(FileSystemEventHandler):
        def on_attrib(self, event):
            nonlocal attrib_called
            attrib_called = event

    handler = Handler()
    attrib_event = FileAttribEvent("/path/to/file")
    handler.dispatch(attrib_event)
    assert attrib_called == attrib_event


def test_events_lost_event_dispatch():
    calls = []

    class Handler(FileSystemEventHandler):
        def on_any_event(self, event):
            calls.append(("any", event))

        def on_events_lost(self, event):
            calls.append(("events_lost", event))

    event = EventsLostEvent("/path/to/watch")
    Handler().dispatch(event)
    FileSystemEventHandler().dispatch(event)

    assert event.event_type == EVENT_TYPE_EVENTS_LOST
    assert not event.is_directory
    assert EventsLostEvent("/p", is_directory=True).is_directory
    assert calls == [("any", event), ("events_lost", event)]
