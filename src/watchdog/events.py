""":module: watchdog.events
:synopsis: File system events and event handlers.
:author: yesudeep@google.com (Yesudeep Mangalapilly)
:author: Mickaël Schoentgen <contact@tiger-222.fr>

Event Classes
-------------
.. autoclass:: FileSystemEvent
   :members:
   :show-inheritance:
   :inherited-members:

.. autoclass:: FileSystemMovedEvent
   :members:
   :show-inheritance:

.. autoclass:: FileMovedEvent
   :members:
   :show-inheritance:

.. autoclass:: DirMovedEvent
   :members:
   :show-inheritance:

.. autoclass:: FileModifiedEvent
   :members:
   :show-inheritance:

.. autoclass:: DirModifiedEvent
   :members:
   :show-inheritance:

.. autoclass:: FileAttribEvent
   :members:
   :show-inheritance:

.. autoclass:: DirAttribEvent
   :members:
   :show-inheritance:

.. autoclass:: FileCreatedEvent
   :members:
   :show-inheritance:

.. autoclass:: FileClosedEvent
   :members:
   :show-inheritance:

.. autoclass:: FileClosedNoWriteEvent
   :members:
   :show-inheritance:

.. autoclass:: FileOpenedEvent
   :members:
   :show-inheritance:

.. autoclass:: DirCreatedEvent
   :members:
   :show-inheritance:

.. autoclass:: FileDeletedEvent
   :members:
   :show-inheritance:

.. autoclass:: DirDeletedEvent
   :members:
   :show-inheritance:

.. autoclass:: EventsLostEvent
   :members:
   :show-inheritance:


Event Handler Classes
---------------------
.. autoclass:: FileSystemEventHandler
   :members:
   :show-inheritance:

.. autoclass:: PathMatchingEventHandler
   :members:
   :show-inheritance:

.. autoclass:: PatternMatchingEventHandler
   :members:
   :show-inheritance:

.. autoclass:: RegexMatchingEventHandler
   :members:
   :show-inheritance:

.. autoclass:: LoggingEventHandler
   :members:
   :show-inheritance:

.. autoclass:: IgnorePolicy
   :members:
   :show-inheritance:
   :undoc-members:

"""

from __future__ import annotations

import logging
import os.path
import re
from dataclasses import dataclass, field
from enum import StrEnum
from typing import TYPE_CHECKING, Literal, Protocol, cast

from watchdog.utils.errors import ExceptionSource
from watchdog.utils.patterns import match_any_paths

if TYPE_CHECKING:
    from collections.abc import Generator

    from watchdog.observers.api import ObservedWatch

EVENT_TYPE_MOVED = "moved"
EVENT_TYPE_DELETED = "deleted"
EVENT_TYPE_CREATED = "created"
EVENT_TYPE_MODIFIED = "modified"
EVENT_TYPE_CLOSED = "closed"
EVENT_TYPE_CLOSED_NO_WRITE = "closed_no_write"
EVENT_TYPE_OPENED = "opened"
EVENT_TYPE_ATTRIB = "attrib"
EVENT_TYPE_EVENTS_LOST = "events_lost"


@dataclass(unsafe_hash=True)
class FileSystemEvent:
    """Represents a file system event that is triggered when a change
    occurs on the monitored file system.

    FileSystemEvent instances are mutable, so avoid using them as
    dictionary keys or set members: mutating an instance after
    insertion can silently break lookups.
    """

    src_path: bytes | str
    dest_path: bytes | str = ""
    event_type: str = field(default="", init=False)
    is_directory: bool = field(default=False, init=False)
    """True if event was triggered for a directory; False otherwise."""

    is_synthetic: bool = field(default=False)
    """True if event was synthesized; False otherwise.
    These are events that weren't actually broadcast by the OS, but
    are presumed to have happened based on other, actual events.
    """


class FileSystemMovedEvent(FileSystemEvent):
    """File system event representing any kind of file system movement."""

    event_type = EVENT_TYPE_MOVED


# File events.


class FileDeletedEvent(FileSystemEvent):
    """File system event representing file deletion on the file system."""

    event_type = EVENT_TYPE_DELETED


