from __future__ import annotations

import importlib
import os
import sys
import types
import warnings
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
    FileSystemEvent,
    FileSystemMovedEvent,
)
from watchdog.observers.api import EventQueue, ObservedWatch
from watchdog.utils import platform

if not platform.is_darwin():
    pytest.skip("macOS only.", allow_module_level=True)

if TYPE_CHECKING:
    from pathlib import Path


def _build_fsevents_stubs() -> tuple[types.ModuleType, types.ModuleType]:
    appkit = types.ModuleType("AppKit")

    class _Pool:
        @classmethod
        def alloc(cls) -> _Pool:
            return cls()

        def init(self) -> _Pool:
            return self

    appkit.NSAutoreleasePool = _Pool  # type: ignore[attr-defined]

    fsevents = types.ModuleType("FSEvents")
    fsevents.kCFAllocatorDefault = None  # type: ignore[attr-defined]
    fsevents.kCFRunLoopDefaultMode = "kCFRunLoopDefaultMode"  # type: ignore[attr-defined]
    fsevents.kFSEventStreamCreateFlagFileEvents = 0x00000010  # type: ignore[attr-defined]
    fsevents.kFSEventStreamCreateFlagNoDefer = 0x00000002  # type: ignore[attr-defined]
    fsevents.kFSEventStreamEventIdSinceNow = 0xFFFFFFFFFFFFFFFF  # type: ignore[attr-defined]
    fsevents.kFSEventStreamEventFlagItemCreated = 0x00000100  # type: ignore[attr-defined]
    fsevents.kFSEventStreamEventFlagItemRemoved = 0x00000200  # type: ignore[attr-defined]
    fsevents.kFSEventStreamEventFlagItemInodeMetaMod = 0x00000400  # type: ignore[attr-defined]
    fsevents.kFSEventStreamEventFlagItemRenamed = 0x00000800  # type: ignore[attr-defined]
    fsevents.kFSEventStreamEventFlagItemModified = 0x00001000  # type: ignore[attr-defined]
    fsevents.kFSEventStreamEventFlagItemFinderInfoMod = 0x00002000  # type: ignore[attr-defined]
    fsevents.kFSEventStreamEventFlagItemChangeOwner = 0x00004000  # type: ignore[attr-defined]
    fsevents.kFSEventStreamEventFlagItemXattrMod = 0x00008000  # type: ignore[attr-defined]
    fsevents.kFSEventStreamEventFlagItemIsDir = 0x00020000  # type: ignore[attr-defined]
    fsevents.kFSEventStreamEventFlagItemIsSymlink = 0x00040000  # type: ignore[attr-defined]
    fsevents.CFRunLoopGetCurrent = lambda: object()  # type: ignore[attr-defined]
    fsevents.CFRunLoopRun = lambda: None  # type: ignore[attr-defined]
    fsevents.CFRunLoopStop = lambda _loop: None  # type: ignore[attr-defined]
    fsevents.FSEventStreamCreate = lambda *_args: object()  # type: ignore[attr-defined]
    fsevents.FSEventStreamInvalidate = lambda _ref: None  # type: ignore[attr-defined]
    fsevents.FSEventStreamRelease = lambda _ref: None  # type: ignore[attr-defined]
    fsevents.FSEventStreamScheduleWithRunLoop = lambda *_args: None  # type: ignore[attr-defined]
    fsevents.FSEventStreamStart = lambda _ref: True  # type: ignore[attr-defined]
    fsevents.FSEventStreamStop = lambda _ref: None  # type: ignore[attr-defined]
    return appkit, fsevents


@pytest.fixture
def fsevents2_mod(monkeypatch: pytest.MonkeyPatch) -> types.ModuleType:
    appkit, fsevents = _build_fsevents_stubs()
    monkeypatch.setitem(sys.modules, "AppKit", appkit)
    monkeypatch.setitem(sys.modules, "FSEvents", fsevents)
    monkeypatch.delitem(sys.modules, "watchdog.observers.fsevents2", raising=False)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        return importlib.import_module("watchdog.observers.fsevents2")


def _drain_events(event_queue: EventQueue) -> list[FileSystemEvent]:
    drained: list[FileSystemEvent] = []
    while not event_queue.empty():
        event, _watch = event_queue.get_nowait()
        drained.append(event)
    return drained


def _make_emitter(
    fsevents2_mod: types.ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    watch_path: bytes | str,
    native_events: list[object],
) -> tuple[object, EventQueue]:
    class _FakeQueue:
        def __init__(self, path: bytes | str) -> None:
            self.path = path
            self._batches: list[list[object] | None] = [native_events, None]

        def start(self) -> None:
            return None

        def stop(self) -> None:
            return None

        def read_events(self) -> list[object] | None:
            return self._batches.pop(0) if self._batches else None

    monkeypatch.setattr(fsevents2_mod, "FSEventsQueue", _FakeQueue)
    event_queue = EventQueue()
    watch = ObservedWatch(watch_path, recursive=True)  # type: ignore[arg-type]
    emitter = fsevents2_mod.FSEventsEmitter(event_queue, watch)
    return emitter, event_queue


