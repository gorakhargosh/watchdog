from __future__ import annotations

import os
import threading
import time
from typing import TYPE_CHECKING
from unittest.mock import patch

import pytest

import watchdog.observers.api as obs_api
from watchdog.events import (
    DirCreatedEvent,
    DirDeletedEvent,
    DirModifiedEvent,
    DirMovedEvent,
    FileCreatedEvent,
    FileDeletedEvent,
    FileMovedEvent,
    FileSystemEvent,
    FileSystemEventHandler,
    PatternMatchingEventHandler,
)
from watchdog.observers import Observer
from watchdog.observers.api import BaseObserver, EventEmitter, ObservedWatch
from watchdog.observers.polling import PollingObserver, PollingObserverVFS
from watchdog.utils import platform
from watchdog.utils.errors import ExceptionSource
from watchdog.utils.sync import (
    ScannedEntry,
    _remap_to_root,
    reconcile_startup_events,
    resolve_path,
    scan_existing_paths,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path

    from watchdog.observers.api import EventQueue
    from watchdog.utils import Seconds


class _RecordingHandler(FileSystemEventHandler):
    def __init__(self) -> None:
        super().__init__()
        self.events: list[FileSystemEvent] = []
        self.errors: list[
            tuple[FileSystemEvent | None, Exception, ExceptionSource, ObservedWatch | None, bool, threading.Thread]
        ] = []
        self._cond = threading.Condition(threading.Lock())

    def on_any_event(self, event: FileSystemEvent) -> None:
        with self._cond:
            self.events.append(event)
            self._cond.notify_all()

    def on_exception(
        self,
        event: FileSystemEvent | None,
        exc: Exception,
        *,
        source: ExceptionSource = ExceptionSource.DISPATCH,
        watch: ObservedWatch | None = None,
        recoverable: bool = True,
    ) -> None:
        with self._cond:
            self.errors.append((event, exc, source, watch, recoverable, threading.current_thread()))
            self._cond.notify_all()

    def wait_for(self, predicate: Callable[[list[FileSystemEvent]], bool], timeout: float = 5.0) -> bool:
        deadline = time.monotonic() + timeout
        with self._cond:
            while not predicate(self.events):
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._cond.wait(timeout=remaining)
            return True


class _ControllableEmitter(EventEmitter):
    """Deterministic emitter whose flush() can inject queued events on demand."""

    def __init__(
        self,
        event_queue: EventQueue,
        watch: ObservedWatch,
        *,
        timeout: Seconds = 0.05,
        event_filter: list[type[FileSystemEvent]] | None = None,
        on_flush: list[FileSystemEvent] | None = None,
        flush_gate: threading.Event | None = None,
        flush_entered: threading.Event | None = None,
        flush_error: Exception | None = None,
    ) -> None:
        super().__init__(event_queue, watch, timeout=timeout, event_filter=event_filter)
        self._on_flush = list(on_flush or ())
        self._flush_gate = flush_gate
        self._flush_entered = flush_entered
        self._flush_error = flush_error
        self._flush_lock = threading.Lock()

    def queue_events(self, timeout: Seconds) -> None:
        self.stopped_event.wait(timeout)

    def flush(self) -> None:
        if self._flush_entered is not None:
            self._flush_entered.set()
        if self._flush_gate is not None:
            self._flush_gate.wait(timeout=5.0)
        with self._flush_lock:
            for event in self._on_flush:
                self.queue_event(event)
            self._on_flush.clear()
        if self._flush_error is not None:
            raise self._flush_error


_ROOT = os.path.normpath(os.path.join(os.sep, "root"))
_OUTSIDE = os.path.normpath(os.path.join(os.sep, "outside"))


@pytest.mark.parametrize(
    ("scanned", "live", "expected"),
    [
        pytest.param(
            [
                ScannedEntry(os.path.join(_ROOT, "b.txt"), is_directory=False),
                ScannedEntry(os.path.join(_ROOT, "sub", "deep"), is_directory=True),
                ScannedEntry(os.path.join(_ROOT, "sub"), is_directory=True),
                ScannedEntry(os.path.join(_ROOT, "a.txt"), is_directory=False),
            ],
            [],
            [
                ScannedEntry(os.path.join(_ROOT, "sub"), is_directory=True),
                ScannedEntry(os.path.join(_ROOT, "sub", "deep"), is_directory=True),
                ScannedEntry(os.path.join(_ROOT, "a.txt"), is_directory=False),
                ScannedEntry(os.path.join(_ROOT, "b.txt"), is_directory=False),
            ],
            id="dirs-before-files-order",
        ),
        pytest.param(
            [
                ScannedEntry(os.path.join(_ROOT, "a", "b"), is_directory=True),
                ScannedEntry(os.path.join(_ROOT, ".", ".", "a"), is_directory=True),
            ],
            [],
            [
                ScannedEntry(os.path.join(_ROOT, ".", ".", "a"), is_directory=True),
                ScannedEntry(os.path.join(_ROOT, "a", "b"), is_directory=True),
            ],
            id="unnormalized-dirs-sorted-by-depth",
        ),
        pytest.param(
            [ScannedEntry(os.path.join(_ROOT, "a.txt"), is_directory=False)],
            [FileDeletedEvent(os.path.join(_ROOT, "a.txt")), FileCreatedEvent(os.path.join(_ROOT, "a.txt"))],
            [ScannedEntry(os.path.join(_ROOT, "a.txt"), is_directory=False)],
            id="delete-and-recreate",
        ),
        pytest.param(
            [ScannedEntry(os.path.join(_ROOT, "t.tmp"), is_directory=False)],
            [FileCreatedEvent(os.path.join(_ROOT, "t.tmp")), FileDeletedEvent(os.path.join(_ROOT, "t.tmp"))],
            [],
            id="transient-create-delete",
        ),
        pytest.param(
            [ScannedEntry(os.path.join(_ROOT, "target.txt"), is_directory=False)],
            [FileMovedEvent(os.path.join(_ROOT, "other.tmp"), os.path.join(_ROOT, "target.txt"))],
            [ScannedEntry(os.path.join(_ROOT, "other.tmp"), is_directory=False)],
            id="replace-dest-absent",
        ),
        pytest.param(
            [ScannedEntry(os.path.join(_ROOT, "target.txt"), is_directory=False)],
            [
                FileCreatedEvent(os.path.join(_ROOT, "target.txt")),
                FileMovedEvent(os.path.join(_ROOT, "other.tmp"), os.path.join(_ROOT, "target.txt")),
            ],
            [ScannedEntry(os.path.join(_ROOT, "other.tmp"), is_directory=False)],
            id="replace-dest-created-after-arm",
        ),
        pytest.param(
            [ScannedEntry(os.path.join(_ROOT, "target.txt"), is_directory=False)],
            [
                FileDeletedEvent(os.path.join(_ROOT, "target.txt")),
                FileMovedEvent(os.path.join(_ROOT, "other.tmp"), os.path.join(_ROOT, "target.txt")),
            ],
            [
                ScannedEntry(os.path.join(_ROOT, "other.tmp"), is_directory=False),
                ScannedEntry(os.path.join(_ROOT, "target.txt"), is_directory=False),
            ],
            id="replace-dest-deleted-first",
        ),
        pytest.param(
            [ScannedEntry(os.path.join(_ROOT, "a.txt"), is_directory=False)],
            [FileMovedEvent(os.path.join(_OUTSIDE, "a.txt"), os.path.join(_ROOT, "a.txt"))],
            [],
            id="move-from-outside-watch-boundary",
        ),
        pytest.param(
            [
                ScannedEntry(os.path.join(_ROOT, "in_dir"), is_directory=True),
                ScannedEntry(os.path.join(_ROOT, "in_dir", "f.txt"), is_directory=False),
            ],
            [DirMovedEvent(os.path.join(_OUTSIDE, "ext_dir"), os.path.join(_ROOT, "in_dir"))],
            [],
            id="dir-move-from-outside-excludes-descendants",
        ),
        pytest.param(
            [
                ScannedEntry(os.path.join(_ROOT, "new_dir"), is_directory=True),
                ScannedEntry(os.path.join(_ROOT, "new_dir", "f.txt"), is_directory=False),
            ],
            [DirCreatedEvent(os.path.join(_ROOT, "new_dir"))],
            [],
            id="dir-created-excludes-scanned-descendants",
        ),
        pytest.param(
            [
                ScannedEntry(os.path.join(_ROOT, "b"), is_directory=True),
                ScannedEntry(os.path.join(_ROOT, "b", "f.txt"), is_directory=False),
            ],
            [
                DirMovedEvent(os.path.join(_ROOT, "a"), os.path.join(_OUTSIDE, "a")),
                DirMovedEvent(os.path.join(_OUTSIDE, "a"), os.path.join(_ROOT, "b")),
            ],
            [
                ScannedEntry(os.path.join(_ROOT, "a"), is_directory=True),
                ScannedEntry(os.path.join(_ROOT, "a", "f.txt"), is_directory=False),
            ],
            id="dir-moved-out-and-back-different-name",
        ),
        pytest.param(
            [
                ScannedEntry(os.path.join(_ROOT, "final_dir"), is_directory=True),
                ScannedEntry(os.path.join(_ROOT, "final_dir", "f.txt"), is_directory=False),
            ],
            [
                DirCreatedEvent(os.path.join(_ROOT, "tmp_dir")),
                DirMovedEvent(os.path.join(_ROOT, "tmp_dir"), os.path.join(_ROOT, "final_dir")),
            ],
            [],
            id="dir-created-then-moved-excludes-descendants",
        ),
        pytest.param(
            [],
            [
                DirMovedEvent(os.path.join(_ROOT, "a"), os.path.join(_ROOT, "b")),
                DirMovedEvent(os.path.join(_ROOT, "b"), os.path.join(_ROOT, "c")),
                DirMovedEvent(os.path.join(_ROOT, "c"), os.path.join(_OUTSIDE, "c")),
            ],
            [ScannedEntry(os.path.join(_ROOT, "a"), is_directory=True)],
            id="chained-dir-move-exits-watch",
        ),
        pytest.param(
            [
                ScannedEntry(os.path.join(_ROOT, "c"), is_directory=True),
                ScannedEntry(os.path.join(_ROOT, "c", "f.txt"), is_directory=False),
            ],
            [
                DirMovedEvent(os.path.join(_ROOT, "a"), os.path.join(_ROOT, "b")),
                DirMovedEvent(os.path.join(_ROOT, "b"), os.path.join(_ROOT, "c")),
            ],
            [
                ScannedEntry(os.path.join(_ROOT, "a"), is_directory=True),
                ScannedEntry(os.path.join(_ROOT, "a", "f.txt"), is_directory=False),
            ],
            id="chained-dir-moves-no-child-events",
        ),
        pytest.param(
            [
                ScannedEntry(os.path.join(_ROOT, "inc"), is_directory=True),
                ScannedEntry(os.path.join(_ROOT, "inc", "c.txt"), is_directory=False),
            ],
            [
                DirCreatedEvent(os.path.join(_ROOT, "inc"), is_synthetic=False),
                FileCreatedEvent(os.path.join(_ROOT, "inc", "c.txt"), is_synthetic=True),
            ],
            [],
            id="live-synthetic-sub-events",
        ),
        pytest.param([], [DirModifiedEvent(_ROOT)], [], id="excludes-root-modified"),
        pytest.param(
            [ScannedEntry(os.path.join(_ROOT, "foo"), is_directory=True)],
            [
                FileDeletedEvent(os.path.join(_ROOT, "foo")),
                DirCreatedEvent(os.path.join(_ROOT, "foo")),
            ],
            [ScannedEntry(os.path.join(_ROOT, "foo"), is_directory=False)],
            id="file-deleted-replaced-by-dir-preserves-type",
        ),
        pytest.param(
            [
                ScannedEntry(os.path.join(_ROOT, "b"), is_directory=True),
                ScannedEntry(os.path.join(_ROOT, "b", "old.txt"), is_directory=False),
                ScannedEntry(os.path.join(_ROOT, "a"), is_directory=True),
            ],
            [
                DirMovedEvent(os.path.join(_ROOT, "a"), os.path.join(_ROOT, "b")),
                DirCreatedEvent(os.path.join(_ROOT, "a")),
            ],
            [
                ScannedEntry(os.path.join(_ROOT, "a"), is_directory=True),
                ScannedEntry(os.path.join(_ROOT, "a", "old.txt"), is_directory=False),
            ],
            id="dir-moved-away-then-recreated-keeps-old-children",
        ),
        pytest.param(
            [
                ScannedEntry(os.path.join(_ROOT, "a"), is_directory=True),
                ScannedEntry(os.path.join(_ROOT, "b"), is_directory=True),
                ScannedEntry(os.path.join(_ROOT, "b", "new.txt"), is_directory=False),
            ],
            [
                DirMovedEvent(os.path.join(_ROOT, "a"), os.path.join(_ROOT, "b")),
                DirDeletedEvent(os.path.join(_ROOT, "b")),
                DirMovedEvent(os.path.join(_OUTSIDE, "ext"), os.path.join(_ROOT, "b")),
            ],
            [ScannedEntry(os.path.join(_ROOT, "a"), is_directory=True)],
            id="dir-moved-deleted-then-external-move-in-no-phantom",
        ),
        pytest.param(
            [
                ScannedEntry(os.path.join(_ROOT, "c"), is_directory=True),
                ScannedEntry(os.path.join(_ROOT, "c", "old.txt"), is_directory=False),
            ],
            [
                DirMovedEvent(os.path.join(_ROOT, "a"), os.path.join(_ROOT, "b")),
                DirMovedEvent(os.path.join(_ROOT, "b"), os.path.join(_ROOT, "c")),
                FileMovedEvent(os.path.join(_ROOT, "b", "old.txt"), os.path.join(_ROOT, "c", "old.txt")),
            ],
            [
                ScannedEntry(os.path.join(_ROOT, "a"), is_directory=True),
                ScannedEntry(os.path.join(_ROOT, "a", "old.txt"), is_directory=False),
            ],
            id="chained-dir-moves-rebases-late-child-move-event",
        ),
        pytest.param(
            [],
            [
                DirDeletedEvent(os.path.join(_ROOT, "a")),
                DirDeletedEvent(os.path.join(_ROOT, "a", "sub")),
                FileDeletedEvent(os.path.join(_ROOT, "a", "f.txt")),
            ],
            [
                ScannedEntry(os.path.join(_ROOT, "a"), is_directory=True),
                ScannedEntry(os.path.join(_ROOT, "a", "sub"), is_directory=True),
                ScannedEntry(os.path.join(_ROOT, "a", "f.txt"), is_directory=False),
            ],
            id="parent-dir-deleted-keeps-child-deletes",
        ),
        pytest.param(
            [],
            [
                DirMovedEvent(os.path.join(_ROOT, "a"), ""),
                DirDeletedEvent(os.path.join(_ROOT, "a", "sub"), is_synthetic=True),
                FileDeletedEvent(os.path.join(_ROOT, "a", "f.txt"), is_synthetic=True),
            ],
            [
                ScannedEntry(os.path.join(_ROOT, "a"), is_directory=True),
                ScannedEntry(os.path.join(_ROOT, "a", "sub"), is_directory=True),
                ScannedEntry(os.path.join(_ROOT, "a", "f.txt"), is_directory=False),
            ],
            id="unmatched-dir-move-out-keeps-synthetic-child-deletes",
        ),
        pytest.param(
            [],
            [
                DirMovedEvent(os.path.join(_ROOT, "a"), os.path.join(_ROOT, "b")),
                FileCreatedEvent(os.path.join(_ROOT, "b", "new.txt")),
                DirMovedEvent(os.path.join(_ROOT, "b"), os.path.join(_ROOT, "c")),
                FileMovedEvent(os.path.join(_ROOT, "c", "new.txt"), os.path.join(_ROOT, "d", "new.txt")),
            ],
            [ScannedEntry(os.path.join(_ROOT, "a"), is_directory=True)],
            id="intermediate-file-created-blocks-trace",
        ),
        pytest.param(
            [
                ScannedEntry(os.path.join(_ROOT, "b"), is_directory=True),
                ScannedEntry(os.path.join(_ROOT, "b", "x.txt"), is_directory=False),
            ],
            [
                DirCreatedEvent(os.path.join(_ROOT, "b")),
                FileCreatedEvent(os.path.join(_ROOT, "b", "x.txt")),
                FileDeletedEvent(os.path.join(_ROOT, "b", "x.txt")),
                DirDeletedEvent(os.path.join(_ROOT, "b")),
                DirMovedEvent(os.path.join(_ROOT, "a"), os.path.join(_ROOT, "b")),
            ],
            [
                ScannedEntry(os.path.join(_ROOT, "a"), is_directory=True),
                ScannedEntry(os.path.join(_ROOT, "a", "x.txt"), is_directory=False),
            ],
            id="transient-dest-entry-does-not-drop-moved-in",
        ),
    ],
)
def test_reconcile_cases(
    scanned: list[ScannedEntry],
    live: list[FileSystemEvent],
    expected: list[ScannedEntry],
) -> None:
    assert reconcile_startup_events(scanned, live, root_path=_ROOT) == expected


def test_scan_modes_and_cancel(tmp_path: Path) -> None:
    sub = tmp_path / "sub"
    sub.mkdir()
    top = tmp_path / "top.txt"
    nested = sub / "nested.txt"
    top.write_text("1")
    nested.write_text("2")

    assert {e.path for e in scan_existing_paths(ObservedWatch(str(tmp_path), recursive=False))} == {str(sub), str(top)}
    rec = scan_existing_paths(ObservedWatch(str(tmp_path), recursive=True))
    assert [e.is_directory for e in rec] == [True, False, False]
    assert {e.path for e in rec} == {str(sub), str(top), str(nested)}
    assert scan_existing_paths(ObservedWatch(str(top), recursive=False)) == [ScannedEntry(str(top), is_directory=False)]

    cancel = threading.Event()
    cancel.set()
    assert scan_existing_paths(ObservedWatch(str(tmp_path), recursive=True), cancel) == []


@pytest.mark.skipif(not hasattr(os, "symlink"), reason="symlinks not supported")
def test_scan_symlink_cycle_safe(tmp_path: Path) -> None:
    sub = tmp_path / "sub"
    sub.mkdir()
    (sub / "f.txt").write_text("x")
    try:
        os.symlink(str(tmp_path), str(sub / "loop"))
    except OSError:
        pytest.skip("symlink creation not permitted")

    entries = scan_existing_paths(ObservedWatch(str(tmp_path), recursive=True, follow_symlink=True))
    assert any(e.path == str(sub / "f.txt") for e in entries)

    # Real symlinked watch root integration test.
    real_dir = tmp_path / "real_root"
    real_dir.mkdir()
    (real_dir / "pre.txt").write_text("hi")
    link_dir = tmp_path / "link_root"
    try:
        os.symlink(str(real_dir), str(link_dir))
    except OSError:
        return

    obs = Observer(timeout=0.1)
    h = _RecordingHandler()
    obs.schedule(h, str(link_dir), recursive=True, follow_symlink=True, emit_existing=True)
    obs.start()
    try:
        assert h.wait_for(
            lambda evs: any(e.is_synthetic and os.path.basename(os.fsdecode(e.src_path)) == "pre.txt" for e in evs)
        )
        assert not obs._startup_syncs  # noqa: SLF001
    finally:
        obs.stop()
        obs.join()


def test_dynamic_schedule_window(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Blocked dispatcher with a pre-registration event already sitting in event_queue,
    # PLUS an event queued right after registration before _launch_startup_sync runs:
    # pre-registration event is skipped, post-registration event is never lost.
    existing = tmp_path / "existing.txt"
    existing.write_text("1")
    pre_event_file = tmp_path / "before.txt"
    mid_event_file = tmp_path / "between_reg_and_launch.txt"
    post_event_file = tmp_path / "after.txt"

    block_dispatcher = threading.Event()
    dispatcher_blocked = threading.Event()

    class _BlockingHandler(_RecordingHandler):
        def on_any_event(self, event: FileSystemEvent) -> None:
            super().on_any_event(event)
            if os.path.basename(os.fsdecode(event.src_path)) == "trigger.txt":
                dispatcher_blocked.set()
                block_dispatcher.wait(timeout=5.0)

    observer = BaseObserver(_ControllableEmitter, timeout=0.05)
    h1 = _BlockingHandler()
    watch = observer.schedule(h1, str(tmp_path), emit_existing=False)
    observer.start()
    try:
        emitter = observer._emitter_for_watch[watch]  # noqa: SLF001
        emitter.queue_event(FileCreatedEvent(str(tmp_path / "trigger.txt")))
        assert dispatcher_blocked.wait(timeout=5.0)

        # Inject a post-registration event *before* _launch_startup_sync runs.
        orig_launch = observer._launch_startup_sync  # noqa: SLF001

        def _launch_with_mid_event(sync_state: object) -> None:
            emitter.queue_event(FileCreatedEvent(str(mid_event_file)))
            orig_launch(sync_state)  # type: ignore[arg-type]

        monkeypatch.setattr(observer, "_launch_startup_sync", _launch_with_mid_event)

        # Queue a pre-registration event while dispatcher is blocked, THEN schedule h2.
        emitter.queue_event(FileCreatedEvent(str(pre_event_file)))
        h2 = _RecordingHandler()
        observer.schedule(h2, str(tmp_path), emit_existing=True)
        emitter.queue_event(FileCreatedEvent(str(post_event_file)))

        block_dispatcher.set()
        assert h2.wait_for(lambda evs: any(e.src_path == str(post_event_file) for e in evs))
        h2_paths = [e.src_path for e in h2.events]
        assert str(existing) in h2_paths
        assert str(mid_event_file) in h2_paths
        assert str(post_event_file) in h2_paths
        assert str(pre_event_file) not in h2_paths
    finally:
        block_dispatcher.set()
        observer.stop()
        observer.join()


def test_filter_and_bytes_watch(tmp_path: Path) -> None:
    sub = tmp_path / "sub"
    sub.mkdir()
    src = tmp_path / "step0.tmp"
    dest = tmp_path / "step0.final"
    dest.write_text("data")

    observer = BaseObserver(_ControllableEmitter, timeout=0.05, on_flush=[FileMovedEvent(str(src), str(dest))])
    handler = _RecordingHandler()
    watch = observer.schedule(
        handler,
        str(tmp_path),
        recursive=True,
        event_filter=[FileCreatedEvent],
        emit_existing=True,
    )
    observer.start()
    try:
        assert handler.wait_for(lambda evs: len(evs) == 1)
        assert isinstance(handler.events[0], FileCreatedEvent)
        assert handler.events[0].is_synthetic is True
        assert handler.events[0].src_path == str(src)
        assert not observer._startup_syncs  # noqa: SLF001

        # Post-sync events outside event_filter must be dropped again.
        emitter = observer._emitter_for_watch[watch]  # noqa: SLF001
        emitter.queue_event(FileMovedEvent(str(src), str(dest)))
        live_ok = tmp_path / "after.txt"
        emitter.queue_event(FileCreatedEvent(str(live_ok)))
        assert handler.wait_for(lambda evs: any(e.src_path == str(live_ok) for e in evs))
        assert all(isinstance(e, FileCreatedEvent) for e in handler.events)
    finally:
        observer.stop()
        observer.join()

    # Bytes watch_path must not crash PatternMatchingEventHandler.
    matched: list[FileSystemEvent] = []
    pmh = PatternMatchingEventHandler(patterns=["*.txt"])
    pmh.on_created = matched.append  # type: ignore[method-assign]
    ev = FileCreatedEvent(b"/path/test.txt")
    ev.watch_path = b"/path"  # type: ignore[attr-defined]
    pmh.dispatch(ev)
    assert len(matched) == 1


def test_handler_isolation(tmp_path: Path) -> None:
    existing = tmp_path / "existing.txt"
    existing.write_text("hi")
    live_file = tmp_path / "live.txt"

    gate = threading.Event()
    observer = BaseObserver(
        _ControllableEmitter,
        timeout=0.05,
        on_flush=[FileCreatedEvent(str(live_file))],
        flush_gate=gate,
    )
    h_plain = _RecordingHandler()
    h_keep = _RecordingHandler()
    h_drop = _RecordingHandler()
    watch = observer.schedule(h_plain, str(tmp_path), emit_existing=False)
    observer.schedule(h_keep, str(tmp_path), emit_existing=True)
    observer.schedule(h_drop, str(tmp_path), emit_existing=True)

    # Scheduling before start() must not spawn worker threads yet.
    assert all(s.worker is None and not s.started for s in observer._startup_syncs[watch])  # noqa: SLF001

    observer.start()
    try:
        observer.remove_handler_for_watch(h_drop, watch)
        gate.set()
        assert h_keep.wait_for(lambda evs: len(evs) == 2)
        assert h_plain.wait_for(lambda evs: len(evs) == 1)
        assert h_drop.events == []
        assert [e.src_path for e in h_plain.events] == [str(live_file)]
        assert [e.src_path for e in h_keep.events] == [str(existing), str(live_file)]
        assert h_keep.events[0].is_synthetic is True
        assert h_keep.events[1].is_synthetic is False
        assert not observer._startup_syncs  # noqa: SLF001

        # Steady-state delete + recreate (e.g. hardlink relink or os.replace) is never swallowed.
        emitter = observer._emitter_for_watch[watch]  # noqa: SLF001
        emitter.queue_event(FileDeletedEvent(str(existing)))
        emitter.queue_event(FileCreatedEvent(str(existing)))
        assert h_keep.wait_for(
            lambda evs: (
                any(e.src_path == str(existing) and isinstance(e, FileDeletedEvent) for e in evs)
                and any(
                    e.src_path == str(existing) and isinstance(e, FileCreatedEvent) and not e.is_synthetic for e in evs
                )
            )
        )
    finally:
        gate.set()
        observer.stop()
        observer.join()


@pytest.mark.parametrize(
    ("mode", "expected_exc", "expected_recoverable"),
    [
        pytest.param("scan", PermissionError, False, id="scan-failure"),
        pytest.param("flush", TimeoutError, True, id="flush-failure"),
    ],
)
def test_failed_sync_replays_live(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
    expected_exc: type[Exception],
    *,
    expected_recoverable: bool,
) -> None:
    live_file = tmp_path / "live.txt"
    (tmp_path / "existing.txt").write_text("x")
    emitter_kwargs: dict[str, object] = {}

    if mode == "scan":

        def _boom(*_args: object, **_kwargs: object) -> list[ScannedEntry]:
            raise PermissionError("simulated scan failure")

        monkeypatch.setattr(obs_api, "scan_existing_paths", _boom)
    else:
        emitter_kwargs["on_flush"] = [FileCreatedEvent(str(live_file))]
        emitter_kwargs["flush_error"] = TimeoutError("simulated flush timeout")

    observer = BaseObserver(_ControllableEmitter, timeout=0.05, **emitter_kwargs)
    handler = _RecordingHandler()
    watch = observer.schedule(handler, str(tmp_path), emit_existing=True)
    observer.start()
    try:
        if mode == "scan":
            observer._emitter_for_watch[watch].queue_event(FileCreatedEvent(str(live_file)))  # noqa: SLF001
        assert handler.wait_for(lambda evs: any(e.src_path == str(live_file) for e in evs))
        assert all(not e.is_synthetic for e in handler.events)
        assert not observer._startup_syncs  # noqa: SLF001
        assert len(handler.errors) == 1
        err_event, err_exc, err_source, err_watch, err_rec, err_thread = handler.errors[0]
        assert err_event is None
        assert isinstance(err_exc, expected_exc)
        assert err_source is ExceptionSource.OBSERVER
        assert err_watch == watch
        assert err_rec is expected_recoverable
        assert err_thread is observer
        assert observer.exceptions == {}
    finally:
        observer.stop()
        observer.join()


def test_cancel_during_flush(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("1")
    entered = threading.Event()
    gate = threading.Event()

    observer = BaseObserver(_ControllableEmitter, timeout=0.05, flush_entered=entered, flush_gate=gate)
    handler = _RecordingHandler()
    watch = observer.schedule(handler, str(tmp_path), emit_existing=True)
    observer.start()
    try:
        assert entered.wait(timeout=5.0)
        emitter = observer._emitter_for_watch[watch]  # noqa: SLF001
        worker = observer._startup_syncs[watch][0].worker  # noqa: SLF001
        assert worker is not None

        # Removing the last target handler immediately releases sync state and filter bypass.
        observer.remove_handler_for_watch(handler, watch)
        assert not observer._startup_syncs  # noqa: SLF001
        assert emitter._unfiltered_sync_count == 0  # noqa: SLF001
        assert handler not in observer._handlers.get(watch, ())  # noqa: SLF001

        gate.set()
        worker.join(timeout=5.0)
        assert not worker.is_alive()
        assert handler.events == []
    finally:
        gate.set()
        observer.stop()
        observer.join()

    # Two overlapping syncs: verify _unfiltered_sync_count ref-counting (2 -> 1 -> 0).
    entered2 = threading.Event()
    gate2 = threading.Event()
    obs2 = BaseObserver(_ControllableEmitter, timeout=0.05, flush_entered=entered2, flush_gate=gate2)
    h1 = _RecordingHandler()
    h2 = _RecordingHandler()
    w2 = obs2.schedule(h1, str(tmp_path), emit_existing=True)
    obs2.schedule(h2, str(tmp_path), emit_existing=True)
    em2 = obs2._emitter_for_watch[w2]  # noqa: SLF001
    assert em2._unfiltered_sync_count == 2  # noqa: SLF001
    obs2.start()
    workers2: list[threading.Thread] = []
    try:
        assert entered2.wait(timeout=5.0)
        deadline = time.monotonic() + 5.0
        while len(workers2) < 2 and time.monotonic() < deadline:
            with obs2._lock:  # noqa: SLF001
                workers2 = [s.worker for s in obs2._startup_syncs.get(w2, ()) if s.worker is not None]  # noqa: SLF001
            if len(workers2) < 2:
                time.sleep(0.005)
        assert len(workers2) == 2
        obs2.remove_handler_for_watch(h1, w2)
        assert em2._unfiltered_sync_count == 1  # noqa: SLF001
        gate2.set()
        assert h2.wait_for(lambda evs: len(evs) == 1)
        assert em2._unfiltered_sync_count == 0  # noqa: SLF001
        assert h1.events == []
    finally:
        gate2.set()
        obs2.stop()
        obs2.join()
        for worker in workers2:
            worker.join(timeout=5.0)
            assert not worker.is_alive()


def test_polling_barrier_window(tmp_path: Path) -> None:
    # Verify files created/deleted between on_thread_start() snapshot and first poll
    # are delivered after the synthetic snapshot, not lost.
    pre_keep = tmp_path / "keep.txt"
    pre_del = tmp_path / "del.txt"
    pre_keep.write_text("1")
    pre_del.write_text("2")

    observer = PollingObserver(timeout=0.05)
    handler = _RecordingHandler()
    observer.schedule(handler, str(tmp_path), emit_existing=True)
    observer.start()
    try:
        # Mutate immediately after start() (initial snapshot already captured in on_thread_start).
        pre_del.unlink()
        added = tmp_path / "added.txt"
        added.write_text("3")

        assert handler.wait_for(
            lambda evs: (
                any(e.src_path == str(added) and isinstance(e, FileCreatedEvent) for e in evs)
                and any(e.src_path == str(pre_del) and isinstance(e, FileDeletedEvent) for e in evs)
            )
        )
        synthetic_paths = {e.src_path for e in handler.events if e.is_synthetic}
        assert synthetic_paths == {str(pre_keep), str(pre_del)}
        # Synthetic events precede subsequent live mutations.
        first_live_idx = next(i for i, e in enumerate(handler.events) if not e.is_synthetic)
        last_syn_idx = max(i for i, e in enumerate(handler.events) if e.is_synthetic)
        assert last_syn_idx < first_live_idx
    finally:
        observer.stop()
        observer.join()


def test_polling_dynamic_and_vfs(tmp_path: Path) -> None:
    sub = tmp_path / "sub"
    sub.mkdir()
    f1 = tmp_path / "f1.txt"
    f1.write_text("1")
    f2 = sub / "f2.txt"
    f2.write_text("2")

    observer = PollingObserver(timeout=0.05)
    h1 = _RecordingHandler()
    observer.schedule(h1, str(tmp_path), recursive=True, emit_existing=True)
    observer.start()
    try:
        assert h1.wait_for(lambda evs: len(evs) >= 3)
        assert isinstance(h1.events[0], DirCreatedEvent)
        assert {e.src_path for e in h1.events[:3]} == {str(sub), str(f1), str(f2)}
        assert all(e.is_synthetic for e in h1.events[:3])

        f3 = tmp_path / "f3.txt"
        f3.write_text("3")
        assert h1.wait_for(lambda evs: any(e.src_path == str(f3) and not e.is_synthetic for e in evs))

        # Dynamic registration copies in-memory snapshot under PollingEmitter._lock.
        h2 = _RecordingHandler()
        observer.schedule(h2, str(tmp_path), recursive=True, emit_existing=True)
        assert h2.wait_for(lambda evs: len(evs) >= 4)
        assert {e.src_path for e in h2.events[:4]} == {str(sub), str(f1), str(f2), str(f3)}
        assert all(e.is_synthetic for e in h2.events[:4])
        assert not observer._startup_syncs  # noqa: SLF001
    finally:
        observer.stop()
        observer.join()

    # PollingObserverVFS uses its custom listdir/stat without calling scan_existing_paths.
    calls = 0

    def _custom_listdir(path: str | None) -> Iterator[os.DirEntry[str]]:
        nonlocal calls
        calls += 1
        return os.scandir(path)

    vfs = PollingObserverVFS(stat=os.stat, listdir=_custom_listdir, polling_interval=0.05)
    h_vfs = _RecordingHandler()
    with patch.object(obs_api, "scan_existing_paths", side_effect=AssertionError("unexpected os walk")):
        vfs.schedule(h_vfs, str(tmp_path), recursive=False, emit_existing=True)
        vfs.start()
        try:
            assert h_vfs.wait_for(lambda evs: len(evs) >= 3)
            assert calls >= 1
            assert all(isinstance(e, (DirCreatedEvent, FileCreatedEvent)) and e.is_synthetic for e in h_vfs.events[:3])
        finally:
            vfs.stop()
            vfs.join()


def test_native_emit_existing(tmp_path: Path) -> None:
    sub = tmp_path / "sub"
    sub.mkdir()
    existing = tmp_path / "existing.txt"
    existing.write_text("v1")
    nested = sub / "nested.txt"
    nested.write_text("v1")

    observer = Observer(timeout=0.1)
    handler = _RecordingHandler()
    watch = observer.schedule(handler, str(tmp_path), recursive=True, emit_existing=True)
    observer.start()
    try:
        assert handler.wait_for(
            lambda evs: {e.src_path for e in evs if e.is_synthetic} == {str(sub), str(existing), str(nested)}
        )
        assert not observer._startup_syncs  # noqa: SLF001

        emitter = observer._emitter_for_watch[watch]  # noqa: SLF001
        live = tmp_path / "live.txt"
        live.write_text("hello")
        emitter.flush()
        assert handler.wait_for(
            lambda evs: any(e.src_path == str(live) and isinstance(e, FileCreatedEvent) for e in evs)
        )
        live.unlink()
        emitter.flush()
        assert handler.wait_for(
            lambda evs: any(e.src_path == str(live) and isinstance(e, FileDeletedEvent) for e in evs)
        )
    finally:
        observer.stop()
        observer.join()


def test_curdir_observer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    sub = tmp_path / "sub"
    sub.mkdir()
    (tmp_path / "root.txt").write_text("1")
    (sub / "nested.txt").write_text("2")

    monkeypatch.chdir(tmp_path)
    obs = PollingObserver(timeout=0.05)
    handler = _RecordingHandler()
    obs.schedule(handler, ".", recursive=True, emit_existing=True)
    obs.start()
    try:
        assert handler.wait_for(
            lambda evs: (
                {e.src_path for e in evs if e.is_synthetic}
                == {os.path.join(".", "sub"), os.path.join(".", "root.txt"), os.path.join(".", "sub", "nested.txt")}
            )
        )
    finally:
        obs.stop()
        obs.join()


def test_symlink_root_no_follow(tmp_path: Path) -> None:
    real_root = tmp_path / "real"
    real_root.mkdir()
    (real_root / "pre.txt").write_text("1")
    link_root = tmp_path / "link"
    try:
        link_root.symlink_to(real_root, target_is_directory=True)
    except (NotImplementedError, OSError):
        pytest.skip("Symlinks require elevated privileges on this platform")

    live_created = real_root / "during_scan.txt"
    entered = threading.Event()
    gate = threading.Event()

    class _SymlinkRootEmitter(_ControllableEmitter):
        def flush(self) -> None:
            entered.set()
            gate.wait(timeout=5.0)
            self.queue_event(FileCreatedEvent(str(live_created)))

    observer = BaseObserver(_SymlinkRootEmitter, timeout=0.05)
    handler = _RecordingHandler()
    observer.schedule(handler, str(link_root), recursive=True, follow_symlink=False, emit_existing=True)
    observer.start()
    try:
        assert entered.wait(timeout=5.0)
        live_created.write_text("2")
        gate.set()
        assert handler.wait_for(lambda evs: any(e.src_path == str(live_created) for e in evs))
        assert [e.src_path for e in handler.events if e.is_synthetic] == [str(link_root / "pre.txt")]
        assert [e for e in handler.events if os.path.basename(e.src_path) == "during_scan.txt"] == [
            FileCreatedEvent(str(live_created))
        ]
    finally:
        gate.set()
        observer.stop()
        observer.join()


def test_stop_drain_startup_sync(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    live_del = tmp_path / "pre.txt"
    live_del.write_text("1")

    scan_entered = threading.Event()
    scan_gate = threading.Event()
    flush_running: list[bool] = []
    orig_scan = obs_api.scan_existing_paths

    def _gated_scan(watch: ObservedWatch, cancel_event: threading.Event | None = None) -> list[ScannedEntry]:
        scan_entered.set()
        scan_gate.wait(timeout=5.0)
        return orig_scan(watch, cancel_event)

    class _FlushChecksAliveEmitter(_ControllableEmitter):
        def flush(self) -> None:
            flush_running.append(self.should_keep_running())
            self.queue_event(FileDeletedEvent(str(live_del)))

    monkeypatch.setattr(obs_api, "scan_existing_paths", _gated_scan)

    # stop(drain=True) finishes scan + emitter.flush() BEFORE stopping emitters.
    obs1 = BaseObserver(_FlushChecksAliveEmitter, timeout=0.05)
    h1 = _RecordingHandler()

    def _release() -> None:
        time.sleep(0.05)
        scan_gate.set()

    releaser = threading.Thread(target=_release, daemon=True)
    obs1.start()
    try:
        obs1.schedule(h1, str(tmp_path), recursive=True, emit_existing=True)
        assert scan_entered.wait(timeout=5.0)
        releaser.start()
        obs1.stop(drain=True)
        obs1.join()
        assert obs1.drain_completed is True
        assert flush_running == [True]
        assert {type(e) for e in h1.events} == {FileCreatedEvent, FileDeletedEvent}
    finally:
        scan_gate.set()
        if releaser.is_alive():
            releaser.join(timeout=5.0)
        if obs1.is_alive():
            obs1.stop()
            obs1.join()

    # drain_timeout expires while worker is still scanning -> drain_completed is False.
    scan_entered.clear()
    scan_gate.clear()
    obs2 = BaseObserver(_ControllableEmitter, timeout=0.05)
    obs2.start()
    worker2: threading.Thread | None = None
    try:
        w2 = obs2.schedule(_RecordingHandler(), str(tmp_path), recursive=True, emit_existing=True)
        worker2 = obs2._startup_syncs[w2][0].worker  # noqa: SLF001
        assert scan_entered.wait(timeout=5.0)
        obs2.stop(drain=True, drain_timeout=0.05)
        assert obs2.drain_completed is False
    finally:
        scan_gate.set()
        if worker2 is not None:
            worker2.join(timeout=5.0)
        obs2.stop()
        obs2.join()


@pytest.mark.parametrize(
    ("path", "root", "resolved_root", "expected"),
    [
        pytest.param(
            os.path.join("sub", "file.txt"),
            os.path.join(os.sep, "abs"),
            ".",
            os.path.join(os.sep, "abs", "sub", "file.txt"),
            id="curdir",
        ),
        pytest.param(
            "//tmp/dir/file",
            "/real",
            "/tmp/dir",
            "/real/file",
            id="posix-leading-double-slash",
            marks=pytest.mark.skipif(platform.is_windows(), reason="POSIX leading // semantics"),
        ),
    ],
)
def test_remap_to_root_edge_cases(path: str, root: str, resolved_root: str, expected: str) -> None:
    assert _remap_to_root(path, root, root, resolved_root, resolved_root) == expected


@pytest.mark.parametrize(
    ("scanned", "live", "root_path", "resolved_root_path", "expected"),
    [
        pytest.param(
            [ScannedEntry(os.path.join("/var", "watched", "new.txt"), is_directory=False)],
            [FileCreatedEvent(os.path.join("/private", "var", "watched", "new.txt"))],
            os.path.join("/var", "watched"),
            os.path.join("/private", "var", "watched"),
            [],
            id="dedup-live-under-resolved-root",
        ),
        pytest.param(
            [
                ScannedEntry(os.path.join(".", "sub"), is_directory=True),
                ScannedEntry(os.path.join(".", "root.txt"), is_directory=False),
                ScannedEntry(os.path.join("..", "outside.txt"), is_directory=False),
            ],
            [
                FileMovedEvent(os.path.join(".", "deleted.txt"), ""),
                DirMovedEvent("", os.path.join(".", "ext_dir")),
                FileCreatedEvent(os.path.join(".", "ext_dir", "new.txt")),
            ],
            ".",
            "/tmp/watched",
            [
                ScannedEntry(os.path.join(".", "sub"), is_directory=True),
                ScannedEntry(os.path.join(".", "deleted.txt"), is_directory=False),
                ScannedEntry(os.path.join(".", "root.txt"), is_directory=False),
            ],
            id="curdir-empty-endpoints-and-escape",
        ),
        pytest.param(
            [ScannedEntry(os.path.join(os.sep, "private", "var", "watched", "new", "file.txt"), is_directory=False)],
            [
                DirMovedEvent(
                    os.path.join(os.sep, "var", "watched", "old"),
                    os.path.join(os.sep, "var", "watched", "new"),
                )
            ],
            os.path.join(os.sep, "var", "watched"),
            os.path.join(os.sep, "private", "var", "watched"),
            [
                ScannedEntry(os.path.join(os.sep, "var", "watched", "old"), is_directory=True),
                ScannedEntry(os.path.join(os.sep, "var", "watched", "old", "file.txt"), is_directory=False),
            ],
            id="remap-scanned-before-trace",
        ),
    ],
)
def test_reconcile_resolved_root(
    scanned: list[ScannedEntry],
    live: list[FileSystemEvent],
    root_path: str,
    resolved_root_path: str,
    expected: list[ScannedEntry],
) -> None:
    assert (
        reconcile_startup_events(scanned, live, root_path=root_path, resolved_root_path=resolved_root_path) == expected
    )


def test_scan_resolve_symlinks(tmp_path: Path) -> None:
    target = tmp_path / "target"
    target.mkdir()
    watch = ObservedWatch(str(target), recursive=False, follow_symlink=True)
    watch.is_file = True
    assert scan_existing_paths(watch) == []

    if not platform.is_windows():
        real_parent = tmp_path / "b"
        real_sub = real_parent / "c"
        real_sub.mkdir(parents=True)
        link = tmp_path / "link"
        try:
            link.symlink_to(real_sub)
        except OSError:
            pytest.skip("symlink creation not permitted")
        assert resolve_path(str(link / ".." / "file.txt"), follow_symlink=True) == os.path.realpath(
            str(real_parent / "file.txt")
        )


def test_failed_worker_start(tmp_path: Path) -> None:
    observer = BaseObserver(_ControllableEmitter, timeout=0.05)
    existing_handler = _RecordingHandler()
    handler = _RecordingHandler()
    watch = observer.schedule(existing_handler, str(tmp_path), emit_existing=False)
    observer.start()
    try:
        emitter = observer._emitter_for_watch[watch]  # noqa: SLF001
        with (
            patch.object(threading.Thread, "start", side_effect=RuntimeError("no threads")),
            pytest.raises(RuntimeError, match="no threads"),
        ):
            observer.schedule(handler, str(tmp_path), emit_existing=True)
        assert not observer._startup_syncs  # noqa: SLF001
        assert emitter._unfiltered_sync_count == 0  # noqa: SLF001
        assert handler not in observer._handlers.get(watch, ())  # noqa: SLF001
    finally:
        observer.stop()
        observer.join()
