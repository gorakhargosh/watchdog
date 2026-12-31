from __future__ import annotations

import logging
import threading
import time
from pathlib import Path
from threading import Event
from typing import TYPE_CHECKING, Any
from unittest.mock import Mock, patch

import pytest

from watchdog.events import (
    DirModifiedEvent,
    EventsLostEvent,
    FileModifiedEvent,
    FileMovedEvent,
    FileOpenedEvent,
    FileSystemEventHandler,
    LoggingEventHandler,
    PatternMatchingEventHandler,
)
from watchdog.observers.api import BaseObserver, EventDispatcher, EventEmitter, EventQueue, ObservedWatch

if TYPE_CHECKING:
    from watchdog.events import FileSystemEvent
    from watchdog.utils import Seconds


def test_observer_constructor():
    ObservedWatch(Path("/foobar"), recursive=True)


def test_observer__eq__():
    watch1 = ObservedWatch("/foobar", recursive=True)
    watch2 = ObservedWatch("/foobar", recursive=True)
    watch_ne1 = ObservedWatch("/foo", recursive=True)
    watch_ne2 = ObservedWatch("/foobar", recursive=False)

    assert watch1 == watch2
    assert watch1.__eq__(watch2)
    assert not watch1.__eq__(watch_ne1)
    assert not watch1.__eq__(watch_ne2)


def test_observer__ne__():
    watch1 = ObservedWatch("/foobar", recursive=True)
    watch2 = ObservedWatch("/foobar", recursive=True)
    watch_ne1 = ObservedWatch("/foo", recursive=True)
    watch_ne2 = ObservedWatch("/foobar", recursive=False)

    assert not watch1.__ne__(watch2)
    assert watch1.__ne__(watch_ne1)
    assert watch1.__ne__(watch_ne2)


def test_observer__eq__ignores_follow_symlink():
    """Two watches that differ only in ``follow_symlink`` must not compare equal.

    ``ObservedWatch.key`` used to build its tuple from ``path``, ``is_recursive`` and
    ``event_filter`` only, omitting ``follow_symlink`` even though the latter is a
    real constructor parameter stored on the instance. ``event_filter`` was
    deliberately added to the key so that two watches on the same path with
    different filters stay independent; ``follow_symlink`` should get the same
    treatment, otherwise scheduling the same path twice with different
    ``follow_symlink`` values collapses onto a single watch (see
    ``test_observer_schedule_respects_second_follow_symlink`` below for the
    resulting observer-level bug).
    """
    watch_no_follow = ObservedWatch("/foobar", recursive=True, follow_symlink=False)
    watch_follow = ObservedWatch("/foobar", recursive=True, follow_symlink=True)

    assert watch_no_follow != watch_follow
    assert hash(watch_no_follow) != hash(watch_follow)


def test_observer_schedule_respects_second_follow_symlink():
    """A second ``schedule()`` call for the same path must honor its own follow_symlink.

    Because ``ObservedWatch`` equality used to ignore ``follow_symlink``, scheduling
    "/foobar" with ``follow_symlink=False`` and then again with
    ``follow_symlink=True`` makes the second watch compare equal to the first.
    ``BaseObserver.schedule()`` then treats an emitter as already existing for it
    and never creates one for the ``follow_symlink=True`` request: the emitter
    actually reachable from the returned watch still reports
    ``follow_symlink=False``, silently dropping the caller's request.
    """
    observer = BaseObserver(EventEmitter)
    handler = LoggingEventHandler()

    watch_no_follow = observer.schedule(handler, "/foobar", recursive=True, follow_symlink=False)
    watch_follow = observer.schedule(handler, "/foobar", recursive=True, follow_symlink=True)

    assert len(observer.emitters) == 2
    assert not observer._emitter_for_watch[watch_no_follow].watch.follow_symlink  # noqa: SLF001
    assert observer._emitter_for_watch[watch_follow].watch.follow_symlink  # noqa: SLF001


def test_observer__repr__():
    observed_watch = ObservedWatch("/foobar", recursive=True)
    repr_str = "<ObservedWatch: path='/foobar', is_recursive=True>"
    assert observed_watch.__repr__() == repr(observed_watch)
    assert repr(observed_watch) == repr_str

    observed_watch = ObservedWatch("/foobar", recursive=False, event_filter=[FileOpenedEvent, FileModifiedEvent])
    repr_str = "<ObservedWatch: path='/foobar', is_recursive=False, event_filter=FileModifiedEvent|FileOpenedEvent>"
    assert observed_watch.__repr__() == repr(observed_watch)
    assert repr(observed_watch) == repr_str


def test_schedule_with_one_shot_event_filter(tmp_path: Path) -> None:
    observer = BaseObserver(EventEmitter)
    watch = observer.schedule(FileSystemEventHandler(), tmp_path, event_filter=iter([FileModifiedEvent]))
    emitter = next(iter(observer.emitters))
    event = FileModifiedEvent(str(tmp_path / "example.txt"))

    emitter.queue_event(FileOpenedEvent(event.src_path))
    emitter.queue_event(event)

    assert observer.event_queue.get_nowait() == (event, watch)
    assert observer.event_queue.empty()


def test_event_emitter():
    event_queue = EventQueue()
    watch = ObservedWatch("/foobar", recursive=True)
    event_emitter = EventEmitter(event_queue, watch, timeout=1)
    event_emitter.queue_event(FileModifiedEvent("/foobar/blah"))


def test_event_dispatcher():
    event = FileModifiedEvent("/foobar")
    watch = ObservedWatch("/path", recursive=True)

    class TestableEventDispatcher(EventDispatcher):
        def dispatch_event(self, event, watch):
            assert True

    event_dispatcher = TestableEventDispatcher()
    event_dispatcher.event_queue.put((event, watch))
    event_dispatcher.start()
    time.sleep(1)
    event_dispatcher.stop()
    event_dispatcher.join()


