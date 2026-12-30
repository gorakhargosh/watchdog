from __future__ import annotations

import queue
import select
import threading
from types import SimpleNamespace
from typing import Any, cast

import pytest

from watchdog.observers.inotify_move_event_grouper import InotifyMoveEventGrouper, PathedInotifyEvent
from watchdog.utils import platform
from watchdog.utils.flush import FlushWakePipe, wait_for_flush, wake_queued_flushes


@pytest.mark.skipif(platform.is_windows(), reason="POSIX pipe select() semantics")
def test_wake_pipe_fifo() -> None:
    pipe = FlushWakePipe()
    try:
        assert select.select([pipe.fileno()], [], [], 0)[0] == []

        first, second = pipe.request(), pipe.request()
        assert first is not None
        assert second is not None
        assert select.select([pipe.fileno()], [], [], 0.1)[0] == [pipe.fileno()]

        assert pipe.drain() == [first, second]
        assert select.select([pipe.fileno()], [], [], 0)[0] == []
        assert pipe.drain() == []
    finally:
        pipe.close()


@pytest.mark.parametrize("close", [False, True])
def test_wake_pipe_shutdown(*, close: bool) -> None:
    pipe = FlushWakePipe()
    try:
        done = pipe.request()
        assert done is not None
        fd_before = pipe.fileno()

        if close:
            pipe.close()
            assert pipe.fileno() == -1
            assert pipe.drain() == []
        else:
            pipe.disable()
            assert pipe.fileno() == fd_before

        assert done.is_set()
        assert pipe.request() is None
    finally:
        pipe.close()
        pipe.close()  # idempotent
        assert pipe.fileno() == -1


def test_wake_queued_flushes() -> None:
    q: queue.SimpleQueue[bytes | threading.Event] = queue.SimpleQueue()
    ev1, ev2 = threading.Event(), threading.Event()
    for item in (b"a", ev1, b"b", ev2):
        q.put(item)

    wake_queued_flushes(q)
    assert ev1.is_set()
    assert ev2.is_set()
    assert q.empty()


def test_grouper_flush_marker() -> None:
    grouper = InotifyMoveEventGrouper()
    fake_ev = SimpleNamespace(is_moved_from=False, is_moved_to=False, is_directory=False, cookie=0, wd=1)
    pathed = PathedInotifyEvent(cast("Any", fake_ev), b"/tmp/a")

    grouper.put_event(pathed)
    marker = threading.Event()
    assert grouper.put_flush_marker(marker)
    assert grouper.read_event() == pathed
    assert grouper.read_event() is marker

    pending = threading.Event()
    assert grouper.put_flush_marker(pending)
    grouper.close()
    assert pending.is_set()

    after = threading.Event()
    assert not grouper.put_flush_marker(after)
    assert after.is_set()


@pytest.mark.skipif(platform.is_windows(), reason="POSIX non-blocking pipe semantics")
def test_wake_pipe_concurrent() -> None:
    pipe = FlushWakePipe()
    stop_draining = threading.Event()
    events: list[threading.Event] = []
    lock = threading.Lock()
    barrier = threading.Barrier(4)

    def _requester() -> None:
        barrier.wait(timeout=5)
        for _ in range(50):
            done = pipe.request()
            if done is not None:
                with lock:
                    events.append(done)

    def _drainer() -> None:
        barrier.wait(timeout=5)
        while not stop_draining.is_set():
            for done in pipe.drain():
                done.set()

    threads = [threading.Thread(target=_requester) for _ in range(2)]
    drainer = threading.Thread(target=_drainer)
    for t in (*threads, drainer):
        t.start()
    try:
        barrier.wait(timeout=5)
        pipe.disable()
        for t in threads:
            t.join(timeout=5)
            assert not t.is_alive()
        stop_draining.set()
        drainer.join(timeout=5)
        assert not drainer.is_alive()
        for done in pipe.drain():
            done.set()
        assert all(ev.is_set() for ev in events)
    finally:
        pipe.close()


def test_grouper_flush_close_race() -> None:
    grouper = InotifyMoveEventGrouper()
    markers: list[threading.Event] = []
    lock = threading.Lock()
    barrier = threading.Barrier(4)

    def _writer() -> None:
        barrier.wait(timeout=5)
        for _ in range(50):
            ev = threading.Event()
            with lock:
                markers.append(ev)
            grouper.put_flush_marker(ev)

    threads = [threading.Thread(target=_writer) for _ in range(3)]
    for t in threads:
        t.start()
    barrier.wait(timeout=5)
    grouper.close()
    for t in threads:
        t.join(timeout=5)
        assert not t.is_alive()
    assert all(ev.is_set() for ev in markers)


def test_wait_for_flush_and_drain_error(monkeypatch: pytest.MonkeyPatch) -> None:
    done = threading.Event()
    done.set()
    assert wait_for_flush(done, lambda: True, poll_interval=0.01)

    never = threading.Event()
    active = True

    def _deactivate() -> None:
        nonlocal active
        active = False

    timer = threading.Timer(0.02, _deactivate)
    timer.start()
    try:
        assert not wait_for_flush(never, lambda: active, poll_interval=0.01)
    finally:
        timer.cancel()

    pipe = FlushWakePipe()
    try:

        def _bad_read(_fd: int, _n: int) -> bytes:
            raise OSError(9, "Bad file descriptor")

        monkeypatch.setattr("watchdog.utils.flush.os.read", _bad_read)
        with pytest.raises(OSError, match="Bad file descriptor"):
            pipe.drain()
    finally:
        pipe.close()


def test_grouper_unmatched_move_flush() -> None:
    """Verify flush marker does not overtake an unmatched IN_MOVED_FROM in DelayedQueue."""
    from types import SimpleNamespace

    grouper = InotifyMoveEventGrouper()
    move_from = SimpleNamespace(
        ev=SimpleNamespace(wd=1, cookie=42, is_moved_from=True, is_moved_to=False, is_directory=False),
        src_path=b"/tmp/old.txt",
    )
    done = threading.Event()
    grouper.put_event(move_from)  # type: ignore[arg-type]
    assert grouper.put_flush_marker(done)

    # The unmatched move-from event must be delivered before the flush marker,
    # and the marker must never be mistaken for a move event.
    first = grouper.read_event()
    assert first == move_from
    assert not done.is_set()

    marker_item = grouper.read_event()
    assert marker_item is done

    # Closing the grouper while a flush marker sits behind another delayed move-from releases it.
    done2 = threading.Event()
    grouper.put_event(move_from)  # type: ignore[arg-type]
    assert grouper.put_flush_marker(done2)
    grouper.close()
    assert done2.is_set()


@pytest.mark.skipif(platform.is_windows(), reason="POSIX non-blocking pipe semantics")
def test_wake_pipe_concurrent_close() -> None:
    """Verify concurrent request(), disable(), and close() wake every registered waiter."""
    pipe = FlushWakePipe()
    waiters: list[threading.Event] = []
    lock = threading.Lock()
    barrier = threading.Barrier(4)

    def _requester() -> None:
        barrier.wait(timeout=5)
        for _ in range(50):
            ev = pipe.request()
            if ev is not None:
                with lock:
                    waiters.append(ev)

    threads = [threading.Thread(target=_requester) for _ in range(3)]
    for t in threads:
        t.start()
    barrier.wait(timeout=5)
    pipe.disable()
    pipe.close()
    for t in threads:
        t.join(timeout=5)
        assert not t.is_alive()
    assert all(ev.is_set() for ev in waiters)
