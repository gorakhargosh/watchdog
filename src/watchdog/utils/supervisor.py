""":module: watchdog.utils.supervisor
:synopsis: Emitter health-state types and supervisor helpers.
:author: Prateek Dagar (@prateek-dagar)
"""

from __future__ import annotations

from enum import StrEnum
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import watchdog.observers.api

__all__ = ["EmitterState", "classify_emitter_state"]


class EmitterState(StrEnum):
    """Observed lifecycle state of a scheduled emitter thread."""

    PENDING = "pending"
    """Scheduled, but the emitter thread has not been started yet."""

    RUNNING = "running"
    """The emitter thread is alive and has not recorded an unhandled exception."""

    FAILED = "failed"
    """The emitter exited (or recorded) an unhandled exception."""

    STOPPED = "stopped"
    """The emitter thread was started and exited cleanly without an exception."""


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