@pytest.mark.parametrize("callback", ["on_any_event", "on_modified"])
def test_dispatch_calls_exception_hook(callback):
    event = FileModifiedEvent("/foobar")
    failure = RuntimeError("handler failed")
    handler = FileSystemEventHandler()
    hook = Mock()
    with patch.object(handler, callback, side_effect=failure), patch.object(handler, "on_exception", hook):
        handler.dispatch(event)
    hook.assert_called_once_with(event, failure)


@pytest.mark.parametrize(
    ("method", "event"),
    [
        ("on_events_lost", EventsLostEvent("/foobar", is_directory=True)),
        ("is_ignored", FileModifiedEvent("/foobar/file.txt")),
    ],
)
def test_pattern_matching_dispatch_calls_exception_hook(method, event):
    failure = RuntimeError("matching dispatch failed")
    handler = PatternMatchingEventHandler()
    hook = Mock()
    with patch.object(handler, method, side_effect=failure), patch.object(handler, "on_exception", hook):
        handler.dispatch(event)
    hook.assert_called_once_with(event, failure)


def test_dispatch_default_exception_logging_and_base_exception(caplog):
    failure = RuntimeError("boom")
    handler = FileSystemEventHandler()
    event = FileModifiedEvent("/foobar/default")

    with (
        caplog.at_level(logging.ERROR, logger="watchdog.events"),
        patch.object(handler, "on_modified", side_effect=failure),
    ):
        handler.dispatch(event)

    assert len(caplog.records) == 1
    assert caplog.records[0].exc_info is not None
    assert caplog.records[0].exc_info[1] is failure

    observer = BaseObserver(EventEmitter)
    watch = observer.schedule(handler, "/foobar")
    observer.event_queue.put((event, watch))
    with (
        patch.object(handler, "on_modified", side_effect=KeyboardInterrupt),
        patch.object(handler, "on_exception") as hook,
        pytest.raises(KeyboardInterrupt),
    ):
        observer.dispatch_events(observer.event_queue)
    hook.assert_not_called()
    assert observer.event_queue.unfinished_tasks == 0


def test_dispatch_events_continues_after_exception_hook_failure(caplog):
    first = FileModifiedEvent("/foobar/first")
    second = FileModifiedEvent("/foobar/second")
    observer = BaseObserver(EventEmitter)
    handler1, handler2 = LoggingEventHandler(), LoggingEventHandler()
    watch = observer.schedule(handler1, "/foobar")
    observer.add_handler_for_watch(handler2, watch)
    failing, peer = observer._handlers[watch]  # noqa: SLF001
    failure = RuntimeError("handler failed")
    hook_failure = ValueError("hook failed")

    with (
        patch.object(failing, "on_modified", side_effect=[failure, None]),
        patch.object(failing, "on_exception", side_effect=hook_failure) as hook,
        patch.object(peer, "on_modified") as other_callback,
    ):
        for event in (first, second):
            observer.event_queue.put((event, watch))
            observer.dispatch_events(observer.event_queue)
        hook.assert_called_once_with(first, failure)
        assert [call.args[0] for call in other_callback.call_args_list] == [first, second]

    assert observer.event_queue.unfinished_tasks == 0
    assert len(caplog.records) == 1
    assert caplog.records[0].exc_info[1] is hook_failure


def test_observer_basic():
    observer = BaseObserver(EventEmitter)
    handler = LoggingEventHandler()

    watch = observer.schedule(handler, "/foobar", recursive=True)
    observer.add_handler_for_watch(handler, watch)
    observer.add_handler_for_watch(handler, watch)
    observer.remove_handler_for_watch(handler, watch)
    with pytest.raises(KeyError):
        observer.remove_handler_for_watch(handler, watch)
    observer.unschedule(watch)
    with pytest.raises(KeyError):
        observer.unschedule(watch)

    watch = observer.schedule(handler, "/foobar", recursive=True)
    observer.event_queue.put((FileModifiedEvent("/foobar"), watch))
    observer.start()
    time.sleep(1)
    observer.unschedule_all()
    observer.stop()
    observer.join()


def test_observer_marks_every_queued_item_done():
    """The observer must mark both the dispatched event and the stop sentinel done.

    ``BaseObserver.dispatch_events()`` calls ``event_queue.task_done()`` on the
    stop-sentinel path as well as after dispatching. Without the sentinel call a
    caller's ``event_queue.join()`` never returns, and nothing else here notices:
    the other tests only join the *thread*, which stops either way.
    """
    observer = BaseObserver(EventEmitter)
    handler = LoggingEventHandler()

    watch = observer.schedule(handler, "/foobar", recursive=True)
    observer.event_queue.put((FileModifiedEvent("/foobar"), watch))
    observer.start()
    time.sleep(1)
    observer.unschedule_all()
    observer.stop()
    observer.join()

    # Asserted rather than calling event_queue.join(), which would hang the run
    # instead of failing if either task_done() goes missing.
    assert observer.event_queue.unfinished_tasks == 0


def test_stale_event_does_not_resurrect_an_unscheduled_watch():
    """A watch removed by unschedule() must stay removed when a queued event lands.

    ``BaseObserver._handlers`` is a ``defaultdict(set)``, so indexing it in
    ``dispatch_events()`` recreates whatever key it is given. An event queued
    before ``unschedule()`` is still dispatched afterwards, which put the removed
    watch back as an empty set that nothing ever cleans up.
    """
    observer = BaseObserver(EventEmitter)
    handler = LoggingEventHandler()

    watch = observer.schedule(handler, "/foobar", recursive=True)
    observer.event_queue.put((FileModifiedEvent("/foobar"), watch))
    observer.unschedule(watch)
    assert watch not in observer._handlers  # noqa: SLF001

    observer.dispatch_events(observer.event_queue)

    assert watch not in observer._handlers  # noqa: SLF001


