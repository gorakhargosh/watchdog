""":module: watchdog.utils.dirsnapshot
:synopsis: Directory snapshots and comparison.
:author: yesudeep@google.com (Yesudeep Mangalapilly)
:author: Mickaël Schoentgen <contact@tiger-222.fr>

.. ADMONITION:: Where are the moved events? They "disappeared"

    This implementation does not take partition boundaries
    into consideration. It will only work when the directory
    tree is entirely on the same file system. More specifically,
    any part of the code that depends on inode numbers can
    break if partition boundaries are crossed. In these cases,
    the snapshot diff will represent file/directory movement as
    created and deleted events.

Classes
-------
.. autoclass:: DirectorySnapshot
   :members:
   :show-inheritance:

.. autoclass:: DirectorySnapshotDiff
   :members:
   :show-inheritance:

.. autoclass:: EmptyDirectorySnapshot
   :members:
   :show-inheritance:

"""

from __future__ import annotations

import contextlib
import errno
import os
import sys
from collections import defaultdict
from stat import S_ISDIR, S_ISLNK
from typing import TYPE_CHECKING

from watchdog.utils import platform
from watchdog.utils.statx import get_statx_birthtime_ns, is_statx_available

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from typing import Any


class DirectorySnapshotDiff:
    """Compares two directory snapshots and creates an object that represents
    the difference between the two snapshots.

    :param ref:
        The reference directory snapshot.
    :type ref:
        :class:`DirectorySnapshot`
    :param snapshot:
        The directory snapshot which will be compared
        with the reference snapshot.
    :type snapshot:
        :class:`DirectorySnapshot`
    :param ignore_device:
        A boolean indicating whether to ignore the device id or not.
        By default, a file may be uniquely identified by a combination of its first
        inode and its device id. The problem is that the device id may (or may not)
        change between system boots. This problem would cause the DirectorySnapshotDiff
        to think a file has been deleted and created again but it would be the
        exact same file.
        Set to True only if you are sure you will always use the same device.
    :type ignore_device:
        :class:`bool`
    """

    def __init__(
        self,
        ref: DirectorySnapshot,
        snapshot: DirectorySnapshot,
        *,
        ignore_device: bool = False,
    ) -> None:
        # Only use the backing mappings for plain snapshots. Subclasses can override paths.
        ref_paths = ref._stat_info if type(ref) is DirectorySnapshot else ref.paths  # noqa: SLF001
        snapshot_paths = snapshot._stat_info if type(snapshot) is DirectorySnapshot else snapshot.paths  # noqa: SLF001
        created = {path for path in snapshot_paths if path not in ref_paths}
        deleted: set[bytes | str] = set()

        if ignore_device:

            def get_inode(directory: DirectorySnapshot, full_path: bytes | str) -> int | tuple[int, int]:
                return directory.inode(full_path)[0]

        else:

            def get_inode(directory: DirectorySnapshot, full_path: bytes | str) -> int | tuple[int, int]:
                return directory.inode(full_path)

        def is_same_entry(ref_path: bytes | str, new_path: bytes | str) -> bool:
            # A file cannot be renamed into a directory or vice versa (#303).
            if ref.isdir(ref_path) != snapshot.isdir(new_path):
                return False

            # Compare available birth times to detect recycled inodes (#992).
            ref_btime = ref.birthtime(ref_path)
            new_btime = snapshot.birthtime(new_path)
            if ref_btime is not None and new_btime is not None:
                # FreeBSD utimes(2) can lower birth time when mtime is backdated.
                if ref_path == new_path and sys.platform.startswith("freebsd") and new_btime < ref_btime:
                    return True
                return ref_btime == new_btime

            return True

        def is_modified(ref_st: os.stat_result, new_st: os.stat_result) -> bool:
            # Float mtimes can round distinct nanosecond timestamps to the same value.
            ref_ns = getattr(ref_st, "st_mtime_ns", None)
            new_ns = getattr(new_st, "st_mtime_ns", None)
            if ref_ns is not None and new_ns is not None:
                mtime_changed = ref_ns != new_ns
            else:
                mtime_changed = ref_st.st_mtime != new_st.st_mtime
            if mtime_changed:
                return True
            try:
                return ref_st.st_size != new_st.st_size
            except AttributeError:
                # Custom stat functions don't have to provide st_size.
                return False

        modified: set[bytes | str] = set()
        attrib: set[bytes | str] = set()

        def record_changes(old_path: bytes | str, new_path: bytes | str) -> None:
            ref_st = ref.stat_info(old_path)
            new_st = snapshot.stat_info(new_path)
            if is_modified(ref_st, new_st):
                modified.add(old_path)
            if self.is_attrib_modified(ref_st, new_st):
                attrib.add(old_path)

        # Paths present in both snapshots may refer to different entries even
        # when the inode has been reused. Treat those as replacements, too.
        for path in ref_paths:
            if path not in snapshot_paths:
                deleted.add(path)
            elif get_inode(ref, path) != get_inode(snapshot, path) or not is_same_entry(path, path):
                created.add(path)
                deleted.add(path)
            else:
                record_changes(path, path)

        # Release any path sets returned by subclasses before grouping moves.
        del ref_paths, snapshot_paths

        # find moved paths
        # Several paths can share an inode (hard links), so pair the deleted and
        # created paths of each inode one to one instead of looking up a single
        # path per inode: every path takes part in at most one move.
        deleted_by_inode: dict[int | tuple[int, int], list[bytes | str]] = defaultdict(list)
        for path in deleted:
            deleted_by_inode[get_inode(ref, path)].append(path)
        created_by_inode: dict[int | tuple[int, int], list[bytes | str]] = defaultdict(list)
        for path in created:
            created_by_inode[get_inode(snapshot, path)].append(path)

        moved: set[tuple[bytes | str, bytes | str]] = set()
        for inode, old_paths in deleted_by_inode.items():
            # Some filesystems report no inode number (0): it identifies nothing.
            if (inode if isinstance(inode, int) else inode[0]) == 0:
                continue
            new_paths = sorted(created_by_inode.get(inode, []))
            if not new_paths:
                continue
            used: set[bytes | str] = set()
            first_unused = 0
            for old_path in sorted(old_paths):
                while first_unused < len(new_paths) and new_paths[first_unused] in used:
                    first_unused += 1
                old_uid = ref.inode(old_path)
                match = None
                for index in range(first_unused, len(new_paths)):
                    new_path = new_paths[index]
                    if new_path in used or not is_same_entry(old_path, new_path):
                        continue
                    if snapshot.inode(new_path) == old_uid:
                        match = new_path
                        break
                    # With ``ignore_device``, keep looking for a path that also kept its device.
                    if match is None:
                        match = new_path
                if match is not None:
                    used.add(match)
                    moved.add((old_path, match))

        for old_path, new_path in moved:
            deleted.discard(old_path)
            created.discard(new_path)
            record_changes(old_path, new_path)

        self._dirs_created = [path for path in created if snapshot.isdir(path)]
        self._dirs_deleted = [path for path in deleted if ref.isdir(path)]
        self._dirs_modified = [path for path in modified if ref.isdir(path)]
        self._dirs_moved = [(frm, to) for (frm, to) in moved if ref.isdir(frm)]
        self._dirs_attrib = [path for path in attrib if ref.isdir(path)]

        self._files_created = list(created - set(self._dirs_created))
        self._files_deleted = list(deleted - set(self._dirs_deleted))
        self._files_modified = list(modified - set(self._dirs_modified))
        self._files_moved = list(moved - set(self._dirs_moved))
        self._files_attrib = list(attrib - set(self._dirs_attrib))

    @staticmethod
    def is_attrib_modified(ref_stat: os.stat_result, snap_stat: os.stat_result) -> bool:
        """Determines whether permissions, file attributes, or ownership have changed."""
        return (
            # File mode and permission bits (e.g. chmod, read/write/execute bits)
            getattr(ref_stat, "st_mode", None) != getattr(snap_stat, "st_mode", None)
            # Windows file attributes bitmask (e.g. attrib +h, readonly, system, archive)
            or getattr(ref_stat, "st_file_attributes", None) != getattr(snap_stat, "st_file_attributes", None)
            # Owner user ID (e.g. chown)
            or getattr(ref_stat, "st_uid", None) != getattr(snap_stat, "st_uid", None)
            # Owner group ID (e.g. chown, chgrp)
            or getattr(ref_stat, "st_gid", None) != getattr(snap_stat, "st_gid", None)
            # macOS & BSD file flags (e.g. chflags immutable, hidden, append)
            or getattr(ref_stat, "st_flags", None) != getattr(snap_stat, "st_flags", None)
        )

    def __str__(self) -> str:
        return self.__repr__()

    def __repr__(self) -> str:
        fmt = (
            "<{0} files(created={1}, deleted={2}, modified={3}, moved={4}, attrib={5}),"
            " folders(created={6}, deleted={7}, modified={8}, moved={9}, attrib={10})>"
        )
        return fmt.format(
            type(self).__name__,
            len(self._files_created),
            len(self._files_deleted),
            len(self._files_modified),
            len(self._files_moved),
            len(self._files_attrib),
            len(self._dirs_created),
            len(self._dirs_deleted),
            len(self._dirs_modified),
            len(self._dirs_moved),
            len(self._dirs_attrib),
        )

    def __len__(self) -> int:
        return sum(len(getattr(self, attr)) for attr in dir(self) if attr.startswith(("_dirs_", "_files_")))

    @property
    def files_created(self) -> list[bytes | str]:
        """List of files that were created."""
        return self._files_created

    @property
    def files_deleted(self) -> list[bytes | str]:
        """List of files that were deleted."""
        return self._files_deleted

    @property
    def files_modified(self) -> list[bytes | str]:
        """List of files that were modified."""
        return self._files_modified

    @property
    def files_moved(self) -> list[tuple[bytes | str, bytes | str]]:
        """List of files that were moved.

        Each event is a two-tuple the first item of which is the path
        that has been renamed to the second item in the tuple.
        """
        return self._files_moved

    @property
    def files_attrib(self) -> list[bytes | str]:
        """List of files whose attributes or permissions were modified."""
        return self._files_attrib

    @property
    def dirs_modified(self) -> list[bytes | str]:
        """List of directories that were modified."""
        return self._dirs_modified

    @property
    def dirs_moved(self) -> list[tuple[bytes | str, bytes | str]]:
        """List of directories that were moved.

        Each event is a two-tuple the first item of which is the path
        that has been renamed to the second item in the tuple.
        """
        return self._dirs_moved

    @property
    def dirs_deleted(self) -> list[bytes | str]:
        """List of directories that were deleted."""
        return self._dirs_deleted

    @property
    def dirs_created(self) -> list[bytes | str]:
        """List of directories that were created."""
        return self._dirs_created

    @property
    def dirs_attrib(self) -> list[bytes | str]:
        """List of directories whose attributes or permissions were modified."""
        return self._dirs_attrib

    class ContextManager:
        """Context manager that creates two directory snapshots and a
        diff object that represents the difference between the two snapshots.

        :param path:
            The directory path for which a snapshot should be taken.
        :type path:
            ``str``
        :param recursive:
            ``True`` if the entire directory tree should be included in the
            snapshot; ``False`` otherwise.
        :type recursive:
            ``bool``
        :param stat:
            Use custom stat function that returns a stat structure for path.
            Currently only st_dev, st_ino, st_mode and st_mtime are needed.

            A function taking a ``path`` as argument which will be called
            for every entry in the directory tree.
        :param listdir:
            Use custom listdir function. For details see ``os.scandir``.
        :param ignore_device:
            A boolean indicating whether to ignore the device id or not.
            By default, a file may be uniquely identified by a combination of its first
            inode and its device id. The problem is that the device id may (or may not)
            change between system boots. This problem would cause the DirectorySnapshotDiff
            to think a file has been deleted and created again but it would be the
            exact same file.
            Set to True only if you are sure you will always use the same device.
        :type ignore_device:
            :class:`bool`
        """

        def __init__(
            self,
            path: str,
            *,
            recursive: bool = True,
            stat: Callable[[str], os.stat_result] = os.stat,
            listdir: Callable[[str | None], Iterator[os.DirEntry]] = os.scandir,
            ignore_device: bool = False,
        ) -> None:
            self.path = path
            self.recursive = recursive
            self.stat = stat
            self.listdir = listdir
            self.ignore_device = ignore_device

        def __enter__(self) -> None:
            self.pre_snapshot = self.get_snapshot()

        def __exit__(self, *args: object) -> None:
            self.post_snapshot = self.get_snapshot()
            self.diff = DirectorySnapshotDiff(
                self.pre_snapshot,
                self.post_snapshot,
                ignore_device=self.ignore_device,
            )

        def get_snapshot(self) -> DirectorySnapshot:
            return DirectorySnapshot(
                path=self.path,
                recursive=self.recursive,
                stat=self.stat,
                listdir=self.listdir,
            )