def test_str_watch_emits_str_paths(
    fsevents2_mod: types.ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    existing_file = tmp_path / "moved_in.txt"
    existing_file.write_text("ok", encoding="utf-8")

    created_file = os.fsencode(str(tmp_path / "created.txt"))
    created_dir = os.fsencode(str(tmp_path / "created_dir"))
    modified_file = os.fsencode(str(tmp_path / "modified.txt"))
    attrib_file = os.fsencode(str(tmp_path / "attrib.txt"))
    attrib_dir = os.fsencode(str(tmp_path / "attrib_dir"))
    removed_file = os.fsencode(str(tmp_path / "removed.txt"))
    move_src = os.fsencode(str(tmp_path / "old.txt"))
    move_dst = os.fsencode(str(tmp_path / "new.txt"))
    dir_move_src = os.fsencode(str(tmp_path / "old_dir"))
    dir_move_dst = os.fsencode(str(tmp_path / "new_dir"))
    moved_in = os.fsencode(str(existing_file))
    moved_out = os.fsencode(str(tmp_path / "moved_out.txt"))

    native = fsevents2_mod.NativeEvent
    events = [
        native(created_file, fsevents2_mod.kFSEventStreamEventFlagItemCreated, 1),
        native(
            created_dir,
            fsevents2_mod.kFSEventStreamEventFlagItemCreated | fsevents2_mod.kFSEventStreamEventFlagItemIsDir,
            2,
        ),
        native(modified_file, fsevents2_mod.kFSEventStreamEventFlagItemModified, 3),
        native(attrib_file, fsevents2_mod.kFSEventStreamEventFlagItemInodeMetaMod, 4),
        native(
            attrib_dir,
            fsevents2_mod.kFSEventStreamEventFlagItemXattrMod | fsevents2_mod.kFSEventStreamEventFlagItemIsDir,
            5,
        ),
        native(removed_file, fsevents2_mod.kFSEventStreamEventFlagItemRemoved, 6),
        native(move_src, fsevents2_mod.kFSEventStreamEventFlagItemRenamed, 10),
        native(move_dst, fsevents2_mod.kFSEventStreamEventFlagItemRenamed, 11),
        native(
            dir_move_src,
            fsevents2_mod.kFSEventStreamEventFlagItemRenamed | fsevents2_mod.kFSEventStreamEventFlagItemIsDir,
            20,
        ),
        native(
            dir_move_dst,
            fsevents2_mod.kFSEventStreamEventFlagItemRenamed | fsevents2_mod.kFSEventStreamEventFlagItemIsDir,
            21,
        ),
        native(moved_in, fsevents2_mod.kFSEventStreamEventFlagItemRenamed, 30),
        native(moved_out, fsevents2_mod.kFSEventStreamEventFlagItemRenamed, 40),
    ]

    emitter, event_queue = _make_emitter(fsevents2_mod, monkeypatch, str(tmp_path), events)
    emitter.queue_events(timeout=1.0)
    emitted = _drain_events(event_queue)

    assert any(isinstance(e, FileCreatedEvent) and e.src_path == str(tmp_path / "created.txt") for e in emitted)
    assert any(isinstance(e, DirCreatedEvent) and e.src_path == str(tmp_path / "created_dir") for e in emitted)
    assert any(isinstance(e, FileModifiedEvent) and e.src_path == str(tmp_path / "modified.txt") for e in emitted)
    assert any(isinstance(e, FileAttribEvent) and e.src_path == str(tmp_path / "attrib.txt") for e in emitted)
    assert any(isinstance(e, DirAttribEvent) and e.src_path == str(tmp_path / "attrib_dir") for e in emitted)
    assert any(isinstance(e, FileDeletedEvent) and e.src_path == str(tmp_path / "removed.txt") for e in emitted)
    assert any(
        isinstance(e, FileMovedEvent)
        and e.src_path == str(tmp_path / "old.txt")
        and e.dest_path == str(tmp_path / "new.txt")
        for e in emitted
    )
    assert any(
        isinstance(e, DirMovedEvent)
        and e.src_path == str(tmp_path / "old_dir")
        and e.dest_path == str(tmp_path / "new_dir")
        for e in emitted
    )
    assert any(isinstance(e, FileCreatedEvent) and e.src_path == str(existing_file) for e in emitted)
    assert any(isinstance(e, FileDeletedEvent) and e.src_path == str(tmp_path / "moved_out.txt") for e in emitted)
    assert any(isinstance(e, DirModifiedEvent) and e.src_path == str(tmp_path) for e in emitted)

    for event in emitted:
        assert isinstance(event.src_path, str), f"Expected str src_path, got {type(event.src_path)}: {event!r}"
        if isinstance(event, FileSystemMovedEvent):
            assert isinstance(event.dest_path, str), f"Expected str dest_path, got {type(event.dest_path)}: {event!r}"


def test_bytes_watch_emits_bytes_paths(
    fsevents2_mod: types.ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    existing_file = tmp_path / "moved_in.txt"
    existing_file.write_text("ok", encoding="utf-8")

    watch_bytes = os.fsencode(str(tmp_path))
    created_file = os.fsencode(str(tmp_path / "created.txt"))
    move_src = os.fsencode(str(tmp_path / "old.txt"))
    move_dst = os.fsencode(str(tmp_path / "new.txt"))
    removed_dir = os.fsencode(str(tmp_path / "removed_dir"))
    moved_in = os.fsencode(str(existing_file))

    native = fsevents2_mod.NativeEvent
    events = [
        native(created_file, fsevents2_mod.kFSEventStreamEventFlagItemCreated, 1),
        native(move_src, fsevents2_mod.kFSEventStreamEventFlagItemRenamed, 10),
        native(move_dst, fsevents2_mod.kFSEventStreamEventFlagItemRenamed, 11),
        native(
            removed_dir,
            fsevents2_mod.kFSEventStreamEventFlagItemRemoved | fsevents2_mod.kFSEventStreamEventFlagItemIsDir,
            20,
        ),
        native(moved_in, fsevents2_mod.kFSEventStreamEventFlagItemRenamed, 30),
    ]

    emitter, event_queue = _make_emitter(fsevents2_mod, monkeypatch, watch_bytes, events)
    emitter.queue_events(timeout=1.0)
    emitted = _drain_events(event_queue)

    assert any(isinstance(e, FileCreatedEvent) and e.src_path == created_file for e in emitted)
    assert any(isinstance(e, FileMovedEvent) and e.src_path == move_src and e.dest_path == move_dst for e in emitted)
    assert any(isinstance(e, DirDeletedEvent) and e.src_path == removed_dir for e in emitted)
    assert any(isinstance(e, FileCreatedEvent) and e.src_path == moved_in for e in emitted)
    assert any(isinstance(e, DirModifiedEvent) and e.src_path == watch_bytes for e in emitted)

    for event in emitted:
        assert isinstance(event.src_path, bytes), f"Expected bytes src_path, got {type(event.src_path)}: {event!r}"
        if isinstance(event, FileSystemMovedEvent):
            assert isinstance(event.dest_path, bytes), (
                f"Expected bytes dest_path, got {type(event.dest_path)}: {event!r}"
            )


def test_non_ascii_utf8_path_decoding(
    fsevents2_mod: types.ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    target_str = str(tmp_path / "café.txt")
    target_bytes = os.fsencode(target_str)
    native = fsevents2_mod.NativeEvent

    str_emitter, str_queue = _make_emitter(
        fsevents2_mod,
        monkeypatch,
        str(tmp_path),
        [native(target_bytes, fsevents2_mod.kFSEventStreamEventFlagItemCreated, 1)],
    )
    str_emitter.queue_events(timeout=1.0)
    str_events = _drain_events(str_queue)
    assert str_events[0] == FileCreatedEvent(target_str)
    assert isinstance(str_events[0].src_path, str)

    bytes_emitter, bytes_queue = _make_emitter(
        fsevents2_mod,
        monkeypatch,
        os.fsencode(str(tmp_path)),
        [native(target_bytes, fsevents2_mod.kFSEventStreamEventFlagItemCreated, 1)],
    )
    bytes_emitter.queue_events(timeout=1.0)
    bytes_events = _drain_events(bytes_queue)
    assert bytes_events[0] == FileCreatedEvent(target_bytes)
    assert isinstance(bytes_events[0].src_path, bytes)


def test_callback_to_emitter_pipeline(
    fsevents2_mod: types.ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    captured_callbacks: list[object] = []

    def _fake_stream_create(_allocator, callback, *_args):
        captured_callbacks.append(callback)
        return object()

    monkeypatch.setattr(fsevents2_mod, "FSEventStreamCreate", _fake_stream_create)
    monkeypatch.setattr(fsevents2_mod.FSEventsQueue, "start", lambda self: None)
    monkeypatch.setattr(fsevents2_mod.FSEventsQueue, "is_alive", lambda self: True)

    event_queue = EventQueue()
    watch = ObservedWatch(str(tmp_path), recursive=True)
    emitter = fsevents2_mod.FSEventsEmitter(event_queue, watch)

    file_str = str(tmp_path / "hello.txt")
    file_bytes = os.fsencode(file_str)
    callback = captured_callbacks[0]
    assert callable(callback)
    callback(
        0,
        lambda: None,
        1,
        [file_bytes],
        [fsevents2_mod.kFSEventStreamEventFlagItemModified],
        [100],
    )
    emitter.queue_events(timeout=1.0)
    emitted = _drain_events(event_queue)

    assert emitted == [FileModifiedEvent(file_str)]
    assert isinstance(emitted[0].src_path, str)
