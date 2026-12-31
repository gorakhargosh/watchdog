from __future__ import annotations

import logging
import math
import os
import threading
import time
from typing import TYPE_CHECKING, Any

import pytest

from watchdog.events import EventsLostEvent, FileCreatedEvent, FileSystemEvent, FileSystemEventHandler
from watchdog.observers.api import BaseObserver, EventEmitter, ObservedWatch
from watchdog.observers.polling import PollingObserver, PollingObserverVFS
from watchdog.utils.errors import ExceptionSource
from watchdog.utils.supervisor import EmitterState, RestartPolicy, _EmitterSupervisor

if TYPE_CHECKING:
    from pathlib import Path

    from watchdog.utils import Seconds

_LONG_POLICY = RestartPolicy(initial_delay=60.0, max_delay=60.0)


def _wait_until(predicate: object, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while not predicate():  # type: ignore[operator]
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.01)
    return True


def _stop_and_assert(obs: BaseObserver, timeout: float = 5.0, *, drain: bool = False) -> None:
    obs.stop(drain=drain)
    obs.join(timeout=timeout)
    assert not obs.is_alive()


class _IdleEmitter(EventEmitter):
    def queue_events(self, timeout: Seconds) -> None:
        self.stopped_event.wait(timeout)


class _StopOnceEmitter(EventEmitter):
    def queue_events(self, timeout: Seconds) -> None:
        self.stop()


def _raising_emitter(exc: Exception) -> tuple[type[EventEmitter], threading.Lock, list[int]]:
    lock = threading.Lock()
    calls = [0]

    class _RaisingEmitter(EventEmitter):
        def queue_events(self, timeout: Seconds) -> None:
            with lock:
                calls[0] += 1
            raise exc

    return _RaisingEmitter, lock, calls


def _flaky_emitter() -> tuple[type[EventEmitter], threading.Event]:
    lock = threading.Lock()
    attempts = 0
    started_second = threading.Event()

    class _FlakyEmitter(EventEmitter):
        def queue_events(self, timeout: Seconds) -> None:
            nonlocal attempts
            with lock:
                attempts += 1
                current = attempts
            if current == 1:
                raise ConnectionResetError("share dropped")
            started_second.set()
            self.stopped_event.wait(timeout)

    return _FlakyEmitter, started_second


class _RecordingHandler(FileSystemEventHandler):
    def __init__(self) -> None:
        super().__init__()
        self.events: list[FileSystemEvent] = []
        self.errors: list[tuple[Exception, ExceptionSource, ObservedWatch | None, bool]] = []
        self._cond = threading.Condition()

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
            self.errors.append((exc, source, watch, recoverable))
            self._cond.notify_all()

    def wait_for(self, predicate: object, timeout: float = 5.0) -> bool:
        deadline = time.monotonic() + timeout
        with self._cond:
            while not predicate(self.events, self.errors):  # type: ignore[operator]
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._cond.wait(timeout=remaining)
            return True

    def snapshot(
        self,
    ) -> tuple[list[FileSystemEvent], list[tuple[Exception, ExceptionSource, ObservedWatch | None, bool]]]:
        with self._cond:
            return list(self.events), list(self.errors)


@pytest.mark.parametrize(
    ("kwargs", "exc_type"),
    [
        pytest.param({"initial_delay": 0.0}, ValueError, id="zero-initial"),
        pytest.param({"initial_delay": -1.0}, ValueError, id="neg-initial"),
        pytest.param({"initial_delay": True}, ValueError, id="bool-initial"),
        pytest.param({"initial_delay": math.nan}, ValueError, id="nan-initial"),
        pytest.param({"initial_delay": 2.0, "max_delay": 1.0}, ValueError, id="max-lt-initial"),
        pytest.param({"backoff_factor": 0.5}, ValueError, id="factor-lt-1"),
        pytest.param({"reset_after": -0.1}, ValueError, id="neg-reset"),
        pytest.param({"max_retries": -1}, ValueError, id="neg-retries"),
        pytest.param({"max_retries": True}, ValueError, id="bool-retries"),
        pytest.param({"max_delay": math.inf}, ValueError, id="inf-max"),
    ],
)
def test_restart_policy_validation(kwargs: dict[str, object], exc_type: type[Exception]) -> None:
    with pytest.raises(exc_type):
        RestartPolicy(**kwargs)  # type: ignore[arg-type]


def test_restart_policy_backoff_and_runtime_validation() -> None:
    policy = RestartPolicy(initial_delay=0.1, max_delay=0.35, backoff_factor=2.0)
    assert [policy.delay_for_attempt(n) for n in (1, 2, 3, 10_000)] == pytest.approx([0.1, 0.2, 0.35, 0.35])
    with pytest.raises(TypeError):
        BaseObserver(EventEmitter, restart_policy=True)  # type: ignore[arg-type]
    obs = BaseObserver(EventEmitter)
    assert obs.restart_policy is None
    with pytest.raises(TypeError):
        obs.restart_policy = "invalid"  # type: ignore[assignment]