class FileModifiedEvent(FileSystemEvent):
    """File system event representing file modification on the file system."""

    event_type = EVENT_TYPE_MODIFIED


class FileAttribEvent(FileSystemEvent):
    """File system event representing file metadata modification on the file system.

    Emitted on Linux (inotify), macOS (FSEvents/kqueue), BSD, and Windows (via
    ``ReadDirectoryChangesExW`` on Windows 10 1709+ / Server 2016+; older versions
    or unsupported network shares fall back to ``ReadDirectoryChangesW`` where
    ``FileModifiedEvent`` is emitted instead).
    """

    event_type = EVENT_TYPE_ATTRIB


class FileCreatedEvent(FileSystemEvent):
    """File system event representing file creation on the file system."""

    event_type = EVENT_TYPE_CREATED


class FileMovedEvent(FileSystemMovedEvent):
    """File system event representing file movement on the file system."""


class FileClosedEvent(FileSystemEvent):
    """File system event representing file close on the file system.

    Emitted only by ``InotifyObserver`` on Linux.
    """

    event_type = EVENT_TYPE_CLOSED


class FileClosedNoWriteEvent(FileSystemEvent):
    """File system event representing an unmodified file close on the file system.

    Emitted only by ``InotifyObserver`` on Linux.
    """

    event_type = EVENT_TYPE_CLOSED_NO_WRITE


class FileOpenedEvent(FileSystemEvent):
    """File system event representing file open on the file system.

    Emitted only by ``InotifyObserver`` on Linux.
    """

    event_type = EVENT_TYPE_OPENED


# Directory events.


class DirDeletedEvent(FileSystemEvent):
    """File system event representing directory deletion on the file system."""

    event_type = EVENT_TYPE_DELETED
    is_directory = True


class DirModifiedEvent(FileSystemEvent):
    """File system event representing directory modification on the file system."""

    event_type = EVENT_TYPE_MODIFIED
    is_directory = True


class DirAttribEvent(FileSystemEvent):
    """File system event representing directory metadata modification on the file system.

    Emitted on Linux (inotify), macOS (FSEvents/kqueue), BSD, and Windows (via
    ``ReadDirectoryChangesExW`` on Windows 10 1709+ / Server 2016+; older versions
    or unsupported network shares fall back to ``ReadDirectoryChangesW`` where
    ``DirModifiedEvent`` is emitted instead).
    """

    event_type = EVENT_TYPE_ATTRIB
    is_directory = True


class DirCreatedEvent(FileSystemEvent):
    """File system event representing directory creation on the file system."""

    event_type = EVENT_TYPE_CREATED
    is_directory = True


class DirMovedEvent(FileSystemMovedEvent):
    """File system event representing directory movement on the file system."""

    is_directory = True


@dataclass(unsafe_hash=True)
class EventsLostEvent(FileSystemEvent):
    """Event signaling that file system events of the watch at ``src_path`` were lost.

    ``src_path`` is the watched directory, or the watched file for a file watch, not a
    changed path: rescan it to catch up. ``is_directory`` tells which. The watch itself
    keeps working, and the event is queued only once the observer has finished its own
    recovery.

    Emitted by ``InotifyObserver`` on Linux when the kernel queue overflows (an overflow
    drops events for every watch of the observer, so each of its watches gets one), by
    ``WindowsApiObserver`` on Windows when the ``ReadDirectoryChangesW`` buffer of a watch
    overflows (only that watch gets one), and by ``FSEventsObserver`` on macOS when
    FSEvents reports dropped events or a required rescan
    (``kFSEventStreamEventFlagMustScanSubDirs``, ``UserDropped``, ``KernelDropped``, or
    ``EventIdsWrapped``).
    ``PatternMatchingEventHandler`` and ``RegexMatchingEventHandler`` deliver it to
    ``on_events_lost()`` only, never to ``on_any_event()``, whatever their patterns,
    regexes and ``ignore_directories``. A watch scheduled with an ``event_filter`` gets it
    only if the filter lists ``EventsLostEvent``.
    """

    event_type = EVENT_TYPE_EVENTS_LOST
    is_directory: bool = field(default=False, kw_only=True)
    """True if the watch is a directory; False for a file watch."""


