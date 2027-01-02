from __future__ import annotations

import threading
import time
from types import SimpleNamespace
from typing import Any, cast

import pytest

from watchdog.observers.inotify_move_event_grouper import InotifyMoveEventGrouper, PathedInotifyEvent
from watchdog.utils.move_pairer import DEFAULT_MOVE_GRACE_PERIOD, MovePairer


def _drain(pairer: MovePairer[Any, Any], count: int) -> list[object]:
    return [pairer.get() for _ in range(count)]


def _pathed(wd: int, *, cookie: int, path: bytes, is_from: bool = False, is_to: bool = False) -> PathedInotifyEvent:
    ev = SimpleNamespace(wd=wd, cookie=cookie, is_moved_from=is_from, is_moved_to=is_to, is_directory=True)
    return PathedInotifyEvent(cast("Any", ev), path)


@pytest.mark.parametrize(
    ("steps", "expected"),
    [
        (
            [("from", 10, "from:a"), ("ev", None, "mod:x"), ("to", 10, "to:b")],
            [("from:a", "to:b"), "mod:x"],
        ),
        (
            [("ev", None, "create:a"), ("to", 99, "to:ext")],
            ["create:a", "to:ext"],
        ),
        (
            [("from", None, "old:1"), ("from", None, "old:2"), ("to", None, "new:2")],
            ["old:1", ("old:2", "new:2")],
        ),
    ],
    ids=["in-place-order", "unmatched-move-to", "reused-key-fifo"],
)
def test_pairing_and_order(
    steps: list[tuple[str, int | None, str]],
    expected: list[object],
) -> None:
    pairer: MovePairer[int | None, str] = MovePairer(grace_period=5.0)
    for kind, key, val in steps:
        if kind == "from":
            pairer.put_move_from(key, val)
        elif kind == "to":
            pairer.put_move_to(key, val)
        else:
            pairer.put_event(val)
    assert _drain(pairer, len(expected)) == expected


def test_none_key_cleared_after_pair_and_expiry() -> None:
    pairer: MovePairer[None, str] = MovePairer(grace_period=5.0)
    pairer.put_move_from(None, "old:1")
    assert pairer.put_move_to(None, "new:1") == ("old:1", "new:1")
    assert pairer.get_pending(None) is None
    # Subsequent unmatched move_to must append instead of mutating the pair.
    assert pairer.put_move_to(None, "new:2") == "new:2"
    assert pairer.clear_pending() == []
    assert _drain(pairer, 2) == [("old:1", "new:1"), "new:2"]

    pairer.grace_period = 0.0
    pairer.put_move_from(None, "old:exp")
    assert pairer.get() == "old:exp"
    assert pairer.get_pending(None) is None
    assert pairer.put_move_to(None, "new:late") == "new:late"
    assert pairer.get() == "new:late"


@pytest.mark.parametrize("grace", [0.0, 0.02])
def test_unmatched_expiry(grace: float) -> None:
    pairer: MovePairer[int, str] = MovePairer(grace_period=grace)
    t0 = time.monotonic()
    pairer.put_move_from(1, "from:out")
    if grace == 0.0:
        pairer.on_batch_end()
        assert pairer.get_pending(1) is None
    assert pairer.get() == "from:out"
    if grace > 0.0:
        assert time.monotonic() - t0 >= 0.015


def test_wakeup_on_pair_and_grace_change() -> None:
    pairer: MovePairer[int, str] = MovePairer(grace_period=5.0)
    pairer.put_move_from(1, "from:a")
    out: list[object] = []
    th = threading.Thread(target=lambda: out.append(pairer.get()), daemon=True)
    t0 = time.monotonic()
    th.start()
    pairer.put_move_to(1, "to:b")
    th.join(timeout=2.0)
    assert not th.is_alive()
    assert out == [("from:a", "to:b")]
    assert time.monotonic() - t0 < 2.0

    # Lowering grace_period wakes a blocked consumer immediately.
    pairer.put_move_from(2, "from:c")
    out2: list[object] = []
    th2 = threading.Thread(target=lambda: out2.append(pairer.get()), daemon=True)
    t1 = time.monotonic()
    th2.start()
    pairer.grace_period = 0.0
    th2.join(timeout=2.0)
    assert not th2.is_alive()
    assert out2 == ["from:c"]
    assert time.monotonic() - t1 < 2.0

    # Reusing a pending key releases the previous slot and wakes a blocked reader.
    pairer.grace_period = 5.0
    pairer.put_move_from(3, "from:d1")
    out3: list[object] = []
    th3 = threading.Thread(target=lambda: out3.append(pairer.get()), daemon=True)
    t2 = time.monotonic()
    th3.start()
    pairer.put_move_from(3, "from:d2")
    th3.join(timeout=2.0)
    assert not th3.is_alive()
    assert out3 == ["from:d1"]
    assert time.monotonic() - t2 < 2.0


