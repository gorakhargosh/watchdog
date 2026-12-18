from __future__ import annotations

import pytest

from watchdog.events import (
    EVENT_TYPE_CREATED,
    EVENT_TYPE_DELETED,
    EVENT_TYPE_MODIFIED,
    EVENT_TYPE_MOVED,
    DirCreatedEvent,
    DirDeletedEvent,
    DirModifiedEvent,
    DirMovedEvent,
    EventsLostEvent,
    FileCreatedEvent,
    FileDeletedEvent,
    FileModifiedEvent,
    FileMovedEvent,
    FileSystemEvent,
    IgnorePolicy,
    PatternMatchingEventHandler,
)
from watchdog.utils.patterns import filter_paths

path_1 = "/path/xyz"
path_2 = "/path/abc"
g_allowed_patterns = ["**/*.py", "**/*.txt"]
g_ignore_patterns = ["**/*.foo"]


def assert_patterns(event):
    paths = [event.src_path, event.dest_path] if hasattr(event, "dest_path") else [event.src_path]
    filtered_paths = filter_paths(
        paths,
        included_patterns=["**/*.py", "**/*.txt"],
        excluded_patterns=["**/*.pyc"],
        case_sensitive=False,
    )
    assert filtered_paths


def test_dispatch():
    # Utilities.
    patterns = ["**/*.py", "**/*.txt"]
    ignore_patterns = ["**/*.pyc"]

    dir_del_event_match = DirDeletedEvent("/path/blah.py")
    dir_del_event_not_match = DirDeletedEvent("/path/foobar")
    dir_del_event_ignored = DirDeletedEvent("/path/foobar.pyc")
    file_del_event_match = FileDeletedEvent("/path/blah.txt")
    file_del_event_not_match = FileDeletedEvent("/path/foobar")
    file_del_event_ignored = FileDeletedEvent("/path/blah.pyc")

    dir_cre_event_match = DirCreatedEvent("/path/blah.py")
    dir_cre_event_not_match = DirCreatedEvent("/path/foobar")
    dir_cre_event_ignored = DirCreatedEvent("/path/foobar.pyc")
    file_cre_event_match = FileCreatedEvent("/path/blah.txt")
    file_cre_event_not_match = FileCreatedEvent("/path/foobar")
    file_cre_event_ignored = FileCreatedEvent("/path/blah.pyc")

    dir_mod_event_match = DirModifiedEvent("/path/blah.py")
    dir_mod_event_not_match = DirModifiedEvent("/path/foobar")
    dir_mod_event_ignored = DirModifiedEvent("/path/foobar.pyc")
    file_mod_event_match = FileModifiedEvent("/path/blah.txt")
    file_mod_event_not_match = FileModifiedEvent("/path/foobar")
    file_mod_event_ignored = FileModifiedEvent("/path/blah.pyc")

    dir_mov_event_match = DirMovedEvent("/path/blah.py", "/path/blah")
    dir_mov_event_not_match = DirMovedEvent("/path/foobar", "/path/blah")
    dir_mov_event_ignored = DirMovedEvent("/path/foobar.pyc", "/path/blah")
    file_mov_event_match = FileMovedEvent("/path/blah.txt", "/path/blah")
    file_mov_event_not_match = FileMovedEvent("/path/foobar", "/path/blah")
    file_mov_event_ignored = FileMovedEvent("/path/blah.pyc", "/path/blah")

    all_dir_events = [
        dir_mod_event_match,
        dir_mod_event_not_match,
        dir_mod_event_ignored,
        dir_del_event_match,
        dir_del_event_not_match,
        dir_del_event_ignored,
        dir_cre_event_match,
        dir_cre_event_not_match,
        dir_cre_event_ignored,
        dir_mov_event_match,
        dir_mov_event_not_match,
        dir_mov_event_ignored,
    ]
    all_file_events = [
        file_mod_event_match,
        file_mod_event_not_match,
        file_mod_event_ignored,
        file_del_event_match,
        file_del_event_not_match,
        file_del_event_ignored,
        file_cre_event_match,
        file_cre_event_not_match,
        file_cre_event_ignored,
        file_mov_event_match,
        file_mov_event_not_match,
        file_mov_event_ignored,
    ]
    all_events = all_file_events + all_dir_events

    def assert_check_directory(handler, event):
        assert not (handler.ignore_directories and event.is_directory)

    class TestableEventHandler(PatternMatchingEventHandler):
        def on_any_event(self, event):
            assert_check_directory(self, event)

        def on_modified(self, event):
            assert_check_directory(self, event)
            assert event.event_type == EVENT_TYPE_MODIFIED
            assert_patterns(event)

        def on_deleted(self, event):
            assert_check_directory(self, event)
            assert event.event_type == EVENT_TYPE_DELETED
            assert_patterns(event)

        def on_moved(self, event):
            assert_check_directory(self, event)
            assert event.event_type == EVENT_TYPE_MOVED
            assert_patterns(event)

        def on_created(self, event):
            assert_check_directory(self, event)
            assert event.event_type == EVENT_TYPE_CREATED
            assert_patterns(event)

    no_dirs_handler = TestableEventHandler(patterns=patterns, ignore_patterns=ignore_patterns, ignore_directories=True)
    handler = TestableEventHandler(patterns=patterns, ignore_patterns=ignore_patterns)

    for event in all_events:
        no_dirs_handler.dispatch(event)
    for event in all_events:
        handler.dispatch(event)