class FileSystemEventCtor(Protocol):
    def __call__(self, src_path: bytes | str, dest_path: bytes | str = "") -> FileSystemEvent: ...


def _select_event_type(
    dir_event: type[FileSystemEvent],
    file_event: type[FileSystemEvent],
    *,
    is_directory: bool,
) -> FileSystemEventCtor:
    """selects the correct FileSystemEvent Type based on `is_directory` and returns it."""
    return cast("FileSystemEventCtor", dir_event if is_directory else file_event)


class FileSystemEventHandler:
    """Base file system event handler that you can override methods from."""

    def dispatch(self, event: FileSystemEvent) -> None:
        """Dispatches events to the appropriate methods.

        :param event:
            The event object representing the file system event.
        :type event:
            :class:`watchdog.events.FileSystemEvent`
        """
        try:
            self.on_any_event(event)
            getattr(self, f"on_{event.event_type}")(event)
        except Exception as exc:
            # Dispatch errors are isolated to this event and the observer keeps
            # running, so default source=DISPATCH and recoverable=True apply
            # without calling is_recoverable_error().
            self.on_exception(event, exc)

    def on_exception(
        self,
        event: FileSystemEvent | None,
        exc: Exception,
        *,
        source: ExceptionSource = ExceptionSource.DISPATCH,
        watch: ObservedWatch | None = None,
        recoverable: bool = True,
    ) -> None:
        """Handle an exception raised during event dispatch or by a backend emitter.

        Override this method to report failures to your application.
        By default, the exception is logged with its traceback. Ordinary
        exceptions raised by this hook are logged by the observer; exceptions
        such as ``KeyboardInterrupt`` and ``SystemExit`` still propagate.

        :param event:
            The event whose dispatch failed, or ``None`` for emitter/observer
            exceptions not tied to a single filesystem event.
        :param exc:
            The exception raised.
        :param source:
            Where the exception originated (:class:`~watchdog.utils.errors.ExceptionSource`).
        :param watch:
            The :class:`~watchdog.observers.api.ObservedWatch` associated with
            the failure when ``source`` is ``EMITTER`` or ``OBSERVER``.
        :param recoverable:
            Whether the failure is classified as transient/recoverable (for
            example, a temporary network share disconnect) versus permanent.
        """
        if event is not None:
            logging.getLogger(__name__).error("Error dispatching event %r to handler %r", event, self, exc_info=exc)
        else:
            logging.getLogger(__name__).error(
                "Error from %s for watch %r (recoverable=%s)",
                source.value,
                watch,
                recoverable,
                exc_info=exc,
            )

    def on_any_event(self, event: FileSystemEvent) -> None:
        """Catch-all event handler.

        :param event:
            The event object representing the file system event.
        :type event:
            :class:`watchdog.events.FileSystemEvent`
        """

    def on_moved(self, event: DirMovedEvent | FileMovedEvent) -> None:
        """Called when a file or a directory is moved or renamed.

        :param event:
            Event representing file/directory movement.
        :type event:
            :class:`watchdog.events.DirMovedEvent` or :class:`watchdog.events.FileMovedEvent`
        """

    def on_created(self, event: DirCreatedEvent | FileCreatedEvent) -> None:
        """Called when a file or directory is created.

        :param event:
            Event representing file/directory creation.
        :type event:
            :class:`watchdog.events.DirCreatedEvent` or :class:`watchdog.events.FileCreatedEvent`
        """

    def on_deleted(self, event: DirDeletedEvent | FileDeletedEvent) -> None:
        """Called when a file or directory is deleted.

        :param event:
            Event representing file/directory deletion.
        :type event:
            :class:`watchdog.events.DirDeletedEvent` or :class:`watchdog.events.FileDeletedEvent`
        """

    def on_modified(self, event: DirModifiedEvent | FileModifiedEvent) -> None:
        """Called when a file or directory is modified.

        :param event:
            Event representing file/directory modification.
        :type event:
            :class:`watchdog.events.DirModifiedEvent` or :class:`watchdog.events.FileModifiedEvent`
        """

    def on_attrib(self, event: DirAttribEvent | FileAttribEvent) -> None:
        """Called when a file or directory metadata is modified.

        :param event:
            Event representing file/directory metadata modification.
        :type event:
            :class:`watchdog.events.DirAttribEvent` or :class:`watchdog.events.FileAttribEvent`
        """

    def on_closed(self, event: FileClosedEvent) -> None:
        """Called when a file opened for writing is closed.

        Emitted only by ``InotifyObserver`` on Linux.

        :param event:
            Event representing file closing.
        :type event:
            :class:`watchdog.events.FileClosedEvent`
        """

    def on_closed_no_write(self, event: FileClosedNoWriteEvent) -> None:
        """Called when a file opened for reading is closed.

        Emitted only by ``InotifyObserver`` on Linux.

        :param event:
            Event representing file closing.
        :type event:
            :class:`watchdog.events.FileClosedNoWriteEvent`
        """

    def on_opened(self, event: FileOpenedEvent) -> None:
        """Called when a file is opened.

        Emitted only by ``InotifyObserver`` on Linux.

        :param event:
            Event representing file opening.
        :type event:
            :class:`watchdog.events.FileOpenedEvent`
        """

    def on_events_lost(self, event: EventsLostEvent) -> None:
        """Called when file system events were lost: rescan ``event.src_path`` to catch up.

        ``event.src_path`` is the watched directory, or the watched file for a file watch.
        Emitted by ``InotifyObserver`` on Linux and ``WindowsApiObserver`` on Windows.

        :param event:
            Event representing the loss.
        :type event:
            :class:`watchdog.events.EventsLostEvent`
        """


