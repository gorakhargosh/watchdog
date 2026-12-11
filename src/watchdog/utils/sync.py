from __future__ import annotations

import os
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
    from collections.abc import Sequence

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


@dataclass(frozen=True, slots=True)
class ScannedEntry:
    """An existing filesystem entry discovered during startup scanning."""

    path: str
    is_directory: bool


def norm_path_key(path: bytes | str) -> str:
    """Normalize a path into a canonical lookup key for in-memory reconciliation."""
    return os.path.normcase(os.path.normpath(os.fsdecode(path)))


def resolve_path(path: bytes | str, *, follow_symlink: bool = False) -> str:
    """Resolve ``path`` to an absolute string path, following symlinks if requested."""
    abs_path = os.path.abspath(os.fsdecode(path))
    return os.path.realpath(abs_path) if follow_symlink else abs_path


def is_within_watch(path_key: str, root_key: str | None, *, is_file: bool = False) -> bool:
    """Return True if ``path_key`` lies within the watched boundary.

    Uses ``os.path.commonpath`` rather than string prefix matching so sibling
    directories (``/data`` vs ``/data2``), filesystem roots (``/``, ``C:\\``),
    and cross-drive paths on Windows are handled safely.
    """
    if root_key is None:
        return True
    if is_file:
        return path_key == root_key
    if path_key == root_key:
        return False
    try:
        return os.path.commonpath([root_key, path_key]) == root_key
    except ValueError:
        return False


def _canonical_key(
    path: bytes | str,
    root_key: str | None,
    resolved_root_key: str | None,
    *,
    is_file: bool = False,
) -> str:
    """Return a normalized lookup key, mapping ``resolved_root_key`` paths to
    ``root_key`` when a watch root is a symlink (e.g. ``/var`` -> ``/private/var``).
    """
    key = norm_path_key(path)
    if root_key is None or resolved_root_key is None or resolved_root_key == root_key:
        return key
    if is_file:
        return root_key if key == resolved_root_key else key
    if key == resolved_root_key:
        return root_key
    if is_within_watch(key, resolved_root_key, is_file=False):
        rel = key[len(resolved_root_key) :].lstrip(os.sep)
        return os.path.join(root_key, rel) if rel else root_key
    return key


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
        except FileNotFoundError:
            return []
        if os.path.isdir(watch.raw_path) and not watch.follow_symlink:
            return []
        # Regular file or symlink to file
        if st is not None:
            return [ScannedEntry(watch.raw_path, is_directory=False)]
        return []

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
        except (FileNotFoundError, NotADirectoryError):
            if current_dir == root:
                raise
            continue
        except PermissionError:
            if current_dir == root:
                raise
            continue

        with scandir_it:
            for entry in scandir_it:
                if cancel_event is not None and cancel_event.is_set():
                    return []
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


