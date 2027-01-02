from __future__ import annotations

import threading
import time
from types import SimpleNamespace

import pytest

from watchdog.utils import delayed_queue
from watchdog.utils.delayed_queue import DelayedQueue


def _make_queue(delay: float) -> DelayedQueue[str]:
    with pytest.warns(DeprecationWarning, match="'DelayedQueue' is deprecated"):
        return DelayedQueue[str](delay)


@pytest.mark.flaky(max_runs=5, min_passes=1)
def test_delayed_get():
    delay = 2
    q = _make_queue(delay)
    q.put("", delay=True)
    inserted = time.monotonic()
    q.get()
    elapsed = time.monotonic() - inserted
    # The lower bound is what proves the delay was honoured. The upper bound
    # only has to catch a doubled delay or a blocking get(), so leave it
    # generous: CI runs with `pytest -n auto`, and a worker can be descheduled
    # for a moment right after `sleep()` returns. Wall-clock time is not
    # suitable here, the queue itself relies on the monotonic clock.
    assert delay - 0.01 < elapsed < delay * 1.5


@pytest.mark.flaky(max_runs=5, min_passes=1)
def test_nondelayed_get():
    q = _make_queue(2)
    q.put("")
    inserted = time.monotonic()
    q.get()
    elapsed = time.monotonic() - inserted
    # Far less than 1 second
    assert elapsed < 1


@pytest.mark.parametrize("clock_adjustment", [-3600, 0, 3600])
def test_delay_ignores_wall_clock_adjustments(monkeypatch, clock_adjustment):
    elapsed = 0.0
    wall_time = 10000.0
    waits = []

    clock = SimpleNamespace(monotonic=lambda: elapsed, time=lambda: wall_time)
    monkeypatch.setattr(delayed_queue, "time", clock)

    def wait(_self, timeout=None):
        nonlocal elapsed, wall_time
        waits.append(timeout)
        if timeout is not None:
            elapsed += timeout
            wall_time += timeout
        return False

    monkeypatch.setattr(threading.Condition, "wait", wait)
    queue = _make_queue(1)

    queue.put("event", delay=True)
    elapsed += 0.25
    wall_time += 0.25 + clock_adjustment

    assert queue.get() == "event"
    assert waits == [0.75]


@pytest.mark.parametrize("parameterized", [False, True])
def test_deprecated_delayed_queue(*, parameterized: bool) -> None:
    with pytest.warns(
        DeprecationWarning,
        match=r"'DelayedQueue' is deprecated and will be removed in 9\.0\.0",
    ) as record:
        queue = DelayedQueue[str](2) if parameterized else DelayedQueue(2)
    if not parameterized:
        assert record[0].filename == __file__
    assert queue.delay == 2


def test_delay_attribute():
    queue = _make_queue(2)
    assert queue.delay == 2


def test_deprecated_delay_sec_attribute():
    queue = _make_queue(2)

    with pytest.warns(
        DeprecationWarning,
        match=r"'delay_sec' is deprecated and will be removed in 9\.0\.0, use 'delay' instead",
    ) as record:
        assert queue.delay_sec == 2
    # The warning points at the caller, not at watchdog.
    assert record[0].filename == __file__

    with pytest.warns(DeprecationWarning, match="'delay_sec' is deprecated"):
        queue.delay_sec = 3
    assert queue.delay == 3


@pytest.mark.parametrize("remove_while_sleeping", [False, True])
def test_mixed_delays(monkeypatch, remove_while_sleeping):
    q = _make_queue(0.25)
    q.put("a", delay=False)
    q.put("b", delay=True)
    q.put("c", delay=False)

    if remove_while_sleeping:
        entered_wait = threading.Event()
        allow_wakeup = threading.Event()
        orig_wait = threading.Condition.wait
        signaled = False

        def synchronized_wait(self: threading.Condition, timeout: float | None = None) -> bool:
            nonlocal signaled
            if timeout is not None and not signaled:
                signaled = True
                entered_wait.set()
            return orig_wait(self, timeout=timeout)

        monkeypatch.setattr(threading.Condition, "wait", synchronized_wait)

        def _consumer(results: list[str | None]) -> None:
            results.append(q.get())  # "a"
            results.append(q.get())  # enters sleep on "b", then returns "c" after "b" is removed

        results: list[str | None] = []
        t = threading.Thread(target=_consumer, args=(results,), daemon=True)
        t.start()
        assert entered_wait.wait(timeout=2.0)
        assert q.remove(lambda x: x == "b") == "b"
        allow_wakeup.set()
        t.join(timeout=2.0)
        assert not t.is_alive()
        assert results == ["a", "c"]
    else:
        q.delay = 0.01
        assert [q.get() for _ in range(3)] == ["a", "b", "c"]

    q.close()
    assert q.get() is None


def test_delayed_get_wakes_on_remove_clear_and_close():
    # Removing the delayed head should immediately wake get() for the next ready item.
    q = _make_queue(2.0)
    q.put("a", delay=True)
    q.put("b", delay=False)
    out: list[str | None] = []
    t = threading.Thread(target=lambda: out.append(q.get()), daemon=True)
    start = time.monotonic()
    t.start()
    time.sleep(0.05)
    assert q.remove(lambda x: x == "a") == "a"
    t.join(timeout=1.0)
    elapsed = time.monotonic() - start
    assert not t.is_alive()
    assert out == ["b"]
    assert elapsed < 0.8

    # Closing the queue while waiting on a delayed head should immediately return None.
    q2 = _make_queue(2.0)
    q2.put("a", delay=True)
    out2: list[str | None] = []
    t2 = threading.Thread(target=lambda: out2.append(q2.get()), daemon=True)
    start2 = time.monotonic()
    t2.start()
    time.sleep(0.05)
    q2.close()
    t2.join(timeout=1.0)
    elapsed2 = time.monotonic() - start2
    assert not t2.is_alive()
    assert out2 == [None]
    assert elapsed2 < 0.8

    # Clearing the queue while waiting on a delayed head should wake and pick up a new ready item.
    q3 = _make_queue(2.0)
    q3.put("a", delay=True)
    out3: list[str | None] = []
    t3 = threading.Thread(target=lambda: out3.append(q3.get()), daemon=True)
    start3 = time.monotonic()
    t3.start()
    time.sleep(0.05)
    q3.clear()
    q3.put("c", delay=False)
    t3.join(timeout=1.0)
    elapsed3 = time.monotonic() - start3
    assert not t3.is_alive()
    assert out3 == ["c"]
    assert elapsed3 < 0.8