class IgnorePolicy(StrEnum):
    """Policy for ignoring multi-path events (such as file moves or renames)."""

    ANY = "any"
    """Drops the event if any path matches the ignore rules (strict mode, default)."""

    ALL = "all"
    """Drops the event only if all paths match the ignore rules (permissive mode)."""


class PathMatchingEventHandler(FileSystemEventHandler):
    """Base class for event handlers matching paths against patterns or regexes.

    :param ignore_directories:
        ``True`` if directories should be ignored; ``False`` otherwise.
    :param case_sensitive:
        ``True`` if path names should be matched sensitive to case; ``False``
        otherwise.
    :param ignore_policy:
        Policy for multi-path events (e.g. moves/renames). Defaults to
        :attr:`~watchdog.events.IgnorePolicy.ANY`.
    :type ignore_policy:
        :class:`~watchdog.events.IgnorePolicy` | str
    """

    def __init__(
        self,
        *,
        ignore_directories: bool = False,
        case_sensitive: bool = False,
        ignore_policy: IgnorePolicy | Literal["any", "all"] = IgnorePolicy.ANY,
    ) -> None:
        super().__init__()
        self._ignore_directories = ignore_directories
        self._case_sensitive = case_sensitive
        self._ignore_policy = IgnorePolicy(ignore_policy)

    @property
    def ignore_directories(self) -> bool:
        """``True`` if directories should be ignored; ``False`` otherwise."""
        return self._ignore_directories

    @property
    def case_sensitive(self) -> bool:
        """``True`` if path names should be matched sensitive to case; ``False``
        otherwise.
        """
        return self._case_sensitive

    @property
    def ignore_policy(self) -> IgnorePolicy:
        """Return the ignore policy."""
        return self._ignore_policy

    def is_ignored(self, path: str, *, base_path: str | None = None) -> bool:
        """Return True if path matches ignore criteria."""
        raise NotImplementedError

    def is_included(self, path: str, *, base_path: str | None = None) -> bool:
        """Return True if path matches include criteria."""
        raise NotImplementedError

    def _validate_rules(self) -> None:
        """Hook to validate matching and ignore rules."""

    def dispatch(self, event: FileSystemEvent) -> None:
        """Dispatches events to the appropriate methods.

        :param event:
            The event object representing the file system event.
        :type event:
            :class:`watchdog.events.FileSystemEvent`
        """
        try:
            if isinstance(event, EventsLostEvent):
                # Its path is the watch's, not a matched one: no pattern may hide a loss, and
                # on_any_event() only gets matched paths.
                self.on_events_lost(event)
                return

            if self.ignore_directories and event.is_directory:
                return

            base_path = getattr(event, "watch_path", None)

            paths = []
            if event.dest_path:
                paths.append(os.fsdecode(event.dest_path))
            if event.src_path:
                paths.append(os.fsdecode(event.src_path))

            if self.ignore_policy == IgnorePolicy.ANY:
                if any(self.is_ignored(p, base_path=base_path) for p in paths):
                    return
            elif all(self.is_ignored(p, base_path=base_path) for p in paths):
                return

            matched = any(self.is_included(p, base_path=base_path) for p in paths)
        except Exception as exc:
            # Dispatch errors are isolated to this event and the observer keeps
            # running, so default source=DISPATCH and recoverable=True apply
            # without calling is_recoverable_error().
            self.on_exception(event, exc)
            return

        if matched:
            super().dispatch(event)