def test_rescheduling_same_path_ignores_events_from_previous_watch():
    observer = BaseObserver(EventEmitter)
    old_watch = observer.schedule(LoggingEventHandler(), "/foobar")
    observer.event_queue.put((FileModifiedEvent("/foobar/file"), old_watch))
    observer.unschedule(old_watch)

    handler = Mock(spec=FileSystemEventHandler)
    new_watch = observer.schedule(handler, "/foobar")
    assert old_watch == new_watch
    observer.dispatch_events(observer.event_queue)

    handler.dispatch.assert_not_called()
    assert observer.event_queue.unfinished_tasks == 0


def test_dispatch_stops_if_a_handler_replaces_the_watch():
    observer = BaseObserver(EventEmitter)
    first = Mock(spec=FileSystemEventHandler)
    second = Mock(spec=FileSystemEventHandler)

    def replace_watch(_event):
        observer.unschedule_all()
        observer.schedule(first, "/foobar")
        observer.schedule(second, "/foobar")

    # Whichever handler runs first replaces the watch with the same handlers.
    first.dispatch.side_effect = second.dispatch.side_effect = replace_watch
    watch = observer.schedule(first, "/foobar")
    observer.schedule(second, "/foobar")
    observer.event_queue.put((FileModifiedEvent("/foobar/file"), watch))
    observer.dispatch_events(observer.event_queue)

    assert first.dispatch.call_count + second.dispatch.call_count == 1
    assert observer.event_queue.unfinished_tasks == 0


def test_equal_events_across_unschedule_all_reach_only_the_new_watch():
    observer = BaseObserver(EventEmitter)
    old_watch = observer.schedule(LoggingEventHandler(), "/foobar")
    observer.event_queue.put((FileModifiedEvent("/foobar/file"), old_watch))
    observer.unschedule_all()

    first = Mock(spec=FileSystemEventHandler)
    second = Mock(spec=FileSystemEventHandler)
    watch = observer.schedule(first, "/foobar")
    shared = observer.schedule(second, "/foobar")
    fresh = FileModifiedEvent("/foobar/file")
    observer.event_queue.put((fresh, watch))
    observer.event_queue.put((FileModifiedEvent("/foobar/file"), shared))

    # Coalesce the repeated event on the current watch, but keep it distinct
    # from the identical event waiting for the previous registration.
    assert observer.event_queue.qsize() == 2
    observer.dispatch_events(observer.event_queue)
    observer.dispatch_events(observer.event_queue)

    for handler in (first, second):
        handler.dispatch.assert_called_once_with(fresh)
        assert handler.dispatch.call_args.args[0] is fresh
    assert observer.event_queue.unfinished_tasks == 0


def test_event_dispatcher_timeout_rejects_bool():
    """bool subclasses int; timeout=True must not silently become 1.0s."""
    with pytest.raises(TypeError, match=r"timeout.*bool"):
        EventDispatcher(timeout=True)
    with pytest.raises(TypeError, match=r"timeout.*bool"):
        EventDispatcher(timeout=False)


def test_base_observer_timeout_rejects_bool():
    """BaseObserver forwards timeout to EventDispatcher."""
    with pytest.raises(TypeError, match=r"timeout.*bool"):
        BaseObserver(EventEmitter, timeout=True)
    with pytest.raises(TypeError, match=r"timeout.*bool"):
        BaseObserver(EventEmitter, timeout=False)


def test_event_emitter_timeout_rejects_bool():
    watch = ObservedWatch("/foobar", recursive=False)
    with pytest.raises(TypeError, match=r"timeout.*bool"):
        EventEmitter(EventQueue(), watch, timeout=True)
    with pytest.raises(TypeError, match=r"timeout.*bool"):
        EventEmitter(EventQueue(), watch, timeout=False)


def test_remove_handler_for_watch_does_not_resurrect_unscheduled_watch():
    """remove_handler_for_watch() must not resurrect a watch removed by unschedule().

    ``BaseObserver._handlers`` is a ``defaultdict(set)``, so indexing it in
    ``remove_handler_for_watch()`` recreates whatever key it is given. Calling it
    for a watch that ``unschedule()`` already removed re-creates that watch as an
    empty set that nothing will ever clean up, the same leak ``dispatch_events()``
    had before it switched to ``.get()``.
    """
    observer = BaseObserver(EventEmitter)
    handler = LoggingEventHandler()

    watch = observer.schedule(handler, "/foobar", recursive=True)
    observer.unschedule(watch)
    assert watch not in observer._handlers  # noqa: SLF001

    with pytest.raises(KeyError):
        observer.remove_handler_for_watch(handler, watch)

    assert watch not in observer._handlers  # noqa: SLF001


def test_observed_watch_single_file(tmp_path: Path):
    """When an ObservedWatch is created on a single file, its watch path is set to the parent directory."""
    file_path = tmp_path / "test.txt"
    file_path.write_text("content")

    watch = ObservedWatch(file_path, recursive=True)
    assert watch.is_file
    assert watch.raw_path == str(file_path)
    assert watch.path == str(tmp_path.resolve())
    assert not watch.is_recursive