def test_purge_atomic_on_error_and_compacts() -> None:
    pairer: MovePairer[int | None, str] = MovePairer(grace_period=5.0)
    pairer.put_move_from(1, "from:drop")
    pairer.put_move_from(2, "from:keep")
    pairer.put_event("ev:drop")
    pairer.put_event("ev:keep")

    def _boom(item: object) -> bool:
        if item == "ev:drop":
            msg = "predicate failed"
            raise RuntimeError(msg)
        return isinstance(item, str) and item.endswith(":drop")

    with pytest.raises(RuntimeError, match="predicate failed"):
        pairer.purge(_boom)
    assert pairer.get_pending(1) == "from:drop"
    assert len(pairer._slots) == 4  # noqa: SLF001 - queue untouched on failure

    assert pairer.purge(lambda item: isinstance(item, str) and item.endswith(":drop")) == 2
    assert pairer.get_pending(1) is None
    assert len(pairer._slots) == 2  # noqa: SLF001 - compacted in place
    assert pairer.put_move_to(1, "to:after-purge") == "to:after-purge"

    pairer.put_move_from(None, "stale:3")
    assert pairer.clear_pending() == ["from:keep", "stale:3"]
    assert pairer.get_pending(None) is None
    assert pairer.put_move_to(None, "new:4") == "new:4"
    assert _drain(pairer, 3) == ["ev:keep", "to:after-purge", "new:4"]
    assert not pairer


def test_flush_fifo_and_expire() -> None:
    pairer: MovePairer[int, str] = MovePairer(grace_period=5.0)
    done = threading.Event()
    pairer.put_move_from(42, "from:a")
    assert pairer.put_flush_marker(done, expire_pending=True)
    assert pairer.find(lambda item: item is done) is None
    t0 = time.monotonic()
    assert pairer.get() == "from:a"
    assert pairer.get() is done
    assert time.monotonic() - t0 < 2.0

    # With expire_pending=False, move_to arriving before expiry still pairs ahead of done.
    done2 = threading.Event()
    pairer.put_move_from(99, "from:b")
    assert pairer.put_flush_marker(done2, expire_pending=False)
    pairer.put_move_to(99, "to:b")
    assert pairer.get() == ("from:b", "to:b")
    assert pairer.get() is done2


@pytest.mark.parametrize("n_consumers", [1, 3])
def test_close_wakes_consumers_and_sets_markers(n_consumers: int) -> None:
    pairer: MovePairer[int, str] = MovePairer(grace_period=5.0)
    marker = threading.Event()
    pairer.put_move_from(1, "from:stuck")
    pairer.put_flush_marker(marker)

    results: list[object | None] = []
    lock = threading.Lock()
    entered = threading.Barrier(n_consumers + 1)

    def _consume() -> None:
        entered.wait(timeout=2.0)
        item = pairer.get()
        with lock:
            results.append(item)

    threads = [threading.Thread(target=_consume, daemon=True) for _ in range(n_consumers)]
    for th in threads:
        th.start()
    entered.wait(timeout=2.0)
    remaining = pairer.close()
    for th in threads:
        th.join(timeout=2.0)
        assert not th.is_alive()

    assert results == [None] * n_consumers
    assert marker.is_set()
    assert remaining == ["from:stuck"]
    assert not pairer.put_flush_marker(threading.Event())


def test_grouper_purge_pairs_and_dir_replacement() -> None:
    assert InotifyMoveEventGrouper.delay == DEFAULT_MOVE_GRACE_PERIOD
    grouper = InotifyMoveEventGrouper(grace_period=5.0)

    # Paired move purged only if destination WD is removed, never source WD alone.
    ev_from = _pathed(10, cookie=1, path=b"/r/src/d", is_from=True)
    ev_to = _pathed(20, cookie=1, path=b"/r/dst/d", is_to=True)
    grouper.put_event(ev_from)
    assert grouper.get_queued_moved_from_event(1) is ev_from
    grouper.put_event(ev_to)
    grouper.purge_events_for_wds({cast("Any", 10)})
    assert grouper._pairer.find(lambda _it: True) == (ev_from, ev_to)  # noqa: SLF001
    grouper.purge_events_for_wds({cast("Any", 20)})
    assert not grouper._pairer  # noqa: SLF001

    # Replacing directory b with a (from a -> from b -> to b) must keep (from a, to b)
    # behind from b so expiring from b still sees the pending replacement.
    a_from = _pathed(1, cookie=11, path=b"/r/a", is_from=True)
    b_from = _pathed(1, cookie=12, path=b"/r/b", is_from=True)
    b_to = _pathed(1, cookie=11, path=b"/r/b", is_to=True)
    grouper.put_event(a_from)
    grouper.put_event(b_from)
    grouper.put_event(b_to)
    grouper._pairer.grace_period = 0.0  # noqa: SLF001
    first: Any = grouper.read_event()
    assert first is b_from
    assert grouper.has_pending_move_to_or_create(b"/r/b")
    assert grouper.read_event() == (a_from, b_to)
    grouper.close()