class PatternMatchingEventHandler(PathMatchingEventHandler):
    """Matches given patterns with file paths associated with occurring events.
    Uses pathlib's `PurePath.full_match()` method. `patterns` and `ignore_patterns`
    are expected to be a list of strings following standard glob syntax;
    a single pattern may also be given as a plain string.

    Patterns follow standard glob semantics where ``*`` matches any characters,
    ``?`` matches a single character, and ``[...]`` denotes a character class.
    To match literal special characters like ``[``, use standard glob escapes
    such as ``[[]`` or :func:`glob.escape`.

    :param patterns:
        Patterns to allow matching event paths.
    :param ignore_patterns:
        Patterns to ignore matching event paths.
    :param ignore_directories:
        ``True`` if directories should be ignored; ``False`` otherwise.
    :param case_sensitive:
        ``True`` if path names should be matched sensitive to case; ``False``
        otherwise.
    :param ignore_policy:
        Policy for multi-path events (e.g. moves/renames). Defaults to
        :attr:`~watchdog.events.IgnorePolicy.ANY`.
    :type ignore_policy:
        :class:`~watchdog.events.IgnorePolicy` | str
    """

    def __init__(
        self,
        *,
        patterns: list[str] | str | None = None,
        ignore_patterns: list[str] | str | None = None,
        ignore_directories: bool = False,
        case_sensitive: bool = False,
        ignore_policy: IgnorePolicy | Literal["any", "all"] = IgnorePolicy.ANY,
    ) -> None:
        super().__init__(
            ignore_directories=ignore_directories,
            case_sensitive=case_sensitive,
            ignore_policy=ignore_policy,
        )

        # A single pattern may be given as a plain string, as with
        # RegexMatchingEventHandler's regexes: without this, the string
        # would be iterated character by character and each character
        # treated as a separate pattern.
        self._patterns = [patterns] if isinstance(patterns, str) else patterns
        self._ignore_patterns = [ignore_patterns] if isinstance(ignore_patterns, str) else ignore_patterns
        self._validate_rules()

    @property
    def patterns(self) -> list[str] | None:
        """Patterns to allow matching event paths."""
        return self._patterns

    @property
    def ignore_patterns(self) -> list[str] | None:
        """Patterns to ignore matching event paths."""
        return self._ignore_patterns

    def is_ignored(self, path: str, *, base_path: str | None = None) -> bool:
        return bool(
            self.ignore_patterns
            and match_any_paths(
                [path],
                included_patterns=self.ignore_patterns,
                case_sensitive=self.case_sensitive,
                base_path=base_path,
            )
        )

    def is_included(self, path: str, *, base_path: str | None = None) -> bool:
        return bool(
            match_any_paths(
                [path],
                included_patterns=self.patterns,
                case_sensitive=self.case_sensitive,
                base_path=base_path,
            )
        )

    def _validate_rules(self) -> None:
        if self.ignore_patterns:
            included = set(["**"] if self.patterns is None else self.patterns)
            excluded = set(self.ignore_patterns)
            if not self.case_sensitive:
                included = {p.lower() for p in included}
                excluded = {p.lower() for p in excluded}
            common_patterns = included & excluded
            if common_patterns:
                error = f"conflicting patterns `{common_patterns}` included and excluded"
                raise ValueError(error)