def test_handler():
    handler1 = PatternMatchingEventHandler(
        patterns=g_allowed_patterns,
        ignore_patterns=g_ignore_patterns,
        ignore_directories=True,
    )
    handler2 = PatternMatchingEventHandler(patterns=g_allowed_patterns, ignore_patterns=g_ignore_patterns)
    assert handler1.patterns == g_allowed_patterns
    assert handler1.ignore_patterns == g_ignore_patterns
    assert handler1.ignore_directories
    assert not handler2.ignore_directories


def test_ignore_directories():
    handler1 = PatternMatchingEventHandler(
        patterns=g_allowed_patterns,
        ignore_patterns=g_ignore_patterns,
        ignore_directories=True,
    )
    handler2 = PatternMatchingEventHandler(patterns=g_allowed_patterns, ignore_patterns=g_ignore_patterns)
    assert handler1.ignore_directories
    assert not handler2.ignore_directories


def test_ignore_patterns():
    handler1 = PatternMatchingEventHandler(
        patterns=g_allowed_patterns,
        ignore_patterns=g_ignore_patterns,
        ignore_directories=True,
    )
    assert handler1.ignore_patterns == g_ignore_patterns


def test_patterns():
    handler1 = PatternMatchingEventHandler(
        patterns=g_allowed_patterns,
        ignore_patterns=g_ignore_patterns,
        ignore_directories=True,
    )
    assert handler1.patterns == g_allowed_patterns


def test_str_patterns():
    # A single pattern given as a plain string is one pattern, not one
    # pattern per character (as RegexMatchingEventHandler already treats
    # a string `regexes` argument).
    handler = PatternMatchingEventHandler(patterns="**/*.py")
    assert handler.patterns == ["**/*.py"]
    assert handler.is_included("/path/blah.py")
    assert not handler.is_included("/path/blah.txt")


def test_str_ignore_patterns():
    handler = PatternMatchingEventHandler(ignore_patterns="**/*.pyc")
    assert handler.ignore_patterns == ["**/*.pyc"]
    assert handler.is_ignored("/path/blah.pyc")
    assert not handler.is_ignored("/path/blah.py")

    events_collected: list[FileSystemEvent] = []
    handler.on_any_event = lambda e: events_collected.append(e)
    handler.dispatch(FileCreatedEvent("/path/blah.pyc"))
    handler.dispatch(FileCreatedEvent("/path/blah.py"))
    assert [event.src_path for event in events_collected] == ["/path/blah.py"]

    with pytest.raises(ValueError, match="conflicting patterns"):
        PatternMatchingEventHandler(patterns="**/*.py", ignore_patterns="**/*.py")


def test_rename_to_ignored_pattern():
    """
    Regression test for #412.
    Renaming a file to an extension in ignore_patterns should suppress the event,
    even though the source path matches patterns.
    """
    events_collected: list[FileSystemEvent] = []

    handler = PatternMatchingEventHandler(
        patterns=["**/*.txt"],
        ignore_patterns=["**/*.tmp"],
    )
    handler.on_any_event = lambda e: events_collected.append(e)

    # Rename test.txt -> test.tmp: dest_path is .tmp (ignored) -> should be suppressed
    handler.dispatch(FileMovedEvent("/path/test.txt", "/path/test.tmp"))
    assert len(events_collected) == 0, "Event should be suppressed when dest_path matches ignore_patterns"


