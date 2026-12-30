""":module: watchdog.utils.supervisor
:synopsis: Emitter health-state types, restart policies, and revival scheduling.
:author: Prateek Dagar (@prateek-dagar)

Configure retry and revival log verbosity via standard Python logging::

    logging.getLogger("watchdog.utils.supervisor").setLevel(logging.DEBUG)
"""

from __future__ import annotations

import heapq
import logging
import math
import threading
import time
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable

    import watchdog.observers.api

logger = logging.getLogger(__name__)

__all__ = ["EmitterState", "RestartPolicy", "classify_emitter_state"]


def _validate_policy(policy: RestartPolicy | None) -> None:
    if policy is not None and not isinstance(policy, RestartPolicy):
        error = f"restart_policy must be a RestartPolicy or None (got {policy!r})"
        raise TypeError(error)


def _check_non_negative(name: str, value: float) -> None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
        error = f"{name} must be a finite non-negative number (got {value!r})"
        raise ValueError(error)


class EmitterState(StrEnum):
    """Observed lifecycle state of a scheduled emitter thread."""

    PENDING = "pending"
    """Scheduled, but the emitter thread has not been started yet."""

    RUNNING = "running"
    """The emitter thread is alive and has not recorded an unhandled exception."""

    RECOVERING = "recovering"
    """Waiting on a backoff timer before launching a replacement emitter."""

    FAILED = "failed"
    """The emitter exited (or recorded) an unhandled exception without a pending retry."""

    STOPPED = "stopped"
    """The emitter thread was started and exited cleanly without an exception."""


@dataclass(frozen=True, slots=True)
class RestartPolicy:
    """Backoff and eligibility policy for automatic emitter revival.

    Pass an instance to :class:`watchdog.observers.api.BaseObserver` (or assign
    ``observer.restart_policy`` at runtime) to automatically replace emitters
    that exit unexpectedly.

    :param initial_delay:
        Delay in seconds before the first retry attempt (must be ``> 0``).
    :param max_delay:
        Maximum backoff delay in seconds between retries (must be ``>= initial_delay``).
    :param backoff_factor:
        Exponential multiplier applied after each failed attempt (must be ``>= 1.0``).
    :param max_retries:
        Maximum number of consecutive retry attempts before giving up, or
        ``None`` to keep retrying until unscheduled or stopped.
    :param reset_after:
        Healthy uptime in seconds after which the retry counter resets on the
        next exit (prevents flapping mounts from hot-looping).
    :param restart_on_stop:
        When ``True`` (the default), unexpected clean exits while a watch is
        still scheduled (for example, a watched directory renamed away and
        later restored) also trigger revival.
    """

    # TODO: Allow specifying custom retryable exception types
    # (e.g. tuple[type[Exception], ...]) on RestartPolicy.
    # TODO: Consider optional backoff jitter, per-watch RestartPolicy overrides
    # on schedule(), and exposing restart_counts / EmitterStatus if requested.
    initial_delay: float = 0.1
    max_delay: float = 10.0
    backoff_factor: float = 2.0
    max_retries: int | None = None
    reset_after: float = 30.0
    restart_on_stop: bool = True

    def __post_init__(self) -> None:
        for name, value in (
            ("initial_delay", self.initial_delay),
            ("max_delay", self.max_delay),
            ("backoff_factor", self.backoff_factor),
            ("reset_after", self.reset_after),
        ):
            _check_non_negative(name, value)
        if self.initial_delay == 0:
            error = f"initial_delay must be > 0 (got {self.initial_delay!r})"
            raise ValueError(error)
        if self.max_delay < self.initial_delay:
            error = f"max_delay must be >= initial_delay (got {self.max_delay!r} < {self.initial_delay!r})"
            raise ValueError(error)
        if self.backoff_factor < 1.0:
            error = f"backoff_factor must be >= 1.0 (got {self.backoff_factor!r})"
            raise ValueError(error)
        if self.max_retries is not None and (
            isinstance(self.max_retries, bool) or not isinstance(self.max_retries, int) or self.max_retries < 0
        ):
            error = f"max_retries must be a non-negative int or None (got {self.max_retries!r})"
            raise ValueError(error)

    def delay_for_attempt(self, attempt: int) -> float:
        """Return the backoff delay in seconds for 1-based ``attempt``."""
        if attempt <= 1 or self.backoff_factor == 1.0:
            return self.initial_delay
        try:
            delay = self.initial_delay * (self.backoff_factor ** (attempt - 1))
        except OverflowError:
            return self.max_delay
        return min(self.max_delay, delay)


