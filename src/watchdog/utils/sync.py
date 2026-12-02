from __future__ import annotations

import os
import stat
from collections import deque
from dataclasses import dataclass
from typing import TYPE_CHECKING

from watchdog.events import (
    EVENT_TYPE_ATTRIB,
    EVENT_TYPE_CLOSED,
    EVENT_TYPE_CLOSED_NO_WRITE,
    EVENT_TYPE_CREATED,
    EVENT_TYPE_DELETED,
    EVENT_TYPE_MODIFIED,
    EVENT_TYPE_MOVED,
    EVENT_TYPE_OPENED,
    DirCreatedEvent,
    FileCreatedEvent,
)

if TYPE_CHECKING:
    import threading
    from collections.abc import Callable, Sequence
    from typing import TypeAlias

    from watchdog.events import FileSystemEvent
    from watchdog.observers.api import ObservedWatch

_EXISTED_ONLY_EVENT_TYPES = frozenset(
    {
        EVENT_TYPE_DELETED,
        EVENT_TYPE_MODIFIED,
        EVENT_TYPE_ATTRIB,
        EVENT_TYPE_CLOSED,
        EVENT_TYPE_CLOSED_NO_WRITE,
        EVENT_TYPE_OPENED,
    }
)


# Trace op fields: is_create, is_directory, dest_key, dest_path, src_path.
_TraceOp: TypeAlias = tuple[bool, bool, str, str, str]


@dataclass(frozen=True, slots=True)
class ScannedEntry:
    """An existing filesystem entry discovered during startup scanning."""

    path: str
    is_directory: bool


def norm_path_key(path: bytes | str) -> str:
    """Normalize a path into a canonical lookup key for in-memory reconciliation."""
    decoded = os.fsdecode(path)
    return os.path.normcase(os.path.normpath(decoded)) if decoded else ""


def resolve_path(path: bytes | str, *, follow_symlink: bool = False) -> str:
    """Resolve ``path`` to an absolute string path, following symlinks if requested."""
    decoded = os.fsdecode(path)
    return os.path.realpath(decoded) if follow_symlink else os.path.abspath(decoded)


def is_within_watch(path_key: str, root_key: str | None, *, is_file: bool = False) -> bool:
    """Return True if ``path_key`` lies within the watched boundary.

    Uses ``os.path.commonpath`` rather than string prefix matching so sibling
    directories (``/data`` vs ``/data2``), filesystem roots (``/``, ``C:\\``),
    relative roots (``"."``), and cross-drive paths on Windows are handled safely.
    """
    if not path_key:
        return False
    if root_key is None:
        return True
    if is_file:
        return path_key == root_key
    if path_key == root_key:
        return False
    if root_key == os.curdir:
        return not os.path.isabs(path_key) and path_key.split(os.sep, 1)[0] != os.pardir
    try:
        return os.path.commonpath([root_key, path_key]) == root_key
    except ValueError:
        return False


def _retarget_path(path: str, dest_path: str, src_path: str) -> str:
    """Rewrite a descendant ``path`` under ``dest_path`` onto ``src_path``."""
    rel = os.path.relpath(os.path.normpath(path), os.path.normpath(dest_path))
    return src_path if rel == os.curdir else os.path.join(src_path, rel)


def _remap_to_root(
    path: str,
    root_path: str | None,
    root_key: str | None,
    resolved_root_key: str | None,
    resolved_root_str: str | None,
    *,
    is_file: bool = False,
) -> str:
    """Rewrite a path reported under ``resolved_root_key`` back onto ``root_path``."""
    if (
        not path
        or root_path is None
        or root_key is None
        or resolved_root_key is None
        or resolved_root_str is None
        or resolved_root_key == root_key
    ):
        return path
    key = norm_path_key(path)
    if key == resolved_root_key:
        return root_path
    if not is_file and is_within_watch(key, resolved_root_key, is_file=False):
        return _retarget_path(path, resolved_root_str, root_path)
    return path


def dir_identity(path: str, st: os.stat_result) -> tuple[int, int] | str:
    """Return a cycle-detection identity for a directory.

    Matches :meth:`watchdog.utils.dirsnapshot.DirectorySnapshot._dir_identity`:
    uses ``(st_ino, st_dev)`` when available and falls back to ``os.path.realpath``
    on filesystems reporting ``st_ino == 0``.
    """
    if st.st_ino:
        return (st.st_ino, st.st_dev)
    return os.path.realpath(path)