class DirectorySnapshot:
    """A snapshot of stat information of files in a directory.

    :param path:
        The directory path for which a snapshot should be taken.
    :type path:
        ``str``
    :param recursive:
        ``True`` if the entire directory tree should be included in the
        snapshot; ``False`` otherwise.
    :type recursive:
        ``bool``
    :param stat:
        Use custom stat function that returns a stat structure for path.
        Currently only st_dev, st_ino, st_mode and st_mtime are needed.

        A function taking a ``path`` as argument which will be called
        for every entry in the directory tree.
    :param listdir:
        Use custom listdir function. For details see ``os.scandir``.
    """

    def __init__(
        self,
        path: str,
        *,
        recursive: bool = True,
        stat: Callable[[str], os.stat_result] = os.stat,
        listdir: Callable[[str | None], Iterator[os.DirEntry]] = os.scandir,
    ) -> None:
        self.recursive = recursive
        self.stat = stat
        self.listdir = listdir

        self._stat_info: dict[bytes | str, os.stat_result] = {}
        self._inode_to_path: dict[tuple[int, int], bytes | str] = {}
        self._birthtimes: dict[bytes | str, int | None] = {}

        st = self.stat(path)
        self._stat_info[path] = st
        self._inode_to_path[(st.st_ino, st.st_dev)] = path
        # Linux statx reads the live path, which may no longer exist at diff time.
        self.birthtime(path)

        for p, st in self.walk(path):
            i = (st.st_ino, st.st_dev)
            self._inode_to_path[i] = p
            self._stat_info[p] = st
            self.birthtime(p)

    @staticmethod
    def _dir_identity(path: str, st: os.stat_result) -> tuple[int, int] | str:
        """Identity of a directory for the walk's cycle check.

        Filesystems that report no inode (some VFS, FAT and network mounts)
        would give every directory the same ``(0, st_dev)`` identity, so the
        walk would treat every one after the first as already visited; they
        fall back to the directory's normalized real path (#1509 review).
        """
        if st.st_ino:
            return (st.st_ino, st.st_dev)
        return os.path.realpath(path)

    def walk(self, root: str) -> Iterator[tuple[str, os.stat_result]]:
        """Walk the directory tree, yielding ``(path, stat)`` for every entry.

        A directory is never re-entered while it is still on the walk's own
        path, so a symlink loop pointing back at an ancestor cannot replay
        the tree at every alias level (#1507). A directory reachable twice
        through sibling symlinks is walked once per path, so a snapshot's
        paths never depend on ``scandir`` order (#1509 review).
        """
        active: set[tuple[int, int] | str] = set()
        with contextlib.suppress(OSError):
            active.add(self._dir_identity(root, self.stat(root)))
        yield from self._walk(root, active)

    def _walk(self, root: str, active: set[tuple[int, int] | str]) -> Iterator[tuple[str, os.stat_result]]:
        try:
            paths = [os.path.join(root, entry.name) for entry in self.listdir(root)]
        except OSError as e:
            # Directory may have been deleted between finding it in the directory
            # list of its parent and trying to delete its contents. If this
            # happens we treat it as empty. Likewise if the directory was replaced
            # with a file of the same name (less likely, but possible).
            if e.errno in (errno.ENOENT, errno.ENOTDIR, errno.EINVAL):
                return
            else:
                raise

        entries = []
        for p in paths:
            try:
                st = self.stat(p)
            except OSError:
                # A broken symlink fails stat() on every poll, unlike an entry
                # that merely vanished mid-walk. Record the link itself (via
                # lstat) so its creation and deletion are reported, matching
                # the native observers. Only for the default stat: a custom
                # stat (e.g. a VFS) keeps full control of what it reports.
                if self.stat is not os.stat:
                    continue
                try:
                    st = os.lstat(p)
                except OSError:
                    continue
                if not S_ISLNK(st.st_mode):
                    continue
            entry = (p, st)
            entries.append(entry)
            yield entry

        if self.recursive:
            for path, st in entries:
                with contextlib.suppress(PermissionError):
                    if S_ISDIR(st.st_mode):
                        identity = self._dir_identity(path, st)
                        if identity not in active:
                            active.add(identity)
                            try:
                                yield from self._walk(path, active)
                            finally:
                                active.discard(identity)

    @property
    def paths(self) -> set[bytes | str]:
        """Set of file/directory paths in the snapshot."""
        return set(self._stat_info.keys())

    def path(self, uid: tuple[int, int]) -> bytes | str | None:
        """Returns path for id. None if id is unknown to this snapshot."""
        return self._inode_to_path.get(uid)

    def inode(self, path: bytes | str) -> tuple[int, int]:
        """Returns an id for path."""
        st = self._stat_info[path]
        return (st.st_ino, st.st_dev)

    def isdir(self, path: bytes | str) -> bool:
        """Returns ``True`` if the path is a directory."""
        return S_ISDIR(self._stat_info[path].st_mode)

    def mtime(self, path: bytes | str) -> float:
        """Returns the last modification time for path."""
        return self._stat_info[path].st_mtime

    def birthtime(self, path: bytes | str) -> int | None:
        """Returns the birth/creation time in nanoseconds for path, or None if unsupported.

        - macOS / BSD: uses ``st.st_birthtime_ns``
        - Linux: uses ``statx(2)`` ``stx_btime``, captured when taking the snapshot
          (see https://man7.org/linux/man-pages/man2/statx.2.html)
        """
        if platform.is_windows():
            return None

        # Preserve cached None and zero without querying the live path again.
        if (birthtime := self._birthtimes.get(path, ...)) is not ...:
            return birthtime

        if st := self._stat_info.get(path):
            # macOS / BSD provides st_birthtime_ns natively
            btime_ns: int | None = getattr(st, "st_birthtime_ns", None)
            if btime_ns is not None:
                self._birthtimes[path] = btime = int(btime_ns)
                return btime
            # Fallback to float st_birthtime if nanoseconds attribute is unavailable
            btime_sec: float | None = getattr(st, "st_birthtime", None)
            if btime_sec is not None:
                self._birthtimes[path] = btime = int(btime_sec * 1_000_000_000)
                return btime

        if platform.is_linux() and is_statx_available():
            follow = self.stat == os.stat
            btime_ns = get_statx_birthtime_ns(path, follow_symlinks=follow)
            self._birthtimes[path] = btime_ns
            return btime_ns

        self._birthtimes[path] = None
        return None

    def size(self, path: bytes | str) -> int:
        """Returns the size of the file identified by path."""
        return self._stat_info[path].st_size

    def mode(self, path: bytes | str) -> int:
        """Returns the mode/permissions for path."""
        return self._stat_info[path].st_mode

    def stat_info(self, path: bytes | str) -> os.stat_result:
        """Returns a stat information object for the specified path from
        the snapshot.

        Attached information is subject to change. Do not use unless
        you specify `stat` in constructor. Use :meth:`inode`, :meth:`mtime`,
        :meth:`isdir` instead.

        :param path:
            The path for which stat information should be obtained
            from a snapshot.
        """
        return self._stat_info[path]

    def __sub__(self, previous_dirsnap: DirectorySnapshot) -> DirectorySnapshotDiff:
        """Allow subtracting a DirectorySnapshot object instance from
        another.

        :returns:
            A :class:`DirectorySnapshotDiff` object.
        """
        return DirectorySnapshotDiff(previous_dirsnap, self)

    def __str__(self) -> str:
        return self.__repr__()

    def __repr__(self) -> str:
        return str(self._stat_info)


class EmptyDirectorySnapshot(DirectorySnapshot):
    """Class to implement an empty snapshot. This is used together with
    DirectorySnapshot and DirectorySnapshotDiff in order to get all the files/folders
    in the directory as created.
    """

    def __init__(self) -> None:
        self._stat_info: dict[bytes | str, os.stat_result] = {}

    @staticmethod
    def path(_: Any) -> None:
        """Mock up method to return the path of the received inode. As the snapshot
        is intended to be empty, it always returns None.

        :returns:
            None.
        """
        return

    @property
    def paths(self) -> set:
        """Mock up method to return a set of file/directory paths in the snapshot. As
        the snapshot is intended to be empty, it always returns an empty set.

        :returns:
            An empty set.
        """
        return set()

    def birthtime(self, path: bytes | str) -> int | None:
        """Mock up method to return birth time. As the snapshot is intended to be
        empty, it always returns None.
        """
        return None