@pytest.mark.parametrize("hook_raises", [False, True], ids=["normal", "hook-raises"])
def test_recoverable_error_revives(caplog: pytest.LogCaptureFixture, *, hook_raises: bool) -> None:
    emitter_cls, started_second = _flaky_emitter()
    lock = threading.Lock()
    revived = threading.Event()
    revived_watches: list[ObservedWatch] = []

    class _ReviveObserver(BaseObserver):
        def on_emitter_revived(self, watch: ObservedWatch) -> None:
            with lock:
                revived_watches.append(watch)
            revived.set()
            if hook_raises:
                raise RuntimeError("boom in hook")

    obs = _ReviveObserver(emitter_cls, timeout=0.05, restart_policy=RestartPolicy(initial_delay=0.02, max_delay=0.05))
    handler = _RecordingHandler()
    watch = obs.schedule(handler, "/share")
    caplog.set_level(logging.INFO)
    obs.start()
    try:
        assert revived.wait(timeout=5.0)
        assert started_second.wait(timeout=5.0)
        assert handler.wait_for(lambda evs, errs: any(isinstance(e, EventsLostEvent) for e in evs) and len(errs) == 1)
        with lock:
            assert revived_watches == [watch]
        assert obs.emitter_states[watch] is EmitterState.RUNNING
        assert obs.is_healthy() is True
        _, errs = handler.snapshot()
        assert errs[0][1] is ExceptionSource.EMITTER
        assert errs[0][3] is True
        assert any("retrying" in rec.message for rec in caplog.records)
        assert any("revived" in rec.message for rec in caplog.records)
    finally:
        _stop_and_assert(obs)


@pytest.mark.parametrize(
    ("event_filter", "expect_gap"),
    [
        pytest.param([FileCreatedEvent], False, id="unrelated"),
        pytest.param([], False, id="empty"),
        pytest.param([EventsLostEvent], True, id="explicit"),
        pytest.param([FileSystemEvent], True, id="base-class"),
    ],
)
def test_revival_respects_event_filter(event_filter: list[type[FileSystemEvent]], *, expect_gap: bool) -> None:
    emitter_cls, _ = _flaky_emitter()
    revived = threading.Event()

    class _ReviveObserver(BaseObserver):
        def on_emitter_revived(self, watch: ObservedWatch) -> None:
            revived.set()

    obs = _ReviveObserver(emitter_cls, timeout=0.05, restart_policy=RestartPolicy(initial_delay=0.02))
    handler = _RecordingHandler()
    obs.schedule(handler, "/share", event_filter=event_filter)
    obs.start()
    try:
        # The dispatcher processes any gap event before calling the revival hook.
        assert revived.wait(timeout=5.0)
        events, _ = handler.snapshot()
        assert events == ([EventsLostEvent("/share", is_directory=True)] if expect_gap else [])
    finally:
        _stop_and_assert(obs)


def test_unrecoverable_error_does_not_retry() -> None:
    emitter_cls, lock, calls = _raising_emitter(PermissionError("denied"))
    obs = BaseObserver(emitter_cls, timeout=0.05, restart_policy=RestartPolicy(initial_delay=0.02))
    handler = _RecordingHandler()
    watch = obs.schedule(handler, "/secret")
    obs.start()
    try:
        assert handler.wait_for(lambda _evs, errs: len(errs) == 1)
        time.sleep(0.06)
        with lock:
            assert calls[0] == 1
        assert obs.emitter_states[watch] is EmitterState.FAILED
        assert obs.is_healthy() is False
        assert not obs._supervisor._threads  # noqa: SLF001
        assert handler.snapshot()[1][0][3] is False
    finally:
        _stop_and_assert(obs)


@pytest.mark.parametrize("max_retries", [0, 2])
def test_max_retries_exhausted_marks_failed(caplog: pytest.LogCaptureFixture, max_retries: int) -> None:
    emitter_cls, lock, starts = _raising_emitter(TimeoutError("still down"))
    policy = RestartPolicy(initial_delay=0.01, max_delay=0.02, max_retries=max_retries)
    obs = BaseObserver(emitter_cls, timeout=0.05, restart_policy=policy)
    handler = _RecordingHandler()
    watch = obs.schedule(handler, "/flaky")
    caplog.set_level(logging.ERROR)
    obs.start()
    try:
        expected = max_retries + 1
        assert handler.wait_for(lambda _evs, errs: len(errs) == expected)
        assert _wait_until(lambda: obs.emitter_states.get(watch) is EmitterState.FAILED)
        with lock:
            assert starts[0] == expected
        assert obs.is_healthy() is False
        assert any("Giving up" in rec.message for rec in caplog.records)
    finally:
        _stop_and_assert(obs)


