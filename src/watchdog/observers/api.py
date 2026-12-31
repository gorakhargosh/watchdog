from __future__ import annotations

import contextlib
import logging
import os
import queue
import threading
from collections import defaultdict
from pathlib import Path
from typing import TYPE_CHECKING

from watchdog.events import EventsLostEvent, FileSystemMovedEvent
from watchdog.utils import BaseThread
from watchdog.utils.bricks import _EMPTY, SkipRepeatsQueue
from watchdog.utils.errors import ExceptionSource, is_recoverable_error
from watchdog.utils.supervisor import (
    EmitterState,
    RestartPolicy,
    _EmitterSupervisor,
    _log_revival_outcome,
    _RevivalOutcome,
    classify_emitter_state,
)

if TYPE_CHECKING:
    import types
    from collections.abc import Callable, Iterable
    from typing import Any, Self

    from watchdog.events import FileSystemEvent, FileSystemEventHandler
    from watchdog.utils import Seconds

logger = logging.getLogger(__name__)

DEFAULT_EMITTER_TIMEOUT: Seconds = 1.0
DEFAULT_OBSERVER_TIMEOUT: Seconds = 1.0


class _DrainSentinel:
    """Internal FIFO barrier placed on the event queue to wait for prior events to dispatch.

    Uses default identity equality so ``SkipRepeatsQueue`` never deduplicates
    a sentinel against any other queued item.
    """

    __slots__ = ("completed", "done_event")

    def __init__(self) -> None:
        self.done_event = threading.Event()
        self.completed = False


class _EmitterErrorBarrier:
    """Internal FIFO item delivering an emitter exception to the dispatcher thread.

    Uses default identity equality so ``SkipRepeatsQueue`` never deduplicates
    error notifications.
    """

    __slots__ = ("exc", "recoverable", "watch")

    def __init__(self, watch: ObservedWatch, exc: Exception, *, recoverable: bool) -> None:
        self.watch = watch
        self.exc = exc
        self.recoverable = recoverable


class _EmitterRevivedBarrier:
    """Internal FIFO item delivering an emitter revival notification to the dispatcher thread."""

    __slots__ = ("watch",)

    def __init__(self, watch: ObservedWatch) -> None:
        self.watch = watch


class EventQueue(SkipRepeatsQueue):
    """Thread-safe event queue based on a special queue that skips adding
    the same event (:class:`watchdog.events.FileSystemEvent`) multiple times
    consecutively. Thus avoiding dispatching multiple event handling
    calls when multiple identical events are produced quicker than an observer
    can consume them.

    :param maxsize:
        Maximum number of items allowed in the queue. If <= 0, the queue size is infinite.
    :type maxsize:
        ``int``
    """

    def _is_distinct(self, item: Any) -> bool:
        # An event from an unscheduled watch must not suppress the first
        # identical event from a new registration on the same path.
        last = self._last_item
        if (
            type(item) is tuple
            and type(last) is tuple
            and len(item) == len(last) == 2
            and isinstance(item[1], ObservedWatch)
            and item[1] is not last[1]
        ):
            return True
        return super()._is_distinct(item)

    def _discard_sentinel(self, sentinel: object) -> bool:
        """Delete an unconsumed control item from the queue if it is still waiting.

        Called when the dispatcher thread exits before it could pop ``sentinel``,
        so control items (drain or stop sentinels) are not left sitting in the queue
        as unfinished tasks. Returns ``True`` if an item was removed, ``False`` if it
        had already been popped.
        """
        # self.mutex is queue.Queue's internal threading.Lock protecting self.queue
        # and self.unfinished_tasks from concurrent put()/get() calls.
        with self.mutex:
            for idx, item in enumerate(self.queue):
                if item is sentinel:
                    del self.queue[idx]
                    if self._last_item is sentinel:
                        self._last_item = self.queue[-1] if self.queue else _EMPTY
                    self.unfinished_tasks -= 1
                    if self.unfinished_tasks == 0:
                        self.all_tasks_done.notify_all()
                    self.not_full.notify()
                    return True
        return False