class RegexMatchingEventHandler(PathMatchingEventHandler):
    """Matches given regexes with file paths associated with occurring events.
    Uses the `re` module.

    :param regexes:
        Regexes to allow matching event paths.
    :param ignore_regexes:
        Regexes to ignore matching event paths.
    :param ignore_directories:
        ``True`` if directories should be ignored; ``False`` otherwise.
    :param case_sensitive:
        ``True`` if path names should be matched sensitive to case; ``False``
        otherwise.
    :param ignore_policy:
        Policy for multi-path events (e.g. moves/renames). Defaults to
        :attr:`~watchdog.events.IgnorePolicy.ANY`.
    :type ignore_policy:
        :class:`~watchdog.events.IgnorePolicy` | str
    """

    def __init__(
        self,
        *,
        regexes: list[str] | None = None,
        ignore_regexes: list[str] | None = None,
        ignore_directories: bool = False,
        case_sensitive: bool = False,
        ignore_policy: IgnorePolicy | Literal["any", "all"] = IgnorePolicy.ANY,
    ) -> None:
        super().__init__(
            ignore_directories=ignore_directories,
            case_sensitive=case_sensitive,
            ignore_policy=ignore_policy,
        )

        if regexes is None:
            regexes = [r".*"]
        elif isinstance(regexes, str):
            regexes = [regexes]
        if ignore_regexes is None:
            ignore_regexes = []
        elif isinstance(ignore_regexes, str):
            ignore_regexes = [ignore_regexes]
        flags = 0 if case_sensitive else re.IGNORECASE
        self._regexes = [re.compile(r, flags) for r in regexes]
        self._ignore_regexes = [re.compile(r, flags) for r in ignore_regexes]
        self._validate_rules()

    @property
    def regexes(self) -> list[re.Pattern[str]]:
        """Regexes to allow matching event paths."""
        return self._regexes

    @property
    def ignore_regexes(self) -> list[re.Pattern[str]]:
        """Regexes to ignore matching event paths."""
        return self._ignore_regexes

    def is_ignored(self, path: str, *, base_path: str | None = None) -> bool:
        return any(r.match(path) for r in self.ignore_regexes)

    def is_included(self, path: str, *, base_path: str | None = None) -> bool:
        return any(r.match(path) for r in self.regexes)

    def _validate_rules(self) -> None:
        if self._ignore_regexes:
            included = {r.pattern if self.case_sensitive else r.pattern.lower() for r in self._regexes}
            excluded = {r.pattern if self.case_sensitive else r.pattern.lower() for r in self._ignore_regexes}
            common_regexes = included & excluded
            if common_regexes:
                error = f"conflicting regexes `{common_regexes}` included and excluded"
                raise ValueError(error)


class LoggingEventHandler(FileSystemEventHandler):
    """Logs all the events captured."""

    def __init__(self, *, logger: logging.Logger | None = None) -> None:
        super().__init__()
        self.logger = logger or logging.root

    def on_moved(self, event: DirMovedEvent | FileMovedEvent) -> None:
        super().on_moved(event)

        what = "directory" if event.is_directory else "file"
        self.logger.info("Moved %s: from %s to %s", what, event.src_path, event.dest_path)

    def on_created(self, event: DirCreatedEvent | FileCreatedEvent) -> None:
        super().on_created(event)

        what = "directory" if event.is_directory else "file"
        self.logger.info("Created %s: %s", what, event.src_path)

    def on_deleted(self, event: DirDeletedEvent | FileDeletedEvent) -> None:
        super().on_deleted(event)

        what = "directory" if event.is_directory else "file"
        self.logger.info("Deleted %s: %s", what, event.src_path)

    def on_modified(self, event: DirModifiedEvent | FileModifiedEvent) -> None:
        super().on_modified(event)

        what = "directory" if event.is_directory else "file"
        self.logger.info("Modified %s: %s", what, event.src_path)

    def on_attrib(self, event: DirAttribEvent | FileAttribEvent) -> None:
        super().on_attrib(event)

        what = "directory" if event.is_directory else "file"
        self.logger.info("Attrib %s: %s", what, event.src_path)

    def on_closed(self, event: FileClosedEvent) -> None:
        super().on_closed(event)

        self.logger.info("Closed modified file: %s", event.src_path)

    def on_closed_no_write(self, event: FileClosedNoWriteEvent) -> None:
        super().on_closed_no_write(event)

        self.logger.info("Closed read file: %s", event.src_path)

    def on_opened(self, event: FileOpenedEvent) -> None:
        super().on_opened(event)

        self.logger.info("Opened file: %s", event.src_path)

    def on_events_lost(self, event: EventsLostEvent) -> None:
        super().on_events_lost(event)

        self.logger.warning("Events lost: %s", event.src_path)