def test_polling_revives_after_dir_renamed_away_and_back(tmp_path: Path) -> None:
    watch_dir = tmp_path / "watch_dir"
    moved_dir = tmp_path / "moved_dir"
    watch_dir.mkdir()
    revived = threading.Event()

    class _RevivePollingObserver(PollingObserver):
        def on_emitter_revived(self, watch: ObservedWatch) -> None:
            revived.set()

    policy = RestartPolicy(initial_delay=0.02, max_delay=0.05, restart_on_stop=True)
    obs = _RevivePollingObserver(timeout=0.05, restart_policy=policy)
    handler = _RecordingHandler()
    watch = obs.schedule(handler, str(watch_dir), recursive=False)
    obs.start()
    try:
        assert obs.is_healthy() is True
        try:
            watch_dir.rename(moved_dir)
        except PermissionError:
            pytest.skip("Platform forbids renaming an open watched directory")
        assert _wait_until(lambda: obs.emitter_states.get(watch) is EmitterState.RECOVERING)
        assert obs.is_healthy() is False

        moved_dir.rename(watch_dir)
        assert revived.wait(timeout=5.0)
        assert obs.emitter_states[watch] is EmitterState.RUNNING
        assert obs.is_healthy() is True

        created = watch_dir / "back.txt"
        created.write_text("ok")
        assert handler.wait_for(
            lambda evs, _errs: (
                any(isinstance(e, EventsLostEvent) for e in evs)
                and any(isinstance(e, FileCreatedEvent) and e.src_path == str(created) for e in evs)
            )
        )
    finally:
        _stop_and_assert(obs)


@pytest.mark.parametrize("action", ["disable", "stop", "unschedule_and_drain"])
def test_cancel_long_backoff(action: str) -> None:
    emitter_cls, _, _ = _raising_emitter(ConnectionResetError("offline"))
    obs = BaseObserver(emitter_cls, timeout=0.05, restart_policy=_LONG_POLICY)
    w1 = obs.schedule(_RecordingHandler(), "/one")
    w2 = obs.schedule(_RecordingHandler(), "/two") if action == "unschedule_and_drain" else None
    obs.start()
    try:
        assert _wait_until(lambda: obs.emitter_states.get(w1) is EmitterState.RECOVERING)
        if action == "disable":
            obs.restart_policy = None
            assert obs.emitter_states[w1] is EmitterState.FAILED
        elif action == "stop":
            start = time.monotonic()
            _stop_and_assert(obs, timeout=2.0)
            assert time.monotonic() - start < 1.0
        else:
            assert w2 is not None
            assert _wait_until(lambda: obs.emitter_states.get(w2) is EmitterState.RECOVERING)
            obs.unschedule(w1)
            assert w1 not in obs.emitter_states
            assert obs.emitter_states[w2] is EmitterState.RECOVERING
            _stop_and_assert(obs, timeout=2.0, drain=True)
            assert obs.drain_completed is True
    finally:
        if obs.is_alive():
            _stop_and_assert(obs, timeout=2.0)


@pytest.mark.parametrize("policy", [RestartPolicy(), None], ids=["healthy", "disabled-crashing"])
def test_no_supervisor_thread_when_not_needed(policy: RestartPolicy | None) -> None:
    emitter_cls = _IdleEmitter if policy is not None else _raising_emitter(ConnectionResetError("offline"))[0]
    obs = BaseObserver(emitter_cls, timeout=0.05, restart_policy=policy)
    handler = _RecordingHandler()
    obs.schedule(handler, "/ok")
    obs.start()
    try:
        if policy is None:
            assert handler.wait_for(lambda _evs, errs: len(errs) == 1)
        assert not any(t.name == "watchdog-supervisor" for t in threading.enumerate())
    finally:
        _stop_and_assert(obs)


@pytest.mark.parametrize("fail_in", ["init", "start"])
def test_revival_failure_emits_no_false_revival(fail_in: str) -> None:
    lock = threading.Lock()
    count = [0]
    revived = threading.Event()

    def _next_error() -> Exception | None:
        with lock:
            count[0] += 1
            n = count[0]
        if n == 2:
            return FileNotFoundError("still missing")
        if n == 3:
            return PermissionError("denied on retry")
        return None

    class _FailingReviveEmitter(EventEmitter):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            if fail_in == "init" and (err := _next_error()) is not None:
                raise err
            super().__init__(*args, **kwargs)

        def start(self) -> None:
            if fail_in == "start" and (err := _next_error()) is not None:
                raise err
            super().start()

        def queue_events(self, timeout: Seconds) -> None:
            raise ConnectionResetError("initial drop")

    class _ReviveObserver(BaseObserver):
        def on_emitter_revived(self, watch: ObservedWatch) -> None:
            revived.set()

    policy = RestartPolicy(initial_delay=0.01, max_delay=0.02, max_retries=5)
    obs = _ReviveObserver(_FailingReviveEmitter, timeout=0.05, restart_policy=policy)
    handler = _RecordingHandler()
    watch = obs.schedule(handler, "/missing")
    obs.start()
    try:
        assert handler.wait_for(lambda _evs, errs: len(errs) == 2)
        assert _wait_until(lambda: obs.emitter_states.get(watch) is EmitterState.FAILED)
        assert not revived.is_set()
        evs, errs = handler.snapshot()
        assert not any(isinstance(e, EventsLostEvent) for e in evs)
        assert errs[-1][3] is False
    finally:
        _stop_and_assert(obs)