def test_single_file_symlink_follow(tmp_path: Path):
    """When follow_symlink=True, a symlink to a file watches the target's parent directory."""
    target_dir = tmp_path / "target_dir"
    target_dir.mkdir()
    target_file = target_dir / "target.txt"
    target_file.write_text("hello")

    link_dir = tmp_path / "link_dir"
    link_dir.mkdir()
    symlink_file = link_dir / "link.txt"
    symlink_file.symlink_to(target_file)

    watch = ObservedWatch(symlink_file, recursive=False, follow_symlink=True)
    assert watch.is_file
    assert watch.path == str(target_dir.resolve())


def test_single_file_symlink_no_follow(tmp_path: Path):
    """When follow_symlink=False, a symlink to a file watches the symlink's own parent directory."""
    target_dir = tmp_path / "target_dir"
    target_dir.mkdir()
    target_file = target_dir / "target.txt"
    target_file.write_text("hello")

    link_dir = tmp_path / "link_dir"
    link_dir.mkdir()
    symlink_file = link_dir / "link.txt"
    symlink_file.symlink_to(target_file)

    watch = ObservedWatch(symlink_file, recursive=False, follow_symlink=False)
    assert watch.is_file
    assert watch.path == str(link_dir.resolve())


def test_single_file_dispatch_events(tmp_path: Path):
    """Dispatches events for watched single file and moves, filtering out unrelated events."""
    file_a = tmp_path / "a.txt"
    file_a.write_text("a")
    file_b = tmp_path / "b.txt"
    other = tmp_path / "other.txt"
    other.write_text("o")

    events = []

    class Handler(LoggingEventHandler):
        def dispatch(self, event):
            events.append(event)

    observer = BaseObserver(EventEmitter)
    watch_a = observer.schedule(Handler(), file_a)

    # Watched file modified -> dispatched
    mod_event = FileModifiedEvent(str(file_a))
    observer.event_queue.put((mod_event, watch_a))
    # Unrelated file modified -> filtered out
    observer.event_queue.put((FileModifiedEvent(str(other)), watch_a))
    # Watched file moved -> dispatched
    move_event = FileMovedEvent(str(file_a), str(file_b))
    observer.event_queue.put((move_event, watch_a))

    observer.dispatch_events(observer.event_queue)
    observer.dispatch_events(observer.event_queue)
    observer.dispatch_events(observer.event_queue)

    assert events == [mod_event, move_event]
    assert observer.event_queue.unfinished_tasks == 0


def test_symlinked_directory_not_treated_as_file(tmp_path: Path):
    """A symlink pointing to a directory must not be treated as a single file watch."""
    target_dir = tmp_path / "target_dir"
    target_dir.mkdir()
    link_dir = tmp_path / "link_dir"
    link_dir.symlink_to(target_dir, target_is_directory=True)

    watch = ObservedWatch(link_dir, recursive=True, follow_symlink=False)
    assert not watch.is_file
    assert watch.is_recursive
    assert watch.path == str(link_dir)

    watch_follow = ObservedWatch(link_dir, recursive=True, follow_symlink=True)
    assert not watch_follow.is_file
    assert watch_follow.is_recursive


def test_schedule_defers_emitter_start() -> None:
    """Scheduling a watch must be non-blocking and not invoke emitter initialization before observer.start().

    See https://github.com/gorakhargosh/watchdog/issues/96
    """
    started = Event()

    class CustomEmitter(EventEmitter):
        def on_thread_start(self) -> None:
            started.set()

    observer = BaseObserver(CustomEmitter)
    watch = observer.schedule(FileSystemEventHandler(), "/path/to/watch", recursive=True)

    assert not started.is_set(), "Emitter must not execute on_thread_start during schedule()"
    assert not observer.is_alive(), "Observer thread must not be running before start()"
    assert len(observer.emitters) == 1
    assert next(iter(observer.emitters)).watch == watch

    observer.start()
    try:
        assert started.wait(timeout=2.0), "Emitter on_thread_start must be called upon observer.start()"
    finally:
        observer.stop()
        observer.join()


def test_repeated_start_preserves_running_emitter(caplog: pytest.LogCaptureFixture) -> None:
    class IdleEmitter(EventEmitter):
        def queue_events(self, timeout: float) -> None:
            self.stopped_event.wait(timeout)

    observer = BaseObserver(IdleEmitter)
    observer.schedule(FileSystemEventHandler(), "/path/to/watch")
    emitter = next(iter(observer.emitters))

    with observer, caplog.at_level(logging.WARNING, logger="watchdog.observers.api"):
        observer.start()

        assert observer.is_alive()
        assert observer.emitters == {emitter}
        assert emitter.is_alive()
        assert ("watchdog.observers.api", logging.WARNING, "Observer is already running") in caplog.record_tuples


def test_lock_not_held_during_handler_dispatch() -> None:
    """User handler execution must not hold observer lock to avoid blocking schedule/unschedule."""

    class FastEmitter(EventEmitter):
        def queue_events(self, timeout: float) -> None:
            self.stopped_event.wait(timeout=timeout)

    observer = BaseObserver(FastEmitter, timeout=0.01)
    handler_entered = Event()
    release_handler = Event()
    schedule_succeeded = Event()

    class BlockingHandler(FileSystemEventHandler):
        def on_modified(self, event):
            handler_entered.set()
            assert release_handler.wait(timeout=5.0)

    handler = BlockingHandler()
    watch = observer.schedule(handler, "/path/to/watch", recursive=True)
    observer.start()

    t: threading.Thread | None = None
    try:
        observer.event_queue.put((FileModifiedEvent("/path/to/watch/file.txt"), watch))
        assert handler_entered.wait(timeout=5.0), "Handler was not invoked"

        # While handler is executing, calling schedule from another thread must not deadlock
        def background_schedule():
            new_watch = observer.schedule(FileSystemEventHandler(), "/another/path")
            observer.unschedule(new_watch)
            schedule_succeeded.set()

        t = threading.Thread(target=background_schedule)
        t.start()
        t.join(timeout=5.0)
        assert schedule_succeeded.is_set(), "Concurrent schedule/unschedule was blocked by running handler"
    finally:
        release_handler.set()
        if t is not None:
            t.join(timeout=5.0)
        observer.stop()
        observer.join(timeout=5.0)