class ObservedWatch:
    """An scheduled watch.

    :param path:
        Path string.
    :type path:
        ``str`` or :class:`pathlib.Path`
    :param recursive:
        ``True`` if watch should include subdirectories; ``False`` otherwise.
    :type recursive:
        ``bool``
    :param event_filter:
        Optional collection of :class:`watchdog.events.FileSystemEvent` to watch.
    :type event_filter:
        Iterable[:class:`watchdog.events.FileSystemEvent`] | None
    :param follow_symlink:
        ``True`` if symlinks are followed; ``False`` otherwise.
    :type follow_symlink:
        ``bool``
    """

    def __init__(
        self,
        path: str | Path,
        *,
        recursive: bool,
        event_filter: list[type[FileSystemEvent]] | None = None,
        follow_symlink: bool = False,
    ):
        raw_path = str(path) if isinstance(path, Path) else path
        self.raw_path = raw_path
        self.follow_symlink = follow_symlink
        self.event_filter = frozenset(event_filter) if event_filter is not None else None

        self.is_file = os.path.isfile(raw_path)
        self.resolved_path = (
            os.path.realpath(os.path.abspath(raw_path)) if follow_symlink else os.path.abspath(raw_path)
        )

        if self.is_file:
            self.path = os.path.dirname(self.resolved_path)
            self.is_recursive = False
        else:
            self.path = raw_path
            self.is_recursive = recursive

    @property
    def key(self) -> tuple[str, bool, frozenset[type[FileSystemEvent]] | None, bool]:
        """A tuple key identifying the watch (raw_path, recursive, event_filter, follow_symlink)."""
        return self.raw_path, self.is_recursive, self.event_filter, self.follow_symlink

    def __eq__(self, watch: object) -> bool:
        if not isinstance(watch, ObservedWatch):
            return NotImplemented
        return self.key == watch.key

    def __ne__(self, watch: object) -> bool:
        if not isinstance(watch, ObservedWatch):
            return NotImplemented
        return self.key != watch.key

    def __hash__(self) -> int:
        return hash(self.key)

    def __repr__(self) -> str:
        if self.event_filter is not None:
            event_filter_str = "|".join(sorted(_cls.__name__ for _cls in self.event_filter))
            event_filter_str = f", event_filter={event_filter_str}"
        else:
            event_filter_str = ""
        return f"<{type(self).__name__}: path={self.path!r}, is_recursive={self.is_recursive}{event_filter_str}>"


# Observer classes
class EventEmitter(BaseThread):
    """Producer thread base class subclassed by event emitters
    that generate events and populate a queue with them.

    :param event_queue:
        The event queue to populate with generated events.
    :type event_queue:
        :class:`EventQueue`
    :param watch:
        The watch to observe and produce events for.
    :type watch:
        :class:`ObservedWatch`
    :param timeout:
        Timeout between successive attempts at reading events.
    :type timeout:
        ``Seconds``
    :param event_filter:
        Collection of event types to emit, or None for no filtering (default).
    :type event_filter:
        Iterable[:class:`watchdog.events.FileSystemEvent`] | None
    """

    def __init__(
        self,
        event_queue: EventQueue,
        watch: ObservedWatch,
        *,
        timeout: Seconds = DEFAULT_EMITTER_TIMEOUT,
        event_filter: list[type[FileSystemEvent]] | None = None,
    ) -> None:
        super().__init__()
        # bool subclasses int; timeout=True would silently become 1.0s
        if isinstance(timeout, bool):
            error = f"timeout must be a float, not bool (got {timeout!r})"
            raise TypeError(error)
        self._event_queue = event_queue
        self._watch = watch
        self._timeout = timeout
        self._event_filter = frozenset(event_filter) if event_filter is not None else None
        self._exception: Exception | None = None
        self._on_exit: Callable[[EventEmitter, Exception | None], None] | None = None

    @property
    def timeout(self) -> Seconds:
        """Blocking timeout for reading events."""
        return self._timeout

    @property
    def watch(self) -> ObservedWatch:
        """The watch associated with this emitter."""
        return self._watch

    @property
    def exception(self) -> Exception | None:
        """The unhandled exception that terminated this emitter, if any."""
        return self._exception

    def _notify_exit(self, exc: Exception | None) -> None:
        callback = self._on_exit
        if callback is not None:
            try:
                callback(self, exc)
            except Exception:
                logger.exception("Error in emitter exit callback for %r", self.watch)

    def queue_event(self, event: FileSystemEvent) -> None:
        """Queues a single event.

        :param event:
            Event to be queued.
        :type event:
            An instance of :class:`watchdog.events.FileSystemEvent`
            or a subclass.
        """
        if self._event_filter is None or any(isinstance(event, cls) for cls in self._event_filter):
            self._event_queue.put((event, self.watch))

    def queue_events(self, timeout: Seconds) -> None:
        """Override this method to populate the event queue with events
        per interval period.

        :param timeout:
            Timeout between successive attempts at
            reading events.
        :type timeout:
            ``Seconds``
        """

    def flush(self) -> None:
        """Best-effort, backend-specific synchronization of pending native
        events into this emitter's event queue.

        When supported by the backend, events currently buffered by the native
        event source are processed and placed into the event queue before
        returning. This method does not dispatch events to handlers and does
        not guarantee that future filesystem changes have been observed by the
        operating system.

        Does nothing by default on backends without explicit flush support
        (for example, polling emitters).
        """

    def run(self) -> None:
        exit_error: Exception | None = None
        try:
            while self.should_keep_running():
                self.queue_events(self.timeout)
        except Exception as exc:
            # Record ordinary emitter failures for lifecycle hooks / error reporting
            # while letting process-control BaseExceptions propagate untouched.
            # When owned by a BaseObserver (_on_exit is set), suppress re-raising on
            # the background thread so handled errors do not dump tracebacks to stderr.
            exit_error = exc
            self._exception = exc
            if self._on_exit is None:
                raise
        finally:
            self._notify_exit(exit_error)