def _stat_dir_identity(path: str, *, follow_symlink: bool) -> tuple[int, int] | str | None:
    """Stat ``path`` and return its :func:`dir_identity`, or None on ``OSError``."""
    try:
        st = os.stat(path) if follow_symlink else os.lstat(path)
    except OSError:
        return None
    return dir_identity(path, st)


def scan_existing_paths(
    watch: ObservedWatch,
    cancel_event: threading.Event | None = None,
) -> list[ScannedEntry]:
    """Walk ``watch`` and return existing entries (directories before files).

    Does not include the watched root directory itself for directory watches.
    For single-file watches (``watch.is_file``), returns that file if it exists.
    Checks ``cancel_event`` between directory/entry steps and returns early if set.
    """
    if cancel_event is not None and cancel_event.is_set():
        return []

    if watch.is_file:
        stat_fn = os.stat if watch.follow_symlink else os.lstat
        try:
            st = stat_fn(watch.raw_path)
        except (FileNotFoundError, NotADirectoryError):
            return []
        if stat.S_ISDIR(st.st_mode):
            return []
        # Regular file or symlink to file
        return [ScannedEntry(os.fsdecode(watch.raw_path), is_directory=False)]

    dirs: list[ScannedEntry] = []
    files: list[ScannedEntry] = []

    root = os.fsdecode(watch.path)
    root_id = _stat_dir_identity(root, follow_symlink=watch.follow_symlink)
    initial_ancestors: frozenset[tuple[int, int] | str] = frozenset({root_id}) if root_id is not None else frozenset()

    # BFS queue of (dir_path, ancestor_identities) so parent directories are
    # discovered before their descendants and symlink cycles cannot loop.
    pending: deque[tuple[str, frozenset[tuple[int, int] | str]]] = deque([(root, initial_ancestors)])

    while pending:
        if cancel_event is not None and cancel_event.is_set():
            return []

        current_dir, ancestors = pending.popleft()
        try:
            scandir_it = os.scandir(current_dir)
        except OSError:
            if current_dir == root:
                raise
            # TODO: Surface non-ENOENT subdirectory errors (e.g. PermissionError)
            # via on_exception() rather than skipping silently.
            continue

        with scandir_it:
            while True:
                if cancel_event is not None and cancel_event.is_set():
                    return []
                try:
                    entry = next(scandir_it)
                except StopIteration:
                    break
                except OSError:
                    if current_dir == root:
                        raise
                    break
                try:
                    is_dir = entry.is_dir(follow_symlinks=watch.follow_symlink)
                except OSError:
                    continue

                entry_path = entry.path
                if is_dir:
                    dirs.append(ScannedEntry(entry_path, is_directory=True))
                    if watch.is_recursive:
                        dir_id = _stat_dir_identity(entry_path, follow_symlink=watch.follow_symlink)
                        if dir_id is None or dir_id not in ancestors:
                            next_ancestors = ancestors | {dir_id} if dir_id is not None else ancestors
                            pending.append((entry_path, next_ancestors))
                else:
                    files.append(ScannedEntry(entry_path, is_directory=False))

    return dirs + files


def _trace_lineage(
    path: str,
    trace_ops: Sequence[_TraceOp],
    cutoff: int,
    key_fn: Callable[[bytes | str], str],
) -> str | None:
    """Walk ``path`` backward through ``CREATED`` and ``MOVED`` events to ``T_arm``.

    :param path:
        Path to trace back to ``T_arm``.
    :param trace_ops:
        Recorded ``(is_create, is_directory, dest_key, dest_path, src_path)``
        tuples from the scan window.
    :param cutoff:
        Exclusive upper index into ``trace_ops`` to walk backward from,
        restricting the trace to earlier events without copying a slice.
    :param key_fn:
        Function mapping a path to its normalized lookup key.

    :returns:
        The path as it existed at ``T_arm``, or ``None`` if ``path`` (or a
        containing ancestor directory at that point in time) was newly created
        or moved in from outside the watch after ``T_arm``.
    """
    current = path
    curr_key = key_fn(current)
    for idx in range(cutoff - 1, -1, -1):
        is_create, op_is_dir, dest_key, dest_path, src_path = trace_ops[idx]
        if curr_key != dest_key and not (op_is_dir and is_within_watch(curr_key, dest_key, is_file=False)):
            continue
        if is_create or not src_path:
            return None
        current = src_path if curr_key == dest_key else _retarget_path(current, dest_path, src_path)
        curr_key = key_fn(current)
    return current