def test_moved_to_ignored_hidden_path():
    """
    Regression test for #423: moved events whose destination path matches
    *any* ignore pattern should be suppressed, even when the source path
    alone matches the included patterns.  This mimics the original #423
    scenario where hidden-file patterns were not checked before dispatch.
    """
    events_collected: list[FileSystemEvent] = []

    handler = PatternMatchingEventHandler(
        patterns=["**"],
        ignore_patterns=["**/.*/**", "**/.*"],
    )
    handler.on_any_event = lambda e: events_collected.append(e)

    # Move a visible file into a hidden directory -> should be suppressed
    handler.dispatch(FileMovedEvent("/path/visible.txt", "/path/.hidden/config.txt"))
    assert len(events_collected) == 0, "Event should be suppressed when dest_path matches an ignore pattern"


@pytest.mark.parametrize(
    ("policy", "expected"),
    [
        (None, IgnorePolicy.ANY),
        (IgnorePolicy.ANY, IgnorePolicy.ANY),
        ("any", IgnorePolicy.ANY),
        (IgnorePolicy.ALL, IgnorePolicy.ALL),
        ("all", IgnorePolicy.ALL),
    ],
)
def test_ignore_policy(policy: IgnorePolicy | str | None, expected: IgnorePolicy) -> None:
    kwargs = {} if policy is None else {"ignore_policy": policy}
    handler = PatternMatchingEventHandler(patterns=g_allowed_patterns, ignore_patterns=g_ignore_patterns, **kwargs)
    assert handler.ignore_policy == expected


def test_rename_from_ignored_pattern() -> None:
    """
    Moving a file from an ignored pattern to an included pattern should be suppressed,
    matching RegexMatchingEventHandler behavior.
    """
    events_collected: list[FileSystemEvent] = []

    handler = PatternMatchingEventHandler(
        patterns=["**/*.txt"],
        ignore_patterns=["**/*.tmp"],
    )
    handler.on_any_event = lambda e: events_collected.append(e)

    handler.dispatch(FileMovedEvent("/path/test.tmp", "/path/test.txt"))
    assert len(events_collected) == 0, "Event should be suppressed when src_path matches ignore_patterns"


@pytest.mark.parametrize(
    ("patterns", "ignore_patterns", "case_sensitive"),
    [(["*.py"], ["*.py"], True), (["*.py"], ["*.PY"], False), (None, ["**"], True)],
)
def test_conflicting_patterns(
    patterns: list[str] | None, ignore_patterns: list[str] | None, *, case_sensitive: bool
) -> None:
    with pytest.raises(ValueError, match="conflicting patterns"):
        PatternMatchingEventHandler(
            patterns=patterns,
            ignore_patterns=ignore_patterns,
            case_sensitive=case_sensitive,
        )


def test_rename_cross_boundary_permissive() -> None:
    """
    With ignore_policy=IgnorePolicy.ALL, cross-boundary moves should be dispatched if one path
    is not ignored and matches patterns. Moves between two ignored paths should be dropped.
    """
    events_collected: list[FileSystemEvent] = []

    handler = PatternMatchingEventHandler(
        patterns=["**/*.txt"],
        ignore_patterns=["**/*.tmp"],
        ignore_policy=IgnorePolicy.ALL,
    )
    handler.on_any_event = lambda e: events_collected.append(e)

    # Renaming into ignored extension: dest_path is .tmp, but src_path is .txt (included) -> dispatched
    e1 = FileMovedEvent("/path/test.txt", "/path/test.tmp")
    handler.dispatch(e1)
    assert events_collected == [e1]

    events_collected.clear()

    # Renaming out of ignored extension: src_path is .tmp, but dest_path is .txt (included) -> dispatched
    e2 = FileMovedEvent("/path/test.tmp", "/path/test.txt")
    handler.dispatch(e2)
    assert events_collected == [e2]

    events_collected.clear()

    # Renaming between two ignored paths: both match ignore_patterns -> dropped
    e3 = FileMovedEvent("/path/a.tmp", "/path/b.tmp")
    handler.dispatch(e3)
    assert events_collected == []


def test_events_lost_ignores_patterns() -> None:
    # The path is the watch's, not a changed one: the lost events may well have matched.
    events_collected: list[FileSystemEvent] = []
    any_events: list[FileSystemEvent] = []
    handler = PatternMatchingEventHandler(patterns=["*.py"], ignore_patterns=["*/project"], ignore_directories=True)
    handler.on_events_lost = events_collected.append
    handler.on_any_event = any_events.append

    handler.dispatch(EventsLostEvent("/path/project", is_directory=True))

    assert events_collected == [EventsLostEvent("/path/project", is_directory=True)]
    assert any_events == []