def classify_emitter_state(
    emitter: watchdog.observers.api.EventEmitter,
    recorded_exc: Exception | None = None,
) -> EmitterState:
    """Classify the current :class:`EmitterState` of ``emitter``.

    Uses only public thread/emitter state (no locks or filesystem I/O).

    :param emitter:
        The emitter instance to inspect.
    :param recorded_exc:
        Exception recorded for ``emitter.watch`` by the observer, if any.
    :returns:
        The inferred :class:`EmitterState`.
    """
    if recorded_exc is not None or emitter.exception is not None:
        return EmitterState.FAILED
    if emitter.is_alive():
        return EmitterState.RUNNING
    if emitter.ident is None:
        return EmitterState.PENDING
    return EmitterState.STOPPED


@dataclass(frozen=True, slots=True)
class _RevivalOutcome:
    scheduled: bool
    attempts: int
    delay: float = 0.0
    exhausted: bool = False


def _log_revival_outcome(
    watch: watchdog.observers.api.ObservedWatch,
    exc: Exception | None,
    outcome: _RevivalOutcome,
) -> None:
    if outcome.exhausted:
        logger.error(
            "Giving up restarting emitter for %r after %d attempt(s)",
            watch,
            outcome.attempts,
            exc_info=exc,
        )
    elif outcome.scheduled:
        reason = f"{type(exc).__name__}: {exc}" if exc is not None else "emitter stopped"
        log_fn = logger.warning if outcome.attempts == 1 else logger.debug
        log_fn(
            "Emitter for %r exited (%s); retrying in %.2fs (attempt %d)", watch, reason, outcome.delay, outcome.attempts
        )


@dataclass(slots=True)
class _WatchRevivalState:
    generation: int = 0
    attempts: int = 0
    started_at: float | None = None
    recovering: bool = False
    emitter: watchdog.observers.api.EventEmitter | None = None