class EventDispatcher(BaseThread):
    """Consumer thread base class subclassed by event observer threads
    that dispatch events from an event queue to appropriate event handlers.

    :param timeout:
        Timeout value passed to emitters
        constructions in the child class BaseObserver.
    :type timeout:
        ``Seconds``
    """

    stop_event = object()
    """Event inserted into the queue to signal a requested stop."""

    def __init__(self, *, timeout: Seconds = DEFAULT_OBSERVER_TIMEOUT) -> None:
        super().__init__()
        # bool subclasses int; timeout=True would silently become 1.0s
        if isinstance(timeout, bool):
            error = f"timeout must be a float, not bool (got {timeout!r})"
            raise TypeError(error)
        self._event_queue = EventQueue()
        self._timeout = timeout
        self._drain_lock = threading.Lock()
        self._active_drain: _DrainSentinel | None = None
        self._dispatcher_exited = False

    @property
    def timeout(self) -> Seconds:
        """Timeout value to construct emitters with."""
        return self._timeout

    def stop(self) -> None:
        BaseThread.stop(self)
        # Skip enqueueing stop_event if the dispatcher already finished its
        # finally cleanup, otherwise stop_event stays queued as an unfinished task.
        with self._drain_lock:
            if not self._dispatcher_exited:
                with contextlib.suppress(queue.Full):
                    self.event_queue.put_nowait(EventDispatcher.stop_event)

    @property
    def event_queue(self) -> EventQueue:
        """The event queue which is populated with file system events
        by emitters and from which events are dispatched by a dispatcher
        thread.
        """
        return self._event_queue

    def dispatch_events(self, event_queue: EventQueue) -> None:
        """Override this method to consume events from an event queue, blocking
        on the queue for the specified timeout before raising :class:`queue.Empty`.

        :param event_queue:
            Event queue to populate with one set of events.
        :type event_queue:
            :class:`EventQueue`
        :raises:
            :class:`queue.Empty`
        """

    def run(self) -> None:
        try:
            while self.should_keep_running():
                try:
                    self.dispatch_events(self.event_queue)
                except queue.Empty:
                    continue
        finally:
            # Wake any pending stop(drain=True) waiters with completed=False so they
            # never hang until drain_timeout if the dispatcher exits unexpectedly.
            with self._drain_lock:
                self._dispatcher_exited = True
                active = self._active_drain
                self._active_drain = None
            if active is not None:
                self.event_queue._discard_sentinel(active)  # noqa: SLF001
                active.done_event.set()
            # Discard any unconsumed stop_event sentinels put after _stopped_event exited the loop.
            while self.event_queue._discard_sentinel(EventDispatcher.stop_event):  # noqa: SLF001
                pass
            if self.should_keep_running():
                # Unexpected dispatcher-loop crash (internal error, not classified
                # via is_recoverable_error()): tear down emitters immediately so they
                # don't keep running as orphaned producer threads leaking into event_queue.
                try:
                    self.on_thread_stop()
                except Exception:
                    logger.exception("Error during dispatcher teardown")