def test_observer_start_and_schedule_race() -> None:
    """Deterministically verify concurrent schedule() blocks on lock until start() completes.

    Addresses race condition #1044:
    1. HookedObserver pauses inside on_thread_start() while holding self._lock,
       before threading.Thread.start() has been called (is_alive() is False).
    2. An instrumented lock notifies the test the moment schedule() attempts acquisition.
    3. The test confirms schedule() has actively attempted acquire() and is blocked.
    4. Once startup resumes and completes, observer.is_alive() becomes True,
       schedule() acquires the lock and starts the emitter.
    """
    startup_reached = threading.Event()
    resume_startup = threading.Event()
    schedule_lock_attempted = threading.Event()
    schedule_finished = threading.Event()

    class HookedObserver(BaseObserver):
        def on_thread_start(self) -> None:
            super().on_thread_start()
            startup_reached.set()
            assert resume_startup.wait(timeout=2.0), "Timeout waiting to resume startup"

    class FastEmitter(EventEmitter):
        def __init__(self, *args, **kwargs):
            kwargs["timeout"] = 0.005
            super().__init__(*args, **kwargs)

        def queue_events(self, timeout: float) -> None:
            time.sleep(0.005)

    observer = HookedObserver(FastEmitter, timeout=0.005)
    real_lock = observer._lock  # noqa: SLF001

    class InstrumentedLock:
        def acquire(self, *args, **kwargs):
            if threading.current_thread() is t_sched:
                schedule_lock_attempted.set()
            return real_lock.acquire(*args, **kwargs)

        def release(self):
            real_lock.release()

        def __enter__(self):
            return self.acquire()

        def __exit__(self, *args):
            self.release()

        def __getattr__(self, name):
            return getattr(real_lock, name)

    observer._lock = InstrumentedLock()  # type: ignore[assignment]  # noqa: SLF001

    def do_start() -> None:
        observer.start()

    def do_schedule() -> None:
        observer.schedule(FileSystemEventHandler(), "/path/deterministic")
        schedule_finished.set()

    t_start = threading.Thread(target=do_start)
    t_sched = threading.Thread(target=do_schedule)

    try:
        t_start.start()
        assert startup_reached.wait(timeout=2.0), "Startup hook was not reached"
        assert not observer.is_alive(), "Observer should not be alive before Thread.start()"

        # Launch schedule thread while observer is paused in start()
        t_sched.start()
        # Verify schedule() actually reached and attempted to acquire observer._lock
        assert schedule_lock_attempted.wait(timeout=2.0), "schedule() did not attempt lock acquisition"
        # Since t_start holds observer._lock, schedule() must not have finished
        assert not schedule_finished.is_set(), "schedule() completed prematurely while lock was held"

        # Unblock startup
        resume_startup.set()
        t_start.join(timeout=2.0)
        assert not t_start.is_alive(), "Start thread hung"
        assert observer.is_alive(), "Observer should now be alive"

        # schedule() should now acquire the lock and complete
        assert schedule_finished.wait(timeout=2.0), "schedule() failed to finish after startup"
        t_sched.join(timeout=1.0)
        assert not t_sched.is_alive(), "Schedule thread hung"

        emitters = list(observer.emitters)
        assert len(emitters) == 1, "Emitter was not created"
        assert emitters[0].is_alive(), "Scheduled emitter was not started (Issue #1044)"
    finally:
        resume_startup.set()
        if t_start.is_alive():
            t_start.join(timeout=1.0)
        if t_sched.is_alive():
            t_sched.join(timeout=1.0)
        observer.stop()
        observer.join(timeout=2.0)


class _IdleEmitter(EventEmitter):
    def queue_events(self, timeout: Seconds) -> None:
        self.stopped_event.wait(timeout)


@pytest.mark.parametrize("drain", [False, True])
def test_stop_drain(drain: bool) -> None:  # noqa: FBT001
    """stop(drain=True) dispatches queued events in FIFO order without blocking schedule/unschedule."""
    entered = threading.Event()
    release = threading.Event()
    received: list[str] = []

    class BlockingHandler(FileSystemEventHandler):
        def on_modified(self, event: DirModifiedEvent | FileModifiedEvent) -> None:
            received.append(str(event.src_path))
            if event.src_path == "/path/0":
                entered.set()
                release.wait(timeout=5.0)

    observer = BaseObserver(_IdleEmitter, timeout=0.05)
    watch = observer.schedule(BlockingHandler(), "/path")
    emitter = next(iter(observer.emitters))
    for idx in range(4):
        observer.event_queue.put((FileModifiedEvent(f"/path/{idx}"), watch))

    observer.start()
    stop_thread = threading.Thread(target=lambda: observer.stop(drain=drain, drain_timeout=5.0))
    try:
        if drain:
            assert entered.wait(timeout=2.0)
            stop_thread.start()
            assert emitter.stopped_event.wait(timeout=2.0)
            # Scheduling while draining is rejected without deadlocking.
            with pytest.raises(RuntimeError, match="draining"):
                observer.schedule(FileSystemEventHandler(), "/path/other")
            release.set()
            stop_thread.join(timeout=5.0)
            observer.join(timeout=2.0)
            assert observer.drain_completed is True
            assert received == [f"/path/{idx}" for idx in range(4)]
            assert observer.event_queue.unfinished_tasks == 0
            assert not observer.emitters
            assert not observer._watches  # noqa: SLF001
            assert not observer._handlers  # noqa: SLF001
        else:
            release.set()
            observer.stop()
            observer.join(timeout=2.0)
            assert observer.drain_completed is None
        assert not observer.is_alive()
    finally:
        release.set()
        if stop_thread.is_alive():
            stop_thread.join(timeout=1.0)
        observer.stop()
        observer.join(timeout=2.0)


