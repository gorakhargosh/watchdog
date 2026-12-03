""":module: watchdog.utils.errors
:synopsis: Exception classification and error-source metadata.
:author: Prateek Dagar (@prateek-dagar)
"""

from __future__ import annotations

import errno
from enum import StrEnum

# Windows network, SMB share, and notify-buffer error codes that are typically
# transient (e.g. mapped drive disconnects, NAS hiccups — see #334, #481).
_RECOVERABLE_WINERRORS: frozenset[int] = frozenset(
    {
        53,  # ERROR_BAD_NETPATH
        58,  # ERROR_BAD_NET_RESP (#334)
        59,  # ERROR_UNEXP_NET_ERR (#481)
        64,  # ERROR_NETNAME_DELETED
        67,  # ERROR_BAD_NET_NAME
        121,  # ERROR_SEM_TIMEOUT
        1022,  # ERROR_NOTIFY_ENUM_DIR (buffer overflow if surfaced as OSError)
        1231,  # ERROR_NETWORK_UNREACHABLE
    }
)

# POSIX transient I/O and network-share error numbers (matches PollingEmitter retry set).
_RECOVERABLE_ERRNOS: frozenset[int] = frozenset(
    code
    for name in (
        "EAGAIN",  # Resource temporarily unavailable
        "EBUSY",  # Device or resource temporarily busy
        "EHOSTDOWN",  # Remote host is down (SMB/NFS)
        "EHOSTUNREACH",  # No route to remote host (SMB/NFS)
        "EINTR",  # Interrupted system call
        "EIO",  # Transient I/O error on network/removable mount
        "ENETDOWN",  # Network interface is down
        "ENETUNREACH",  # Network is unreachable
        "ESTALE",  # Stale NFS file handle
        "ETIMEDOUT",  # Connection timed out
    )
    if (code := getattr(errno, name, None)) is not None
)

# TODO: Evaluate unifying or linking EventsLostEvent / on_events_lost() with
# this error-handling interface so buffer-overflow and emitter errors share a
# consistent reporting model.


class ExceptionSource(StrEnum):
    """Where an exception originated in the Watchdog pipeline."""

    DISPATCH = "dispatch"
    """Raised while dispatching an event to a handler (filtering or callback)."""

    EMITTER = "emitter"
    """Raised on a backend emitter thread (e.g. OS watch or network share error)."""

    OBSERVER = "observer"
    """Reserved for observer-managed work (e.g. startup scan or teardown); not yet routed by BaseObserver."""


def is_recoverable_error(exc: Exception) -> bool:
    """Classify whether an emitter or observer exception is likely transient/recoverable.

    This is an advisory classification for callers, not a guarantee that the
    underlying failure is temporary (for example, ``EIO`` can represent either
    a transient network-share hiccup or a persistent local storage failure).

    Returns ``True`` for transient network, share, or temporary I/O errors
    where re-watching or reconnecting is reasonable (including
    ``ERROR_NOTIFY_ENUM_DIR`` if surfaced as an ``OSError``; normal kernel buffer
    overflows are reported non-fatally via :class:`~watchdog.events.EventsLostEvent`).
    Returns ``False`` for permanent failures (deleted root directory, permission
    denied on root, OS watch/fd limits like ``ENOSPC``/``EMFILE``, or
    programming errors).
    """
    if isinstance(exc, (TimeoutError, ConnectionError)):
        return True
    # Subclasses of OSError that indicate a permanent root/permission failure:
    # check before generic OSError errno/winerror inspection.
    if isinstance(exc, (FileNotFoundError, NotADirectoryError, PermissionError)):
        return False
    if isinstance(exc, OSError):
        # On Windows, winerror carries the exact Win32 code (whereas errno is often
        # mapped to a generic POSIX value), so check winerror first when present.
        winerror = getattr(exc, "winerror", None)
        if winerror is not None:
            return int(winerror) in _RECOVERABLE_WINERRORS
        if exc.errno is not None:
            return exc.errno in _RECOVERABLE_ERRNOS
    return False