class BaseObserver(EventDispatcher):
    """Base observer.

    :param emitter_class:
        The class of the emitter to use (e.g., a subclass of :class:`EventEmitter`).
    :type emitter_class:
        ``type[EventEmitter]``
    :param timeout:
        The timeout for the observer to wait on events.
    :type timeout:
        ``Seconds``
    :param restart_policy:
        Optional :class:`~watchdog.utils.supervisor.RestartPolicy` enabling
        automatic emitter revival with exponential backoff. Defaults to
        ``None`` (disabled; no supervisor thread is spawned).
    :type restart_policy:
        :class:`~watchdog.utils.supervisor.RestartPolicy` | ``None``
    :param kwargs:
        Extra keyword arguments forwarded to every emitter this observer
        constructs, for platform-specific emitter options.
    """

    def __init__(
        self,
        emitter_class: type[EventEmitter],
        *,
        timeout: Seconds = DEFAULT_OBSERVER_TIMEOUT,
        restart_policy: RestartPolicy | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(timeout=timeout)
        self._emitter_class = emitter_class
        self._emitter_kwargs = kwargs
        self._lock = threading.RLock()
        # Leaf lock synchronizing _emitter_for_watch mutations and _emitter_exceptions
        # with _on_emitter_exit(). Never hold this lock across start(), stop(), or join(),
        # and always acquire after self._lock if both are taken.
        self._exceptions_lock = threading.Lock()
        self._watches: set[ObservedWatch] = set()
        self._handlers: defaultdict[ObservedWatch, set[FileSystemEventHandler]] = defaultdict(set)
        self._emitters: set[EventEmitter] = set()
        self._emitter_for_watch: dict[ObservedWatch, EventEmitter] = {}
        self._emitter_exceptions: dict[ObservedWatch, Exception] = {}
        self._supervisor = _EmitterSupervisor(restart_policy, self._revive_watch)
        self._draining = False
        self._drain_completed: bool | None = None

    @property
    def restart_policy(self) -> RestartPolicy | None:
        """Current :class:`~watchdog.utils.supervisor.RestartPolicy`, or ``None`` if disabled.

        Assigning ``None`` cancels pending revival attempts immediately without
        stopping currently running emitters. Updating to a new policy applies
        to queued and future exits.
        """
        return self._supervisor.policy

    @restart_policy.setter
    def restart_policy(self, policy: RestartPolicy | None) -> None:
        self._supervisor.set_policy(policy)

    @property
    def exceptions(self) -> dict[ObservedWatch, Exception]:
        """Snapshot of the most recent unhandled emitter exception per watch."""
        with self._exceptions_lock:
            return dict(self._emitter_exceptions)

    @property
    def emitter_states(self) -> dict[ObservedWatch, EmitterState]:
        """Snapshot of the current :class:`~watchdog.utils.supervisor.EmitterState` per watch."""
        with self._exceptions_lock:
            recovering = self._supervisor.recovering_watches()
            return {
                watch: (
                    EmitterState.RECOVERING
                    if watch in recovering
                    else classify_emitter_state(emitter, self._emitter_exceptions.get(watch))
                )
                for watch, emitter in self._emitter_for_watch.items()
            }

    def is_healthy(self) -> bool:
        """Return ``True`` if the dispatcher and every scheduled emitter are running.

        Unlike ``is_alive()`` (which only reflects the dispatcher thread),
        this returns ``False`` if any scheduled emitter is pending, recovering,
        stopped, or failed. Returns ``True`` for a running observer with no
        scheduled watches.
        """
        states = self.emitter_states
        return (
            self.is_alive()
            and self.should_keep_running()
            and all(state is EmitterState.RUNNING for state in states.values())
        )

    def _shutdown_supervisor(self) -> None:
        """Stop the supervisor and join its threads outside ``self._lock``."""
        current = threading.current_thread()
        for thread in self._supervisor.shutdown():
            if thread is not current:
                with contextlib.suppress(RuntimeError):
                    thread.join()

    def on_emitter_revived(self, watch: ObservedWatch) -> None:
        """Called on the dispatcher thread after a failed or stopped emitter is revived.

        An :class:`~watchdog.events.EventsLostEvent` is queued for ``watch``
        immediately before this hook runs. Override to observe successful
        recoveries (metrics, alerts, or logging). Recovery log verbosity can be
        configured via the standard ``watchdog.utils.supervisor`` and
        ``watchdog.observers.api`` loggers. Ordinary exceptions raised by an
        override are caught and logged so the dispatcher thread stays alive.
        """
        # TODO: Once emit_existing (#1452) lands, support optional gap catch-up on revival.

    def _record_revival_failure(
        self,
        watch: ObservedWatch,
        emitter: EventEmitter,
        exc: Exception,
        policy: RestartPolicy,
    ) -> _RevivalOutcome:
        """Record a revival construction/start failure and schedule a retry if allowed."""
        is_retryable = is_recoverable_error(exc) or (
            policy.restart_on_stop and isinstance(exc, (FileNotFoundError, NotADirectoryError))
        )
        with self._exceptions_lock:
            self._emitter_exceptions[watch] = exc
            return self._supervisor.schedule_revival(watch, emitter, exc, is_retryable=is_retryable)

    def _revive_watch(self, watch: ObservedWatch, generation: int, old_emitter: EventEmitter) -> None:
        """Attempt to replace a stopped or failed emitter on the supervisor thread."""
        revived = False
        attempts = 0
        last_exc: Exception | None = None
        outcome: _RevivalOutcome | None = None
        active_emitter = old_emitter
        new_emitter: EventEmitter | None = None
        unstarted_emitter: EventEmitter | None = None

        with self._lock:
            policy = self._supervisor.policy
            if (
                policy is None
                or self._draining
                or not self.should_keep_running()
                or watch not in self._watches
                or not self._supervisor.is_current(watch, generation)
                or self._emitter_for_watch.get(watch) is not old_emitter
            ):
                return
            event_filter = list(watch.event_filter) if watch.event_filter is not None else None
            try:
                new_emitter = self._emitter_class(
                    self.event_queue,
                    watch,
                    timeout=self.timeout,
                    event_filter=event_filter,
                    **self._emitter_kwargs,
                )
                # Bind new_emitter and clear recovering BEFORE start() so an immediate
                # post-start crash can schedule the next retry without being overwritten.
                attempts = self._supervisor.prepare_revival(watch, generation, new_emitter)
                if attempts == 0:
                    unstarted_emitter = new_emitter
                else:
                    self._detach_emitter(old_emitter)
                    self._add_emitter(new_emitter)
                    active_emitter = new_emitter
                    new_emitter.start()
                    revived = True
            except Exception as exc:
                last_exc = exc
                if new_emitter is not None and active_emitter is new_emitter and new_emitter.ident is None:
                    unstarted_emitter = new_emitter
                outcome = self._record_revival_failure(watch, active_emitter, exc, policy)
            except BaseException:
                if new_emitter is not None and active_emitter is new_emitter:
                    self._supervisor.cancel(watch)
                    self._remove_emitter(new_emitter)
                    with contextlib.suppress(RuntimeError):
                        old_emitter.join()
                raise

        if unstarted_emitter is not None:
            with contextlib.suppress(Exception):
                unstarted_emitter.on_thread_stop()
        with contextlib.suppress(RuntimeError):
            old_emitter.join()

        if not revived:
            if outcome is not None:
                _log_revival_outcome(watch, last_exc, outcome)
                if not outcome.scheduled and last_exc is not None:
                    self._report_emitter_error(watch, last_exc, recoverable=is_recoverable_error(last_exc))
            return

        logger.info("Emitter for %r revived after %d attempt(s)", watch, attempts)
        # Emit an explicit gap marker on every revival; finer reconciliation is deferred.
        gap_event = EventsLostEvent(
            watch.resolved_path if watch.is_file else watch.path, is_directory=not watch.is_file
        )
        with self._lock:
            if watch not in self._watches or self._emitter_for_watch.get(watch) is not new_emitter:
                return
            with self._drain_lock:
                if not self._dispatcher_exited:
                    self.event_queue.put((gap_event, watch))
                    self.event_queue.put(_EmitterRevivedBarrier(watch))

    def _report_emitter_error(self, watch: ObservedWatch, exc: Exception, *, recoverable: bool) -> None:
        """Route an emitter exception onto the dispatcher thread, or log if exited."""
        with self._drain_lock:
            if not self._dispatcher_exited:
                self.event_queue.put(_EmitterErrorBarrier(watch, exc, recoverable=recoverable))
                return
        logger.error("Unhandled emitter error for %r (recoverable=%s)", watch, recoverable, exc_info=exc)

    def _on_emitter_exit(self, emitter: EventEmitter, exc: Exception | None) -> None:
        """Internal lifecycle hook called when an emitter thread exits.

        Kept intentionally lightweight so subclasses/supervisors can observe
        emitter termination without joining or restarting from the emitter thread.
        """
        outcome: _RevivalOutcome | None = None
        recoverable = exc is not None and is_recoverable_error(exc)
        # Hold _exceptions_lock across the identity check, exception record, and
        # schedule_revival() so emitter_states never observes a transient FAILED
        # flash or lets a stale exit poison a re-scheduled watch. Logging is
        # deferred until after releasing the lock.
        with self._exceptions_lock:
            if self._emitter_for_watch.get(emitter.watch) is not emitter:
                return
            if exc is not None:
                self._emitter_exceptions[emitter.watch] = exc
            policy = self._supervisor.policy
            if exc is None:
                if policy is not None and policy.restart_on_stop:
                    outcome = self._supervisor.schedule_revival(emitter.watch, emitter, None, is_retryable=True)
            elif policy is not None and recoverable:
                outcome = self._supervisor.schedule_revival(emitter.watch, emitter, exc, is_retryable=True)

        if outcome is not None:
            _log_revival_outcome(emitter.watch, exc, outcome)
        if exc is not None:
            # Route error reporting onto the dispatcher thread via event_queue so
            # user on_exception() hooks never run on the dying emitter thread.
            self._report_emitter_error(emitter.watch, exc, recoverable=recoverable)

    def on_emitter_error(self, watch: ObservedWatch, exc: Exception, *, recoverable: bool) -> None:
        """Handle an unhandled exception from an emitter on the dispatcher thread.

        Fans out to each active handler's :meth:`~watchdog.events.FileSystemEventHandler.on_exception`
        hook with ``source=ExceptionSource.EMITTER``, ``watch=watch``, and
        ``recoverable=recoverable``. Emitter errors are delivered here while
        the dispatcher is active, or logged directly as a fallback if the
        dispatcher has already exited. Ordinary exceptions raised by an
        override are caught and logged so the dispatcher thread stays alive.
        """
        with self._lock:
            handlers = list(self._handlers.get(watch, ()))
        if not handlers:
            logger.error("Unhandled emitter error for %r (recoverable=%s)", watch, recoverable, exc_info=exc)
            return
        for handler in handlers:
            with self._lock:
                is_active = handler in self._handlers.get(watch, ())
            if is_active:
                try:
                    handler.on_exception(
                        None,
                        exc,
                        source=ExceptionSource.EMITTER,
                        watch=watch,
                        recoverable=recoverable,
                    )
                except Exception:
                    logger.exception("Error in on_exception hook for %r", handler)

    def _add_emitter(self, emitter: EventEmitter) -> None:
        emitter._on_exit = self._on_emitter_exit  # noqa: SLF001
        with self._exceptions_lock:
            self._emitter_for_watch[emitter.watch] = emitter
        self._emitters.add(emitter)

    def _stop_and_join_emitters(self, emitters: list[EventEmitter]) -> None:
        """Stop all given emitters first, then join them outside ``self._lock``.

        Stopping all emitters before joining lets them unblock concurrently
        rather than waiting sequentially for each emitter's poll timeout.
        """
        for emitter in emitters:
            # Guard against calling stop() twice on an already-stopped emitter.
            if emitter.should_keep_running():
                emitter.stop()
        for emitter in emitters:
            with contextlib.suppress(RuntimeError):
                emitter.join()

    def _detach_emitter(self, emitter: EventEmitter) -> None:
        """Detach ``emitter`` and clear any recorded error; caller must hold ``self._lock``."""
        with self._exceptions_lock:
            del self._emitter_for_watch[emitter.watch]
            self._emitter_exceptions.pop(emitter.watch, None)
        self._emitters.remove(emitter)

    def _remove_emitter(self, emitter: EventEmitter) -> None:
        self._detach_emitter(emitter)
        self._stop_and_join_emitters([emitter])

    def _detach_emitters(self) -> list[EventEmitter]:
        """Detach and return all emitters; caller must hold ``self._lock``."""
        emitters = list(self._emitters)
        with self._exceptions_lock:
            self._emitter_for_watch.clear()
            self._emitter_exceptions.clear()
        self._emitters.clear()
        return emitters

    def _clear_emitters(self) -> None:
        """Detach all emitters under ``self._lock``, then stop and join them unlocked."""
        with self._lock:
            emitters = self._detach_emitters()
        self._stop_and_join_emitters(emitters)

    @property
    def drain_completed(self) -> bool | None:
        """Whether the most recent ``stop(drain=True)`` confirmed all queued events
        were dispatched before shutdown.

        Returns ``None`` if ``stop(drain=True)`` has not been called, ``True`` if the
        drain sentinel was processed by the dispatcher, or ``False`` if draining timed
        out, the dispatcher was not running, or ``stop(drain=True)`` was called from
        the dispatcher thread itself.
        """
        return self._drain_completed

    def _add_handler_for_watch(self, event_handler: FileSystemEventHandler, watch: ObservedWatch) -> None:
        self._handlers[watch].add(event_handler)

    def _remove_handlers_for_watch(self, watch: ObservedWatch) -> None:
        del self._handlers[watch]

    @property
    def emitters(self) -> set[EventEmitter]:
        """Returns event emitter created by this observer."""
        return self._emitters

    def start(self) -> None:
        """Starts the observer thread and all scheduled emitters under synchronization lock.

        Overrides :meth:`watchdog.utils.BaseThread.start` to guarantee atomicity between
        observer startup and concurrent :meth:`schedule` invocations (prevents #1044).
        If the observer is already running, logs a warning and returns.
        """
        with self._lock:
            if not self.is_alive():
                super().start()
                return
        logger.warning("Observer is already running")

    def on_thread_start(self) -> None:
        """Start all scheduled emitters before the observer thread begins dispatching."""
        with self._lock:
            for emitter in self._emitters.copy():
                self._supervisor.mark_started(emitter.watch, emitter)
                try:
                    emitter.start()
                except BaseException:
                    self._supervisor.cancel(emitter.watch)
                    self._remove_emitter(emitter)
                    raise

    def __enter__(self) -> Self:
        """Context manager entry. Starts the observer if not already running."""
        if not self.is_alive():
            self.start()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: types.TracebackType | None,
    ) -> None:
        """Context manager exit. Stops the observer and waits for it to finish."""
        if self.is_alive():
            self.stop()
            self.join()

    def schedule(
        self,
        event_handler: FileSystemEventHandler,
        path: str | Path,
        *,
        recursive: bool = False,
        event_filter: Iterable[type[FileSystemEvent]] | None = None,
        follow_symlink: bool = False,
    ) -> ObservedWatch:
        """Schedules watching a path and calls appropriate methods specified
        in the given event handler in response to file system events.

        :param event_handler:
            An event handler instance that has appropriate event handling
            methods which will be called by the observer in response to
            file system events.
        :type event_handler:
            :class:`watchdog.events.FileSystemEventHandler` or a subclass
        :param path:
            Directory or file path that will be monitored.
        :type path:
            ``str`` or :class:`pathlib.Path`
        :param recursive:
            ``True`` if events will be emitted for sub-directories
            traversed recursively; ``False`` otherwise.
        :type recursive:
            ``bool``
        :param event_filter:
            Collection of event types to emit, or None for no filtering (default).
        :type event_filter:
            Iterable[:class:`watchdog.events.FileSystemEvent`] | None
        :param follow_symlink:
            ``True`` if symlinks should be followed; ``False`` otherwise.
        :type follow_symlink:
            ``bool``
        :return:
            An :class:`ObservedWatch` object instance representing
            a watch.
        """
        with self._lock:
            if self._draining:
                error = "Cannot schedule a watch while the observer is draining"
                raise RuntimeError(error)

            # Both the watch and the emitter consume the filter, which may be an iterator.
            if event_filter is not None:
                event_filter = list(event_filter)
            watch = ObservedWatch(path, recursive=recursive, event_filter=event_filter, follow_symlink=follow_symlink)

            # If we don't have an emitter for this watch already, create it.
            if watch not in self._emitter_for_watch:
                emitter = self._emitter_class(
                    self.event_queue,
                    watch,
                    timeout=self.timeout,
                    event_filter=event_filter,
                    **self._emitter_kwargs,
                )
                # Register the emitter and its exit hook before starting so an
                # immediate failure in run() always sees a registered emitter.
                self._supervisor.register_watch(watch, emitter)
                self._add_emitter(emitter)
                try:
                    if self.is_alive() and self.should_keep_running():
                        self._supervisor.mark_started(watch, emitter)
                        emitter.start()
                except BaseException:
                    self._supervisor.cancel(watch)
                    self._remove_emitter(emitter)
                    raise
            else:
                # All handlers sharing a live emitter use the same watch instance.
                watch = self._emitter_for_watch[watch].watch
            self._add_handler_for_watch(event_handler, watch)
            self._watches.add(watch)
        return watch

    def add_handler_for_watch(self, event_handler: FileSystemEventHandler, watch: ObservedWatch) -> None:
        """Adds a handler for the given watch.

        :param event_handler:
            An event handler instance that has appropriate event handling
            methods which will be called by the observer in response to
            file system events.
        :type event_handler:
            :class:`watchdog.events.FileSystemEventHandler` or a subclass
        :param watch:
            The watch to add a handler for.
        :type watch:
            An instance of :class:`ObservedWatch` or a subclass of
            :class:`ObservedWatch`
        """
        with self._lock:
            self._add_handler_for_watch(event_handler, watch)

    def remove_handler_for_watch(self, event_handler: FileSystemEventHandler, watch: ObservedWatch) -> None:
        """Removes a handler for the given watch.

        :param event_handler:
            An event handler instance that has appropriate event handling
            methods which will be called by the observer in response to
            file system events.
        :type event_handler:
            :class:`watchdog.events.FileSystemEventHandler` or a subclass
        :param watch:
            The watch to remove a handler for.
        :type watch:
            An instance of :class:`ObservedWatch` or a subclass of
            :class:`ObservedWatch`
        """
        with self._lock:
            # Use .get() rather than indexing: _handlers is a defaultdict, so
            # indexing it here would resurrect a watch that unschedule() already
            # removed, leaving a permanent empty-set entry behind.
            self._handlers.get(watch, set()).remove(event_handler)

    def unschedule(self, watch: ObservedWatch) -> None:
        """Unschedules a watch.

        :param watch:
            The watch to unschedule.
        :type watch:
            An instance of :class:`ObservedWatch` or a subclass of
            :class:`ObservedWatch`
        """
        with self._lock:
            self._supervisor.cancel(watch)
            emitter = self._emitter_for_watch[watch]
            del self._handlers[watch]
            self._detach_emitter(emitter)
            self._watches.remove(watch)
        # Stop and join outside self._lock so concurrent handlers or exiting emitters
        # never block on self._lock while join() waits for thread termination.
        self._stop_and_join_emitters([emitter])

    def unschedule_all(self) -> None:
        """Unschedules all watches and detaches all associated event handlers."""
        with self._lock:
            self._supervisor.cancel_all()
            self._handlers.clear()
            self._watches.clear()
            emitters = self._detach_emitters()
        self._stop_and_join_emitters(emitters)

    def _drain_event_queue(self, drain_timeout: float | None) -> bool:
        """Stop all emitters and wait for already-queued events to finish dispatching.

        Returns ``True`` only when the dispatcher thread actually processes the
        FIFO drain sentinel, confirming all prior events were dispatched.
        """
        if drain_timeout is not None and (
            isinstance(drain_timeout, bool) or not isinstance(drain_timeout, (int, float))
        ):
            error = f"drain_timeout must be a float or None (got {drain_timeout!r})"
            raise TypeError(error)

        if threading.current_thread() is self:
            logger.warning("stop(drain=True) called from observer dispatch thread; skipping drain to avoid deadlock")
            return False

        # Mark draining under self._lock before snapshotting emitters so concurrent
        # schedule() calls cannot start new emitters outside the drain barrier.
        # Stop and join emitters outside self._lock while handlers remain registered,
        # so running handlers can still call schedule()/unschedule() without deadlocking.
        self._shutdown_supervisor()
        with self._lock:
            self._draining = True
            emitters = list(self._emitters)
        self._stop_and_join_emitters(emitters)

        if not self.is_alive():
            return False

        # Check exit state, coalesce concurrent drains onto one active sentinel, and
        # enqueue atomically under self._drain_lock.
        with self._drain_lock:
            if self._dispatcher_exited:
                return False
            if self._active_drain is None:
                self._active_drain = _DrainSentinel()
                self.event_queue.put(self._active_drain)
            sentinel = self._active_drain

        sentinel.done_event.wait(timeout=drain_timeout)
        return sentinel.completed

    def stop(self, *, drain: bool = False, drain_timeout: float | None = None) -> None:
        """Signals the observer to stop.

        Draining must occur here rather than in :meth:`on_thread_stop` because
        :meth:`watchdog.utils.BaseThread.stop` sets ``_stopped_event`` first, which
        immediately ends the dispatcher loop.

        :param drain:
            If ``True``, stops and joins all active emitters first so no new OS
            events are produced, waits for already-queued events to be dispatched
            to registered handlers, and then clears handlers and stops the
            dispatcher thread. Defaults to ``False`` (immediate stop).
        :param drain_timeout:
            Maximum time in seconds to wait for queued events to drain after
            emitters have stopped when ``drain=True`` (does not bound emitter
            shutdown/join time). ``None`` (the default) waits indefinitely with
            no deadline. Ignored when ``drain=False``.
        """
        self._drain_completed = self._drain_event_queue(drain_timeout) if drain else None
        self._shutdown_supervisor()
        super().stop()

    def on_thread_stop(self) -> None:
        self.unschedule_all()

    def dispatch_events(self, event_queue: EventQueue) -> None:
        entry = event_queue.get(block=True)
        try:
            # Fast-path ordinary (event, watch) tuples past control-item checks.
            if type(entry) is not tuple:
                if entry is EventDispatcher.stop_event:
                    return
                if isinstance(entry, _DrainSentinel):
                    entry.completed = True
                    entry.done_event.set()
                    return
                if isinstance(entry, _EmitterErrorBarrier):
                    try:
                        self.on_emitter_error(entry.watch, entry.exc, recoverable=entry.recoverable)
                    except Exception:
                        logger.exception("Error in on_emitter_error for %r", entry.watch)
                    return
                if isinstance(entry, _EmitterRevivedBarrier):
                    with self._lock:
                        still_watched = entry.watch in self._watches
                    if still_watched:
                        try:
                            self.on_emitter_revived(entry.watch)
                        except Exception:
                            logger.exception("Error in on_emitter_revived for %r", entry.watch)
                    return

            event, watch = entry

            if watch.is_file:
                target = watch.resolved_path
                src_path = (
                    os.path.realpath(os.path.abspath(event.src_path))
                    if watch.follow_symlink
                    else os.path.abspath(event.src_path)
                )
                dest_path = None
                if isinstance(event, FileSystemMovedEvent) and event.dest_path:
                    dest_path = (
                        os.path.realpath(os.path.abspath(event.dest_path))
                        if watch.follow_symlink
                        else os.path.abspath(event.dest_path)
                    )
                if src_path != target and dest_path != target:
                    return

            # To allow unschedule/stop and safe removal of event handlers
            # within event handlers itself, check if the handler is still
            # registered before dispatching.
            # Use .get() rather than indexing: _handlers is a defaultdict, so
            # indexing it here would resurrect a watch that unschedule() removed
            # but whose events were already queued.
            # Handlers are dispatched without holding self._lock to avoid blocking
            # concurrent calls to schedule(), unschedule(), or stop().
            with self._lock:
                handlers = list(self._handlers.get(watch, ()))

            for handler in handlers:
                with self._lock:
                    # A handler can unschedule and re-register the same path
                    # while this event is queued or another handler is running.
                    emitter = self._emitter_for_watch.get(watch)
                    if emitter is None or emitter.watch is not watch:
                        break
                    is_active = handler in self._handlers.get(watch, ())
                if is_active:
                    event.watch_path = watch.path
                    try:
                        handler.dispatch(event)
                    except Exception:
                        logger.exception("Error dispatching event %r to handler %r", event, handler)
        finally:
            event_queue.task_done()