@pytest.mark.parametrize("mode", ["timeout", "self_thread", "dispatcher_crash"])
def test_stop_drain_failures(mode: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """stop(drain=True) handles timeouts, handler self-stop, and dispatcher crashes without hanging."""
    monkeypatch.setattr(threading, "excepthook", lambda _args: None)
    entered = threading.Event()
    release = threading.Event()

    class EdgeHandler(FileSystemEventHandler):
        def on_modified(self, event: DirModifiedEvent | FileModifiedEvent) -> None:
            if mode == "self_thread":
                observer.stop(drain=True, drain_timeout=5.0)
                entered.set()
                return
            entered.set()
            release.wait(timeout=5.0)

    class CrashingObserver(BaseObserver):
        def dispatch_events(self, event_queue: EventQueue) -> None:
            entered.set()
            release.wait(timeout=5.0)
            msg = "boom"
            raise RuntimeError(msg)

    observer_cls = CrashingObserver if mode == "dispatcher_crash" else BaseObserver
    observer = observer_cls(_IdleEmitter, timeout=0.05)
    watch = observer.schedule(EdgeHandler(), "/path")
    emitter = next(iter(observer.emitters))
    observer.event_queue.put((FileModifiedEvent("/path/a"), watch))
    observer.start()
    try:
        assert entered.wait(timeout=2.0)
        if mode == "timeout":
            observer.stop(drain=True, drain_timeout=0.05)
            release.set()
        elif mode == "dispatcher_crash":
            release.set()
            observer.stop(drain=True, drain_timeout=5.0)
        observer.join(timeout=2.0)
        assert not observer.is_alive()
        assert not emitter.is_alive()
        assert observer.drain_completed is False
    finally:
        release.set()
        observer.stop()
        observer.join(timeout=2.0)


@pytest.mark.parametrize("bad_timeout", [True, "1.0"])
def test_stop_drain_timeout_type(bad_timeout: Any) -> None:
    observer = BaseObserver(EventEmitter)
    with pytest.raises(TypeError):
        observer.stop(drain=True, drain_timeout=bad_timeout)


def test_emitter_exception_and_exit_hook(monkeypatch: pytest.MonkeyPatch) -> None:
    """Emitter records unhandled Exception and invokes observer._on_emitter_exit."""
    monkeypatch.setattr(threading, "excepthook", lambda _args: None)
    exited = threading.Event()
    recorded: list[tuple[EventEmitter, Exception | None]] = []
    boom = RuntimeError("emitter failed")

    class FailingEmitter(EventEmitter):
        def queue_events(self, timeout: Seconds) -> None:
            raise boom

    class RecordingObserver(BaseObserver):
        def _on_emitter_exit(self, emitter: EventEmitter, exc: Exception | None) -> None:
            recorded.append((emitter, exc))
            exited.set()

    observer = RecordingObserver(FailingEmitter, timeout=0.05)
    observer.schedule(FileSystemEventHandler(), "/path")
    emitter = next(iter(observer.emitters))
    observer.start()
    try:
        assert exited.wait(timeout=2.0)
        emitter.join(timeout=2.0)
        assert emitter.exception is boom
        assert recorded == [(emitter, boom)]
    finally:
        observer.stop()
        observer.join(timeout=2.0)


def test_emitter_flush_default() -> None:
    """Base EventEmitter.flush() safely does nothing by default."""
    emitter = EventEmitter(EventQueue(), ObservedWatch("/path", recursive=False))
    assert emitter.flush() is None


@pytest.mark.parametrize(
    ("exc", "winerror", "expected"),
    [
        pytest.param(OSError("network error"), 59, True, id="winerror-59"),
        pytest.param(OSError("bad net resp"), 58, True, id="winerror-58"),
        pytest.param(OSError("notify enum dir"), 1022, True, id="winerror-1022"),
        pytest.param(OSError(5, "io error"), None, True, id="posix-eio"),
        pytest.param(TimeoutError("timed out"), None, True, id="timeout"),
        pytest.param(ConnectionResetError("reset"), None, True, id="connection-reset"),
        pytest.param(OSError("not found"), 2, False, id="winerror-2"),
        pytest.param(OSError("access denied"), 5, False, id="winerror-5"),
        pytest.param(FileNotFoundError("gone"), None, False, id="file-not-found"),
        pytest.param(PermissionError("denied"), None, False, id="permission-error"),
        pytest.param(RuntimeError("bug"), None, False, id="runtime-error"),
    ],
)
def test_is_recoverable_error(exc: Exception, winerror: int | None, *, expected: bool) -> None:
    import errno

    from watchdog.utils.errors import is_recoverable_error

    if winerror is not None:
        exc.winerror = winerror  # type: ignore[attr-defined]
    elif isinstance(exc, OSError) and exc.errno == 5:
        exc = OSError(errno.EIO, "io error")
    assert is_recoverable_error(exc) is expected
    assert is_recoverable_error(OSError(errno.ENOSPC, "watch limit")) is False
    assert is_recoverable_error(OSError(errno.EMFILE, "fd limit")) is False


def test_emitter_error_routing() -> None:
    """Concurrent emitter failures route to on_exception on the dispatcher thread."""
    from watchdog.utils.errors import ExceptionSource

    net_err = OSError("network error")
    net_err.winerror = 59  # type: ignore[attr-defined]
    booms: dict[str, Exception] = {"/path-a": net_err, "/path-b": RuntimeError("fatal bug")}
    gate = threading.Barrier(2)
    received: dict[ObservedWatch, tuple[Any, ...]] = {}
    all_done = threading.Event()

    class FailingEmitter(EventEmitter):
        def queue_events(self, timeout: Seconds) -> None:
            gate.wait(timeout=2.0)
            raise booms[str(self.watch.path)]

    class ErrorHandler(FileSystemEventHandler):
        def on_exception(
            self,
            event: FileSystemEvent | None,
            exc: Exception,
            *,
            source: ExceptionSource = ExceptionSource.DISPATCH,
            watch: ObservedWatch | None = None,
            recoverable: bool = True,
        ) -> None:
            assert watch is not None
            received[watch] = (event, exc, source, recoverable, threading.current_thread())
            if len(received) == 2:
                all_done.set()

    observer = BaseObserver(FailingEmitter, timeout=0.05)
    watch_a = observer.schedule(ErrorHandler(), "/path-a")
    watch_b = observer.schedule(ErrorHandler(), "/path-b")
    observer.start()
    try:
        assert all_done.wait(timeout=2.0)
        assert received == {
            watch_a: (None, net_err, ExceptionSource.EMITTER, True, observer),
            watch_b: (None, booms["/path-b"], ExceptionSource.EMITTER, False, observer),
        }
        assert observer.exceptions == {watch_a: net_err, watch_b: booms["/path-b"]}
        observer.unschedule(watch_a)
        assert observer.exceptions == {watch_b: booms["/path-b"]}
    finally:
        observer.stop()
        observer.join(timeout=2.0)


def test_emitter_error_lifecycle(caplog: pytest.LogCaptureFixture) -> None:
    """Hook/override failures, unschedule/stop races, post-exit fallback, and standalone reraise."""
    from watchdog.utils.errors import ExceptionSource

    boom = RuntimeError("emitter boom")
    hook_called = threading.Event()
    override_called = threading.Event()
    unscheduled_called = False

    class FailingEmitter(EventEmitter):
        def queue_events(self, timeout: Seconds) -> None:
            if str(self.watch.path) == "/stop":
                if self.stopped_event.wait(timeout):
                    raise boom
                return
            if str(self.watch.path) == "/unsched":
                self.stopped_event.wait(timeout)
                return
            raise boom

    class BrokenHandler(FileSystemEventHandler):
        def on_exception(
            self,
            event: FileSystemEvent | None,
            exc: Exception,
            *,
            source: ExceptionSource = ExceptionSource.DISPATCH,
            watch: ObservedWatch | None = None,
            recoverable: bool = True,
        ) -> None:
            nonlocal unscheduled_called
            if watch is not None and str(watch.path) == "/unsched":
                unscheduled_called = True
                return
            hook_called.set()
            error = ValueError("hook failed")
            raise error

    class RaisingOverrideObserver(BaseObserver):
        def on_emitter_error(self, watch: ObservedWatch, exc: Exception, *, recoverable: bool) -> None:
            if str(watch.path) == "/override":
                override_called.set()
                error = RuntimeError("override failed")
                raise error
            super().on_emitter_error(watch, exc, recoverable=recoverable)

    # Hook failure and on_emitter_error override failure keep dispatcher alive;
    # unschedule-before-exit race never re-adds the watch to observer.exceptions.
    observer = RaisingOverrideObserver(FailingEmitter, timeout=0.05)
    observer.schedule(BrokenHandler(), "/fail")
    observer.schedule(FileSystemEventHandler(), "/override")
    observer.schedule(FileSystemEventHandler(), "/stop")
    unsched_watch = observer.schedule(BrokenHandler(), "/unsched")
    unsched_emitter = next(e for e in observer.emitters if e.watch == unsched_watch)
    observer.start()
    try:
        assert hook_called.wait(timeout=2.0)
        assert override_called.wait(timeout=2.0)
        observer.unschedule(unsched_watch)
        observer._on_emitter_exit(unsched_emitter, RuntimeError("late stale"))  # noqa: SLF001
        assert unsched_watch not in observer.exceptions
        assert observer.is_alive()
    finally:
        observer.stop()
        observer.join(timeout=2.0)
    assert not observer.is_alive()
    assert not unscheduled_called

    # Post-exit failure on a still-registered emitter records the error and logs instead of enqueueing.
    late_boom = RuntimeError("post-exit")
    late_watch = observer.schedule(FileSystemEventHandler(), "/late")
    late_emitter = next(e for e in observer.emitters if e.watch == late_watch)
    qsize_before = observer.event_queue.qsize()
    with caplog.at_level("ERROR", logger="watchdog.observers.api"):
        observer._on_emitter_exit(late_emitter, late_boom)  # noqa: SLF001
    assert observer.exceptions[late_watch] is late_boom
    assert observer.event_queue.qsize() == qsize_before
    assert any("Unhandled emitter error" in rec.message for rec in caplog.records)

    # Standalone emitter (no observer exit hook) still propagates Exception from run().
    standalone = FailingEmitter(EventQueue(), ObservedWatch("/path", recursive=False), timeout=0.05)
    with pytest.raises(RuntimeError, match="emitter boom"):
        standalone.run()
    assert standalone.exception is boom


def test_emitter_exit_lock_order() -> None:
    """Joining an exiting emitter during start(), schedule(), or unschedule() never deadlocks."""

    class FailingStartEmitter(EventEmitter):
        def start(self) -> None:
            threading.Thread.start(self)
            self.join(timeout=2.0)
            error = RuntimeError("startup failed")
            raise error

        def run(self) -> None:
            self._notify_exit(RuntimeError("startup failed"))

    for already_running in (False, True):
        obs = BaseObserver(FailingStartEmitter, timeout=0.05)
        try:
            if already_running:
                obs.start()
                with pytest.raises(RuntimeError, match="startup failed"):
                    obs.schedule(FileSystemEventHandler(), "/fail")
            else:
                obs.schedule(FileSystemEventHandler(), "/fail")
                with pytest.raises(RuntimeError, match="startup failed"):
                    obs.start()
            assert not obs.emitters
            assert not obs.exceptions
        finally:
            obs.stop()
            if obs.is_alive():
                obs.join(timeout=2.0)

    started = threading.Event()

    class CrashOnStopEmitter(EventEmitter):
        def queue_events(self, timeout: Seconds) -> None:
            started.set()
            if self.stopped_event.wait(timeout):
                error = RuntimeError("crash on stop")
                raise error

    obs_unsched = BaseObserver(CrashOnStopEmitter, timeout=0.2)
    watch = obs_unsched.schedule(FileSystemEventHandler(), "/crash")
    obs_unsched.start()
    try:
        assert started.wait(timeout=2.0)
        obs_unsched.unschedule(watch)
        assert not obs_unsched.emitters
        assert watch not in obs_unsched.exceptions
    finally:
        obs_unsched.stop()
        obs_unsched.join(timeout=2.0)


@pytest.mark.parametrize(
    ("recorded_exc", "emitter_exc", "alive", "ident", "expected"),
    [
        pytest.param(None, None, False, None, "pending", id="pending"),
        pytest.param(None, None, True, 123, "running", id="running"),
        pytest.param(None, None, False, 123, "stopped", id="stopped"),
        pytest.param(RuntimeError("x"), None, False, 123, "failed", id="failed-recorded"),
        pytest.param(None, RuntimeError("y"), True, 123, "failed", id="failed-emitter-attr"),
    ],
)
def test_classify_emitter_state(
    recorded_exc: Exception | None,
    emitter_exc: Exception | None,
    *,
    alive: bool,
    ident: int | None,
    expected: str,
) -> None:
    from unittest.mock import Mock

    from watchdog.utils.supervisor import EmitterState, classify_emitter_state

    emitter = Mock(spec=EventEmitter)
    emitter.exception = emitter_exc
    emitter.is_alive.return_value = alive
    emitter.ident = ident
    assert classify_emitter_state(emitter, recorded_exc) is EmitterState(expected)


def test_observer_health_and_states() -> None:
    """BaseObserver.emitter_states and is_healthy() reflect live emitter states."""
    from watchdog.utils.supervisor import EmitterState

    clean_stop = threading.Event()
    fail_now = threading.Event()
    running_clean = threading.Event()
    running_fail = threading.Event()
    running_ok = threading.Event()

    class ControllableEmitter(EventEmitter):
        def queue_events(self, timeout: Seconds) -> None:
            path = self.watch.path
            if path == "/clean":
                running_clean.set()
                if clean_stop.wait(timeout):
                    self.stop()
            elif path == "/fail":
                running_fail.set()
                if fail_now.wait(timeout):
                    error = RuntimeError("boom")
                    raise error
            else:
                running_ok.set()
                self.stopped_event.wait(timeout)

    empty_obs = BaseObserver(ControllableEmitter, timeout=0.05)
    assert empty_obs.emitter_states == {}
    assert empty_obs.is_healthy() is False
    empty_obs.start()
    try:
        assert empty_obs.is_healthy() is True
    finally:
        empty_obs.stop()
        empty_obs.join(timeout=2.0)
    assert empty_obs.is_healthy() is False

    obs = BaseObserver(ControllableEmitter, timeout=0.05)
    w_ok = obs.schedule(FileSystemEventHandler(), "/ok")
    w_clean = obs.schedule(FileSystemEventHandler(), "/clean")
    w_fail = obs.schedule(FileSystemEventHandler(), "/fail")

    assert obs.emitter_states == {
        w_ok: EmitterState.PENDING,
        w_clean: EmitterState.PENDING,
        w_fail: EmitterState.PENDING,
    }
    assert obs.is_healthy() is False

    obs.start()
    try:
        assert running_ok.wait(timeout=2.0)
        assert running_clean.wait(timeout=2.0)
        assert running_fail.wait(timeout=2.0)
        assert obs.emitter_states == {
            w_ok: EmitterState.RUNNING,
            w_clean: EmitterState.RUNNING,
            w_fail: EmitterState.RUNNING,
        }
        assert obs.is_healthy() is True

        # Clean emitter exit -> STOPPED (no exception recorded), observer unhealthy.
        clean_stop.set()
        e_clean = next(e for e in obs.emitters if e.watch == w_clean)
        e_clean.join(timeout=2.0)
        assert obs.emitter_states[w_clean] is EmitterState.STOPPED
        assert w_clean not in obs.exceptions
        assert obs.is_healthy() is False

        # Unhandled emitter exception -> FAILED, observer unhealthy.
        fail_now.set()
        e_fail = next(e for e in obs.emitters if e.watch == w_fail)
        e_fail.join(timeout=2.0)
        assert obs.emitter_states[w_fail] is EmitterState.FAILED
        assert w_fail in obs.exceptions
        assert obs.is_healthy() is False

        # Unscheduling the stopped and failed watches restores healthy state.
        obs.unschedule(w_clean)
        obs.unschedule(w_fail)
        assert obs.emitter_states == {w_ok: EmitterState.RUNNING}
        assert obs.is_healthy() is True
    finally:
        obs.stop()
        obs.join(timeout=2.0)
    assert obs.is_healthy() is False
    assert obs.emitter_states == {}
