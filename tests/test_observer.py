from __future__ import annotations

import contextlib
import threading
from typing import TYPE_CHECKING
from unittest.mock import Mock, patch

import pytest

from watchdog.events import FileModifiedEvent, FileSystemEventHandler
from watchdog.observers.api import BaseObserver, EventEmitter

if TYPE_CHECKING:
    from collections.abc import Iterator


@pytest.fixture
def observer() -> Iterator[BaseObserver]:
    obs = BaseObserver(EventEmitter)
    yield obs
    obs.stop()
    with contextlib.suppress(RuntimeError):
        obs.join()


@pytest.fixture
def observer2():
    obs = BaseObserver(EventEmitter)
    yield obs
    obs.stop()
    with contextlib.suppress(RuntimeError):
        obs.join()


def test_schedule_should_start_emitter_if_running(observer):
    observer.start()
    observer.schedule(None, "")
    (emitter,) = observer.emitters
    assert emitter.is_alive()


def test_schedule_should_not_start_emitter_if_not_running(observer):
    observer.schedule(None, "")
    (emitter,) = observer.emitters
    assert not emitter.is_alive()


def test_start_should_start_emitter(observer):
    observer.schedule(None, "")
    observer.start()
    (emitter,) = observer.emitters
    assert emitter.is_alive()


def test_stop_should_stop_emitter(observer):
    observer.schedule(None, "")
    observer.start()
    (emitter,) = observer.emitters
    assert emitter.is_alive()
    observer.stop()
    observer.join()
    assert not observer.is_alive()
    assert not emitter.is_alive()


def test_schedule_none_then_add_handler_dispatches(observer, caplog):
    dispatch_finished = threading.Event()

    class EventHandler(FileSystemEventHandler):
        def on_modified(self, event):
            dispatch_finished.set()

    watch = observer.schedule(None, "")
    observer.start()

    (emitter,) = observer.emitters
    emitter.queue_event(FileModifiedEvent(""))
    observer.event_queue.join()
    assert not caplog.records

    observer.add_handler_for_watch(EventHandler(), watch)
    emitter.queue_event(FileModifiedEvent(""))

    assert dispatch_finished.wait(timeout=2.0)


def test_unschedule_without_handlers(observer):
    watch = observer.schedule(None, "")
    observer.unschedule(watch)
    assert len(observer.emitters) == 0


def test_unschedule_self(observer):
    """
    Tests that unscheduling a watch from within an event handler correctly
    correctly unregisters emitter and handler without deadlocking.
    """

    class EventHandler(FileSystemEventHandler):
        def on_modified(self, event):
            observer.unschedule(watch)
            unschedule_finished.set()

    unschedule_finished = threading.Event()
    watch = observer.schedule(EventHandler(), "")
    observer.start()

    (emitter,) = observer.emitters
    emitter.queue_event(FileModifiedEvent(""))

    assert unschedule_finished.wait()
    assert len(observer.emitters) == 0


def test_schedule_after_unschedule_all(observer):
    observer.start()
    observer.schedule(None, "")
    assert len(observer.emitters) == 1

    observer.unschedule_all()
    assert len(observer.emitters) == 0

    observer.schedule(None, "")
    assert len(observer.emitters) == 1


def test_2_observers_on_the_same_path(observer, observer2):
    assert observer is not observer2

    observer.schedule(None, "")
    assert len(observer.emitters) == 1

    observer2.schedule(None, "")
    assert len(observer2.emitters) == 1


def test_start_failure_should_not_prevent_further_try(observer):
    observer.schedule(None, "")
    emitters = observer.emitters
    assert len(emitters) == 1

    # Make the emitter to fail on start()

    def mocked_start():
        raise OSError("Mock'ed!")

    emitter = next(iter(emitters))
    with patch.object(emitter, "start", new=mocked_start), pytest.raises(OSError, match="Mock'ed!"):
        observer.start()
    # The emitter should be removed from the list
    assert len(observer.emitters) == 0

    # Restoring the original behavior should work like there never be emitters
    observer.start()
    assert len(observer.emitters) == 0

    # Re-scheduling the watch should work
    observer.schedule(None, "")
    assert len(observer.emitters) == 1