def generate_sub_moved_events(
    src_dir_path: bytes | str,
    dest_dir_path: bytes | str,
) -> Generator[DirMovedEvent | FileMovedEvent]:
    """Generates an event list of :class:`DirMovedEvent` and
    :class:`FileMovedEvent` objects for all the files and directories within
    the given moved directory that were moved along with the directory.

    :param src_dir_path:
        The source path of the moved directory.
    :param dest_dir_path:
        The destination path of the moved directory.
    :returns:
        An iterable of file system events of type :class:`DirMovedEvent` and
        :class:`FileMovedEvent`.
    """

    def _strip_trailing_separators(path: bytes | str) -> bytes | str:
        separators = os.sep + (os.altsep or "")
        if isinstance(path, bytes):
            stripped_bytes = path.rstrip(os.fsencode(separators))
            # Keep root paths (b"/", b"C:\\") intact.
            return stripped_bytes if stripped_bytes and not stripped_bytes.endswith(b":") else path
        stripped_str = path.rstrip(separators)
        return stripped_str if stripped_str and not stripped_str.endswith(":") else path

    # Normalize once, before the loop, so each entry only needs prefix
    # slicing instead of an os.path.relpath() call (which resolves absolute
    # paths, and the current directory, on every entry).
    src_dir_path = _strip_trailing_separators(src_dir_path)
    dest_dir_path = _strip_trailing_separators(dest_dir_path)
    separators = os.sep + (os.altsep or "")
    if isinstance(dest_dir_path, bytes):
        separators = os.fsencode(separators)  # type: ignore[assignment]

    for root, directories, filenames in os.walk(dest_dir_path):  # type: ignore[type-var]
        for directory in directories:
            full_path = os.path.join(root, directory)  # type: ignore[call-overload]
            renamed_path = (
                os.path.join(src_dir_path, full_path[len(dest_dir_path) :].lstrip(separators)) if src_dir_path else ""
            )
            yield DirMovedEvent(renamed_path, full_path, is_synthetic=True)
        for filename in filenames:
            full_path = os.path.join(root, filename)  # type: ignore[call-overload]
            renamed_path = (
                os.path.join(src_dir_path, full_path[len(dest_dir_path) :].lstrip(separators)) if src_dir_path else ""
            )
            yield FileMovedEvent(renamed_path, full_path, is_synthetic=True)


def generate_sub_created_events(src_dir_path: bytes | str) -> Generator[DirCreatedEvent | FileCreatedEvent]:
    """Generates an event list of :class:`DirCreatedEvent` and
    :class:`FileCreatedEvent` objects for all the files and directories within
    the given moved directory that were moved along with the directory.

    :param src_dir_path:
        The source path of the created directory.
    :returns:
        An iterable of file system events of type :class:`DirCreatedEvent` and
        :class:`FileCreatedEvent`.
    """
    for root, directories, filenames in os.walk(src_dir_path):  # type: ignore[type-var]
        for directory in directories:
            full_path = os.path.join(root, directory)  # type: ignore[call-overload]
            yield DirCreatedEvent(full_path, is_synthetic=True)
        for filename in filenames:
            full_path = os.path.join(root, filename)  # type: ignore[call-overload]
            yield FileCreatedEvent(full_path, is_synthetic=True)