def test_stale_exit_after_unschedule_reschedule() -> None:
    obs = BaseObserver(_IdleEmitter, timeout=0.05, restart_policy=_LONG_POLICY)
    handler = _RecordingHandler()
    old_watch = obs.schedule(handler, "/same")
    obs.start()
    try:
        old_emitter = obs._emitter_for_watch[old_watch]  # noqa: SLF001
        obs.unschedule(old_watch)
        new_watch = obs.schedule(handler, "/same")
        obs._on_emitter_exit(old_emitter, ConnectionResetError("late exit"))  # noqa: SLF001
        assert obs.emitter_states[new_watch] is EmitterState.RUNNING
        assert obs.is_healthy() is True
    finally:
        _stop_and_assert(obs)


@pytest.mark.parametrize("switch_mid_backoff", [False, True], ids=["initially-false", "switch-to-false"])
def test_restart_on_stop_false(*, switch_mid_backoff: bool) -> None:
    policy = (
        RestartPolicy(initial_delay=60.0, max_delay=60.0, restart_on_stop=True)
        if switch_mid_backoff
        else RestartPolicy(initial_delay=0.01, restart_on_stop=False)
    )
    obs = BaseObserver(_StopOnceEmitter, timeout=0.05, restart_policy=policy)
    watch = obs.schedule(_RecordingHandler(), "/stop")
    obs.start()
    try:
        if switch_mid_backoff:
            assert _wait_until(lambda: obs.emitter_states.get(watch) is EmitterState.RECOVERING)
            obs.restart_policy = RestartPolicy(initial_delay=60.0, max_delay=60.0, restart_on_stop=False)
        else:
            assert _wait_until(lambda: obs.emitter_states.get(watch) is EmitterState.STOPPED)
            time.sleep(0.05)
        assert _wait_until(lambda: obs.emitter_states.get(watch) is EmitterState.STOPPED)
    finally:
        _stop_and_assert(obs)


def test_reset_after_with_injected_clock() -> None:
    now = 0.0
    sup = _EmitterSupervisor(
        RestartPolicy(initial_delay=1.0, max_delay=10.0, max_retries=2, reset_after=30.0),
        lambda _w, _g, _e: None,
        clock=lambda: now,
    )
    watch = ObservedWatch("/clock", recursive=False)
    dummy_emitter = EventEmitter(event_queue=None, watch=watch)  # type: ignore[arg-type]
    try:
        gen = sup.register_watch(watch, dummy_emitter)
        sup.mark_started(watch, dummy_emitter)

        assert sup.schedule_revival(watch, dummy_emitter, ConnectionResetError(), is_retryable=True).attempts == 1

        # Uptime below reset_after keeps the retry counter advancing.
        sup.prepare_revival(watch, gen, dummy_emitter)
        now = 29.0
        assert sup.schedule_revival(watch, dummy_emitter, ConnectionResetError(), is_retryable=True).attempts == 2
        assert sup.schedule_revival(watch, dummy_emitter, ConnectionResetError(), is_retryable=True).exhausted is True

        # Stable uptime past reset_after clears the retry counter without re-registering.
        sup.prepare_revival(watch, gen, dummy_emitter)
        now = 60.0
        reset = sup.schedule_revival(watch, dummy_emitter, ConnectionResetError(), is_retryable=True)
        assert reset.scheduled is True
        assert reset.attempts == 1
    finally:
        for thread in sup.shutdown():
            thread.join(timeout=2.0)


def test_polling_vfs_accepts_restart_policy(tmp_path: Path) -> None:
    obs = PollingObserverVFS(
        stat=os.stat,
        listdir=os.scandir,
        polling_interval=0.05,
        restart_policy=RestartPolicy(initial_delay=0.05),
    )
    assert obs.restart_policy is not None
    watch = obs.schedule(_RecordingHandler(), str(tmp_path))
    obs.start()
    try:
        assert obs.emitter_states[watch] is EmitterState.RUNNING
    finally:
        _stop_and_assert(obs)