class _EmitterSupervisor:
    """Lazy single-thread backoff scheduler for automatic emitter revival.

    All internal state is guarded by its own leaf lock (``self._lock``). The
    ``revive_fn`` callback is always invoked outside ``self._lock`` so lock
    ordering remains strictly ``BaseObserver._lock -> _exceptions_lock ->
    _EmitterSupervisor._lock``.
    """

    def __init__(
        self,
        policy: RestartPolicy | None,
        revive_fn: Callable[[watchdog.observers.api.ObservedWatch, int, watchdog.observers.api.EventEmitter], None],
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        _validate_policy(policy)
        self._policy = policy
        self._revive_fn = revive_fn
        self._clock = clock
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._states: dict[watchdog.observers.api.ObservedWatch, _WatchRevivalState] = {}
        self._heap: list[
            tuple[float, int, int, bool, watchdog.observers.api.ObservedWatch, watchdog.observers.api.EventEmitter]
        ] = []
        self._seq = 0
        self._threads: list[threading.Thread] = []
        self._running = False
        self._shutdown = False

    @property
    def policy(self) -> RestartPolicy | None:
        with self._lock:
            return self._policy

    def set_policy(self, policy: RestartPolicy | None) -> None:
        """Update the restart policy at runtime; ``None`` cancels pending revivals."""
        _validate_policy(policy)
        with self._cond:
            self._policy = policy
            if policy is None:
                self._clear_pending(drop_watches=False)
            self._cond.notify_all()

    def register_watch(
        self,
        watch: watchdog.observers.api.ObservedWatch,
        emitter: watchdog.observers.api.EventEmitter,
    ) -> int:
        """Initialize or bump the generation token for ``watch`` and bind ``emitter``."""
        with self._lock:
            state = self._states.get(watch)
            if state is None:
                state = _WatchRevivalState(generation=1, emitter=emitter)
                self._states[watch] = state
            else:
                state.generation += 1
                state.attempts = 0
                state.started_at = None
                state.recovering = False
                state.emitter = emitter
            return state.generation

    def mark_started(
        self,
        watch: watchdog.observers.api.ObservedWatch,
        emitter: watchdog.observers.api.EventEmitter,
    ) -> None:
        """Record the launch timestamp for stability-window backoff resets."""
        with self._lock:
            state = self._states.get(watch)
            if state is not None and state.emitter is emitter and not state.recovering:
                state.started_at = self._clock()

    def is_current(self, watch: watchdog.observers.api.ObservedWatch, generation: int) -> bool:
        with self._lock:
            state = self._states.get(watch)
            return not self._shutdown and state is not None and state.generation == generation

    def recovering_watches(self) -> set[watchdog.observers.api.ObservedWatch]:
        with self._lock:
            return {watch for watch, state in self._states.items() if state.recovering}

    def schedule_revival(
        self,
        watch: watchdog.observers.api.ObservedWatch,
        emitter: watchdog.observers.api.EventEmitter,
        exc: Exception | None,
        *,
        is_retryable: bool,
    ) -> _RevivalOutcome:
        """Schedule a revival retry if policy allows.

        Callers should pass the returned outcome to ``_log_revival_outcome()``
        after releasing any locks they hold.
        """
        with self._cond:
            state = self._states.get(watch)
            if state is None or state.emitter is not emitter:
                return _RevivalOutcome(scheduled=False, attempts=0)
            policy = self._policy
            if self._shutdown or policy is None or not is_retryable:
                state.recovering = False
                return _RevivalOutcome(scheduled=False, attempts=0)
            now = self._clock()
            if state.started_at is not None and (now - state.started_at) >= policy.reset_after:
                state.attempts = 0
            if policy.max_retries is not None and state.attempts >= policy.max_retries:
                state.recovering = False
                return _RevivalOutcome(scheduled=False, attempts=state.attempts, exhausted=True)
            prev_attempts = state.attempts
            prev_recovering = state.recovering
            prev_started_at = state.started_at
            state.attempts += 1
            attempt = state.attempts
            delay = policy.delay_for_attempt(attempt)
            state.recovering = True
            state.started_at = None
            self._seq += 1
            entry = (now + delay, self._seq, state.generation, exc is None, watch, emitter)
            heapq.heappush(self._heap, entry)
            try:
                self._ensure_thread_locked()
            except BaseException:
                state.attempts = prev_attempts
                state.recovering = prev_recovering
                state.started_at = prev_started_at
                state.generation += 1
                self._heap.remove(entry)
                heapq.heapify(self._heap)
                raise
            self._cond.notify_all()
            return _RevivalOutcome(scheduled=True, attempts=attempt, delay=delay)

    def prepare_revival(
        self,
        watch: watchdog.observers.api.ObservedWatch,
        generation: int,
        new_emitter: watchdog.observers.api.EventEmitter,
    ) -> int:
        """Bind ``new_emitter`` and clear ``recovering`` before starting it.

        Updating state before ``new_emitter.start()`` ensures an immediate
        post-start crash can schedule the next retry without being overwritten.
        """
        with self._lock:
            state = self._states.get(watch)
            if state is None or state.generation != generation:
                return 0
            state.emitter = new_emitter
            state.recovering = False
            state.started_at = self._clock()
            return state.attempts

    def cancel(self, watch: watchdog.observers.api.ObservedWatch) -> None:
        """Cancel any pending revival for ``watch`` and drop its tracking state."""
        with self._cond:
            self._states.pop(watch, None)
            self._cond.notify_all()

    def _clear_pending(self, *, drop_watches: bool) -> None:
        if drop_watches:
            self._states.clear()
        else:
            for state in self._states.values():
                state.generation += 1
                state.recovering = False
                state.attempts = 0
                state.started_at = None
        self._heap.clear()

    def cancel_all(self, *, drop_watches: bool = True) -> None:
        """Cancel all pending revivals; optionally drop watch tracking state."""
        with self._cond:
            self._clear_pending(drop_watches=drop_watches)
            self._cond.notify_all()

    def shutdown(self) -> list[threading.Thread]:
        """Stop the supervisor permanently and return live threads to join unlocked."""
        with self._cond:
            self._shutdown = True
            self._states.clear()
            self._heap.clear()
            threads = [thread for thread in self._threads if thread.is_alive()]
            self._threads.clear()
            self._cond.notify_all()
            return threads

    def _ensure_thread_locked(self) -> None:
        if not self._running:
            self._threads = [thread for thread in self._threads if thread.is_alive()]
            thread = threading.Thread(target=self._run, name="watchdog-supervisor", daemon=True)
            thread.start()
            self._threads.append(thread)
            self._running = True

    def _run(self) -> None:
        while True:
            due: tuple[int, watchdog.observers.api.ObservedWatch, watchdog.observers.api.EventEmitter] | None = None
            with self._cond:
                while True:
                    if self._shutdown or not self._heap:
                        self._running = False
                        return
                    retry_at, _seq, gen, from_stop, watch, old_emitter = self._heap[0]
                    state = self._states.get(watch)
                    policy = self._policy
                    if (
                        policy is None
                        or state is None
                        or state.generation != gen
                        or state.emitter is not old_emitter
                        or not state.recovering
                        or (from_stop and not policy.restart_on_stop)
                        or (policy.max_retries is not None and state.attempts > policy.max_retries)
                    ):
                        if (
                            state is not None
                            and state.generation == gen
                            and state.emitter is old_emitter
                            and state.recovering
                        ):
                            state.recovering = False
                        heapq.heappop(self._heap)
                        continue
                    remaining = retry_at - self._clock()
                    if remaining <= 0:
                        heapq.heappop(self._heap)
                        due = (gen, watch, old_emitter)
                        break
                    self._cond.wait(timeout=remaining)
            if due is not None:
                gen, watch, old_emitter = due
                try:
                    self._revive_fn(watch, gen, old_emitter)
                except Exception:
                    logger.exception("Error reviving emitter for %r", watch)