def test_schedule_failure_should_not_prevent_future_schedules(observer):
    observer.start()

    # Make the emitter fail on start(), and subsequently the observer to fail on schedule()
    def bad_start(_):
        raise OSError("Mock'ed!")

    with patch.object(EventEmitter, "start", new=bad_start), pytest.raises(OSError, match="Mock'ed!"):
        observer.schedule(None, "")
    # The emitter should not be in the list
    assert not observer.emitters

    # Re-scheduling the watch should work
    observer.schedule(None, "")
    assert len(observer.emitters) == 1


@pytest.mark.parametrize(("running", "emitter_method"), [(False, "__init__"), (True, "__init__"), (True, "start")])
def test_schedule_failure_does_not_keep_handler(observer, running, emitter_method):
    rejected_handler = Mock(spec=FileSystemEventHandler)
    accepted_handler = Mock(spec=FileSystemEventHandler)
    dispatched = threading.Event()
    accepted_handler.dispatch.side_effect = lambda event: dispatched.set()

    if running:
        observer.start()

    with (
        patch.object(EventEmitter, emitter_method, side_effect=OSError("Cannot watch path")),
        pytest.raises(OSError, match="Cannot watch path"),
    ):
        observer.schedule(rejected_handler, "/watched")

    observer.schedule(accepted_handler, "/watched")
    if not running:
        observer.start()

    (emitter,) = observer.emitters
    event = FileModifiedEvent("/watched/file")
    emitter.queue_event(event)
    assert dispatched.wait(timeout=5)
    observer.stop()
    observer.join()

    accepted_handler.dispatch.assert_called_once_with(event)
    rejected_handler.dispatch.assert_not_called()


def test_context_manager_starts_observer():
    """Test that context manager starts observer if not already started."""
    obs = BaseObserver(EventEmitter)
    obs.schedule(None, "")
    (emitter,) = obs.emitters
    assert not obs.is_alive()
    assert not emitter.is_alive()

    with obs:
        assert obs.is_alive()
        assert emitter.is_alive()

    assert not obs.is_alive()
    assert not emitter.is_alive()


def test_context_manager_with_already_started_observer():
    """Test that context manager doesn't try to start observer if already started."""
    obs = BaseObserver(EventEmitter)
    obs.schedule(None, "")
    obs.start()
    (emitter,) = obs.emitters
    assert obs.is_alive()
    assert emitter.is_alive()

    # Using context manager with already started observer should not raise
    with obs:
        assert obs.is_alive()
        assert emitter.is_alive()

    assert not obs.is_alive()
    assert not emitter.is_alive()


def test_context_manager_stops_on_exit():
    """Test that context manager stops and joins observer on exit."""
    obs = BaseObserver(EventEmitter)
    obs.schedule(None, "")
    (emitter,) = obs.emitters

    with obs:
        assert obs.is_alive()
        assert emitter.is_alive()
        # Exit context

    # After exiting context, observer should be stopped
    assert not obs.is_alive()
    assert not emitter.is_alive()


def test_context_manager_handles_exceptions():
    """Test that context manager properly cleans up even when exceptions occur."""
    obs = BaseObserver(EventEmitter)
    obs.schedule(None, "")
    (emitter,) = obs.emitters

    def _raise_in_context() -> None:
        with obs:
            assert obs.is_alive()
            assert emitter.is_alive()
            raise ValueError

    with pytest.raises(ValueError, match=r".*"):
        _raise_in_context()

    # Observer should still be stopped even after exception
    assert not obs.is_alive()
    assert not emitter.is_alive()


def test_context_manager_with_scheduled_watches():
    """Test that context manager works correctly with scheduled watches."""
    obs = BaseObserver(EventEmitter)
    handler = FileSystemEventHandler()
    obs.schedule(handler, "/foobar", recursive=True)
    assert len(obs.emitters) == 1
    (emitter,) = obs.emitters
    assert not obs.is_alive()
    assert not emitter.is_alive()

    with obs:
        assert obs.is_alive()
        assert emitter.is_alive()
        assert len(obs.emitters) == 1

    assert not obs.is_alive()
    assert not emitter.is_alive()