def _rebase_through_dir_moves(
    path: str,
    dir_moves: list[tuple[str, str, str, str]],
    *,
    root_key: str | None = None,
) -> str:
    """Map a scanned path backward across directory moves in reverse order.

    If a backend reported ``DirMovedEvent(a, b)`` without per-child move events,
    a scanned entry ``b/child.txt`` maps back to ``a/child.txt`` so it is emitted
    at its pre-move path before ``DirMovedEvent(a, b)`` is replayed. Moves whose
    source lies outside ``root_key`` are not rebased outside the watch boundary.
    """
    current = os.path.normpath(path)
    for src_key, src_path, dest_key, dest_path in reversed(dir_moves):
        if root_key is not None and not is_within_watch(src_key, root_key):
            continue
        curr_key = norm_path_key(current)
        dest_prefix = dest_key + os.sep
        if curr_key.startswith(dest_prefix):
            norm_dest = os.path.normpath(dest_path)
            rel = current[len(norm_dest) :].lstrip(os.sep)
            current = os.path.join(src_path, rel) if rel else src_path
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
    ahead of replaying ``live_events``:

    - Paths outside ``root_path`` (for example, the source of a move from
      outside the watched tree) are never emitted as synthetic entries.
    - When ``resolved_root_path`` differs from ``root_path`` (symlinked watch
      root), paths under ``resolved_root_path`` are mapped to ``root_path`` so
      live events reported under the resolved path match scanned entries.
    - Paths whose first lifecycle event in ``live_events`` is ``Created`` or
      ``Moved(dest=path)`` are excluded from ``E0`` (note: when a backend
      reports an overwrite only as ``Moved(src, dest)`` without a separate
      ``Deleted(dest)``, the event stream cannot distinguish whether ``dest``
      pre-existed at ``T_arm``).
    - Paths whose first lifecycle event is ``Deleted``, ``Modified``, ``Attrib``,
      or ``Moved(src=path)`` existed at ``T_arm`` and are included in ``E0``
      when within the watch boundary.
    - Scanned paths with no live lifecycle event are included in ``E0`` (rebased
      across in-watch directory moves whose children had no individual move
      events).
    """
    root_key = norm_path_key(root_path) if root_path is not None else None
    resolved_root_key = norm_path_key(resolved_root_path) if resolved_root_path is not None else None

    def _key(p: bytes | str) -> str:
        return _canonical_key(p, root_key, resolved_root_key, is_file=is_file)

    # Maps normalized path key -> (status, is_directory, raw_path)
    # where status is "created" (appeared after T_arm) or "existed" (present at T_arm).
    first_lifecycle: dict[str, tuple[str, bool, str]] = {}
    dir_moves: list[tuple[str, str, str, str]] = []
    # Tracks directory subtree provenance ("existed" vs "new") across creates/moves
    # so we distinguish directories newly introduced after T_arm (including after
    # subsequent in-watch renames) from pre-existing directories moved out and back.
    dir_origin: dict[str, str] = {}
    created_dirs: set[str] = set()

    for event in live_events:
        etype = event.event_type
        if etype == EVENT_TYPE_CREATED:
            src_str = os.fsdecode(event.src_path)
            src_key = _key(src_str)
            if src_key not in first_lifecycle:
                first_lifecycle[src_key] = ("created", event.is_directory, src_str)
            if event.is_directory:
                dir_origin[src_key] = "new"
                created_dirs.add(src_key)
        elif etype == EVENT_TYPE_MOVED:
            src_str = os.fsdecode(event.src_path)
            dest_str = os.fsdecode(event.dest_path)
            src_key = _key(src_str)
            dest_key = _key(dest_str)
            if src_key not in first_lifecycle:
                first_lifecycle[src_key] = ("existed", event.is_directory, src_str)
            if dest_key not in first_lifecycle:
                first_lifecycle[dest_key] = ("created", event.is_directory, dest_str)
            if event.is_directory and dest_str:
                origin = dir_origin.pop(src_key, None)
                if origin is None:
                    origin = "existed" if is_within_watch(src_key, root_key) else "new"
                dir_origin[dest_key] = origin
                if origin == "new" and is_within_watch(dest_key, root_key):
                    created_dirs.add(dest_key)
                else:
                    created_dirs.discard(dest_key)
                dir_moves.append((src_key, src_str, dest_key, dest_str))
        elif etype in _EXISTED_ONLY_EVENT_TYPES:
            src_str = os.fsdecode(event.src_path)
            src_key = _key(src_str)
            if src_key not in first_lifecycle:
                first_lifecycle[src_key] = ("existed", event.is_directory, src_str)
            if event.is_directory and etype == EVENT_TYPE_DELETED:
                dir_origin.pop(src_key, None)

    preexisting: dict[str, ScannedEntry] = {}

    for key, (status, is_dir, raw_path) in first_lifecycle.items():
        if status == "existed" and is_within_watch(key, root_key, is_file=is_file):
            preexisting[key] = ScannedEntry(raw_path, is_directory=is_dir)

    for entry in scanned:
        key = _key(entry.path)
        if not is_within_watch(key, root_key, is_file=is_file):
            continue
        lifecycle = first_lifecycle.get(key)
        if lifecycle is not None:
            if lifecycle[0] == "created":
                continue
            preexisting[key] = entry
            continue

        resolved_path = _rebase_through_dir_moves(entry.path, dir_moves, root_key=root_key) if dir_moves else entry.path
        resolved_key = _key(resolved_path)
        if not is_within_watch(resolved_key, root_key, is_file=is_file):
            continue
        if any(is_within_watch(resolved_key, d_key, is_file=False) for d_key in created_dirs):
            continue
        rebased_lifecycle = first_lifecycle.get(resolved_key)
        if rebased_lifecycle is not None and rebased_lifecycle[0] == "created":
            continue
        preexisting.setdefault(resolved_key, ScannedEntry(resolved_path, is_directory=entry.is_directory))

    dirs = sorted(
        (e for e in preexisting.values() if e.is_directory),
        key=lambda e: (e.path.count(os.sep), e.path),
    )
    files = sorted(
        (e for e in preexisting.values() if not e.is_directory),
        key=lambda e: e.path,
    )
    return dirs + files


def make_synthetic_created_event(entry: ScannedEntry) -> FileSystemEvent:
    """Build a synthetic ``DirCreatedEvent`` or ``FileCreatedEvent`` for ``entry``."""
    if entry.is_directory:
        return DirCreatedEvent(entry.path, is_synthetic=True)
    return FileCreatedEvent(entry.path, is_synthetic=True)