def reconcile_startup_events(
    scanned: Sequence[ScannedEntry],
    live_events: Sequence[FileSystemEvent],
    *,
    root_path: bytes | str | None = None,
    resolved_root_path: bytes | str | None = None,
    is_file: bool = False,
) -> list[ScannedEntry]:
    """Reconcile a startup scan against buffered live events from the scan window.

    Pure in-memory function (no disk I/O). Reconstructs the best-effort initial
    entry set ``E0`` (directories before files, parents before children) within
    the watch boundary that should be emitted as synthetic ``Created`` events
    ahead of replaying ``live_events``.
    """
    root_str = os.fsdecode(root_path) if root_path is not None else None
    root_key = norm_path_key(root_str) if root_str is not None else None
    resolved_root_str = os.fsdecode(resolved_root_path) if resolved_root_path is not None else None
    resolved_root_key = norm_path_key(resolved_root_str) if resolved_root_str is not None else None

    def _remap(p: bytes | str) -> str:
        return _remap_to_root(os.fsdecode(p), root_str, root_key, resolved_root_key, resolved_root_str, is_file=is_file)

    def _key(p: bytes | str) -> str:
        return norm_path_key(_remap(p))

    trace_ops: list[_TraceOp] = []
    # (remapped_path, is_directory, trace_op_cutoff) for events evidencing pre-arm existence.
    existed_candidates: list[tuple[str, bool, int]] = []

    for event in live_events:
        etype = event.event_type
        cutoff = len(trace_ops)
        if etype == EVENT_TYPE_CREATED:
            dest_str = _remap(event.src_path)
            dest_key = norm_path_key(dest_str)
            if dest_key and (is_file or dest_key != root_key):
                trace_ops.append((True, event.is_directory, dest_key, dest_str, ""))
        elif etype == EVENT_TYPE_MOVED:
            src_str = _remap(event.src_path)
            existed_candidates.append((src_str, event.is_directory, cutoff))
            dest_str = _remap(event.dest_path)
            dest_key = norm_path_key(dest_str)
            if dest_key and (is_file or dest_key != root_key):
                trace_ops.append((False, event.is_directory, dest_key, dest_str, src_str))
        elif etype in _EXISTED_ONLY_EVENT_TYPES:
            existed_candidates.append((_remap(event.src_path), event.is_directory, cutoff))

    preexisting: dict[str, ScannedEntry] = {}

    def _record_preexisting(path: str, *, is_dir: bool, cutoff: int) -> None:
        if not path:
            return
        t_arm_path = _trace_lineage(path, trace_ops, cutoff, _key) if cutoff else path
        if t_arm_path is None:
            return
        t_arm_key = _key(t_arm_path)
        if not is_within_watch(t_arm_key, root_key, is_file=is_file):
            return
        preexisting.setdefault(t_arm_key, ScannedEntry(t_arm_path, is_directory=is_dir))

    for raw_path, is_dir, cutoff in existed_candidates:
        _record_preexisting(raw_path, is_dir=is_dir, cutoff=cutoff)

    full_cutoff = len(trace_ops)
    for entry in scanned:
        remapped = _remap(entry.path)
        if is_within_watch(norm_path_key(remapped), root_key, is_file=is_file):
            _record_preexisting(remapped, is_dir=entry.is_directory, cutoff=full_cutoff)

    dirs = sorted(
        (e for e in preexisting.values() if e.is_directory),
        key=lambda e: (os.path.normpath(e.path).count(os.sep), e.path),
    )
    files = sorted((e for e in preexisting.values() if not e.is_directory), key=lambda e: e.path)
    return dirs + files


def make_synthetic_created_event(entry: ScannedEntry) -> FileSystemEvent:
    """Build a synthetic ``DirCreatedEvent`` or ``FileCreatedEvent`` for ``entry``."""
    if entry.is_directory:
        return DirCreatedEvent(entry.path, is_synthetic=True)
    return FileCreatedEvent(entry.path, is_synthetic=True)
