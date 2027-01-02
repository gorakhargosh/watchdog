from __future__ import annotations

import errno
import os
import pickle
import stat
import sys
import time
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest

from watchdog.utils import platform
from watchdog.utils.dirsnapshot import DirectorySnapshot, DirectorySnapshotDiff, EmptyDirectorySnapshot

from .shell import chmod, mkdir, mv, rm, symlink, touch


def wait():
    """
    Wait long enough for file/folder mtime to change. This is needed
    to be able to detected modifications.
    """
    if platform.is_darwin() or platform.is_windows():
        # on macOS resolution of stat.mtime is only 1 second
        time.sleep(1.5)
    else:
        time.sleep(0.5)


@pytest.mark.parametrize("renamed", [False, True])
def test_detect_submicrosecond_mtime_change(tmp_path, renamed):
    source = tmp_path / "source"
    source.write_bytes(b"a")
    timestamp = 1_700_000_000_000_000_000
    os.utime(source, ns=(timestamp, timestamp))
    before = source.stat()
    ref = DirectorySnapshot(str(tmp_path))

    target = source.rename(tmp_path / "target") if renamed else source
    target.write_bytes(b"b")
    os.utime(target, ns=(timestamp, timestamp + 100))
    after = target.stat()
    if before.st_mtime_ns == after.st_mtime_ns:
        pytest.skip("filesystem does not preserve this submicrosecond timestamp change")
    assert before.st_mtime == after.st_mtime

    diff = DirectorySnapshotDiff(ref, DirectorySnapshot(str(tmp_path)))
    assert diff.files_modified == [str(source)]
    assert diff.files_moved == ([(str(source), str(target))] if renamed else [])


@pytest.mark.parametrize(
    ("ref_stat", "new_stat", "modified"),
    [
        ({"st_mtime": 1}, {"st_mtime": 1}, False),
        ({"st_mtime": 1}, {"st_mtime": 2}, True),
        ({"st_mtime": 1, "st_size": 0}, {"st_mtime": 1}, False),
        ({"st_mtime": 1}, {"st_mtime": 1, "st_size": 0}, False),
        ({"st_mtime": 1, "st_size": 0}, {"st_mtime": 1, "st_size": 1}, True),
    ],
)
def test_custom_stat_with_optional_size(p, ref_stat, new_stat, modified):
    """Only st_dev, st_ino, st_mode and st_mtime are needed from a custom stat function."""

    def take_snapshot(fields):
        def custom_stat(path):
            st = os.stat(path)
            return SimpleNamespace(st_dev=st.st_dev, st_ino=st.st_ino, st_mode=st.st_mode, **fields)

        return DirectorySnapshot(p(), stat=custom_stat)

    touch(p("file"))
    diff = DirectorySnapshotDiff(take_snapshot(ref_stat), take_snapshot(new_stat))
    assert diff.files_modified == ([p("file")] if modified else [])
    assert diff.dirs_modified == ([p()] if modified else [])


def test_pickle(p):
    """It should be possible to pickle a snapshot."""
    mkdir(p("dir1"))
    snasphot = DirectorySnapshot(p("dir1"))
    pickle.dumps(snasphot)


def test_move_to(p):
    mkdir(p("dir1"))
    mkdir(p("dir2"))
    touch(p("dir1", "a"))
    ref = DirectorySnapshot(p("dir2"))
    mv(p("dir1", "a"), p("dir2", "b"))
    diff = DirectorySnapshotDiff(ref, DirectorySnapshot(p("dir2")))
    assert diff.files_created == [p("dir2", "b")]


def test_move_to_with_context_manager(p):
    mkdir(p("dir1"))
    touch(p("dir1", "a"))
    mkdir(p("dir2"))

    dir1_cm = DirectorySnapshotDiff.ContextManager(p("dir1"))
    dir2_cm = DirectorySnapshotDiff.ContextManager(p("dir2"))
    with dir1_cm, dir2_cm:
        mv(p("dir1", "a"), p("dir2", "b"))

    assert dir1_cm.diff.files_deleted == [p("dir1", "a")]
    assert dir2_cm.diff.files_created == [p("dir2", "b")]


def test_move_from(p):
    mkdir(p("dir1"))
    mkdir(p("dir2"))
    touch(p("dir1", "a"))
    ref = DirectorySnapshot(p("dir1"))
    mv(p("dir1", "a"), p("dir2", "b"))
    diff = DirectorySnapshotDiff(ref, DirectorySnapshot(p("dir1")))
    assert diff.files_deleted == [p("dir1", "a")]


def test_move_internal(p):
    mkdir(p("dir1"))
    mkdir(p("dir2"))
    touch(p("dir1", "a"))
    ref = DirectorySnapshot(p(""))
    mv(p("dir1", "a"), p("dir2", "b"))
    diff = DirectorySnapshotDiff(ref, DirectorySnapshot(p("")))
    assert diff.files_moved == [(p("dir1", "a"), p("dir2", "b"))]
    assert diff.files_created == []
    assert diff.files_deleted == []


def test_move_replace(p):
    mkdir(p("dir1"))
    mkdir(p("dir2"))
    touch(p("dir1", "a"))
    touch(p("dir2", "b"))
    ref = DirectorySnapshot(p(""))
    mv(p("dir1", "a"), p("dir2", "b"))
    diff = DirectorySnapshotDiff(ref, DirectorySnapshot(p("")))
    assert diff.files_moved == [(p("dir1", "a"), p("dir2", "b"))]
    assert diff.files_deleted == [p("dir2", "b")]
    assert diff.files_created == []


@pytest.mark.skipif(platform.is_windows(), reason="Creating symlinks requires privileges on Windows.")
def test_create_symlink_to_existing_file(p):
    # A new symlink shares its target's inode (the default stat follows symlinks),
    # so it must not be mistaken for a move of the still-present target. See #1110.
    mkdir(p("dir"))
    touch(p("dir", "a"))
    ref = DirectorySnapshot(p(""))
    symlink("a", p("dir", "a.link"))
    diff = DirectorySnapshotDiff(ref, DirectorySnapshot(p("")))
    assert diff.files_created == [p("dir", "a.link")]
    assert diff.files_moved == []
    assert diff.files_deleted == []


@pytest.mark.skipif(platform.is_windows(), reason="Creating symlinks requires privileges on Windows.")
def test_delete_symlink_to_existing_file(p):
    # Removing a symlink whose target remains must be reported as a deletion, not
    # a move onto the target that keeps the shared inode. See #1110.
    mkdir(p("dir"))
    touch(p("dir", "a"))
    symlink("a", p("dir", "a.link"))
    ref = DirectorySnapshot(p(""))
    rm(p("dir", "a.link"))
    diff = DirectorySnapshotDiff(ref, DirectorySnapshot(p("")))
    assert diff.files_deleted == [p("dir", "a.link")]
    assert diff.files_moved == []
    assert diff.files_created == []


@pytest.mark.skipif(platform.is_windows(), reason="Creating symlinks requires privileges on Windows.")
def test_create_broken_symlink(p):
    # A broken symlink fails stat(), but it is a real directory entry: its
    # creation must be reported instead of the link being silently omitted
    # from the snapshot.
    mkdir(p("dir"))
    ref = DirectorySnapshot(p(""))
    symlink("missing", p("dir", "broken.link"))
    diff = DirectorySnapshotDiff(ref, DirectorySnapshot(p("")))
    assert diff.files_created == [p("dir", "broken.link")]
    assert diff.files_moved == []
    assert diff.files_deleted == []


@pytest.mark.skipif(platform.is_windows(), reason="Creating symlinks requires privileges on Windows.")
def test_delete_broken_symlink(p):
    mkdir(p("dir"))
    symlink("missing", p("dir", "broken.link"))
    ref = DirectorySnapshot(p(""))
    rm(p("dir", "broken.link"))
    diff = DirectorySnapshotDiff(ref, DirectorySnapshot(p("")))
    assert diff.files_deleted == [p("dir", "broken.link")]
    assert diff.files_moved == []
    assert diff.files_created == []


def test_dir_modify_on_create(p):
    ref = DirectorySnapshot(p(""))
    wait()
    touch(p("a"))
    diff = DirectorySnapshotDiff(ref, DirectorySnapshot(p("")))
    assert diff.dirs_modified == [p("")]


def test_dir_modify_on_move(p):
    mkdir(p("dir1"))
    mkdir(p("dir2"))
    touch(p("dir1", "a"))
    ref = DirectorySnapshot(p(""))
    wait()
    mv(p("dir1", "a"), p("dir2", "b"))
    diff = DirectorySnapshotDiff(ref, DirectorySnapshot(p("")))
    assert set(diff.dirs_modified) == {p("dir1"), p("dir2")}


def test_detect_modify_for_moved_files(p):
    touch(p("a"))
    ref = DirectorySnapshot(p(""))
    wait()
    touch(p("a"))
    mv(p("a"), p("b"))
    diff = DirectorySnapshotDiff(ref, DirectorySnapshot(p("")))
    assert diff.files_moved == [(p("a"), p("b"))]
    assert diff.files_modified == [p("a")]


def test_replace_dir_with_file(p):
    # Replace a dir with a file of the same name just before the normal listdir
    # call and ensure it doesn't cause an exception

    def listdir_fcn(path):
        if path == p("root", "dir"):
            rm(path, recursive=True)
            touch(path)
        return os.scandir(path)

    mkdir(p("root"))
    mkdir(p("root", "dir"))

    # Should NOT raise an OSError (ENOTDIR)
    DirectorySnapshot(p("root"), listdir=listdir_fcn)


def test_permission_error(p):
    # Test that unreadable folders are not raising exceptions
    mkdir(p("a", "b", "c"), parents=True)

    ref = DirectorySnapshot(p(""))
    walk_orig = DirectorySnapshot._walk  # noqa: SLF001

    def _walk(self, root, active):
        """Generate a permission error on folder "a/b"."""
        # Generate the permission error
        if root.startswith(p("a", "b")):
            raise OSError(errno.EACCES, os.strerror(errno.EACCES))

        # Mimic the original method
        yield from walk_orig(self, root, active)

    with patch.object(DirectorySnapshot, "_walk", new=_walk):
        # Should NOT raise an OSError (EACCES)
        new_snapshot = DirectorySnapshot(p(""))

    diff = DirectorySnapshotDiff(ref, new_snapshot)
    assert repr(diff)
    assert len(diff) == 1

    # Children of a/b/ are no more accessible and so removed in the new snapshot
    assert diff.dirs_deleted == [(p("a", "b", "c"))]


def test_ignore_device(p):
    # Create a file and take a snapshot.
    touch(p("file"))
    ref = DirectorySnapshot(p(""))
    wait()

    inode_orig = DirectorySnapshot.inode

    inode_times = 0

    def inode(self, path):
        # This function will always return a different device_id,
        # even for the same file.
        nonlocal inode_times
        result = inode_orig(self, path)
        inode_times += 1
        return result[0], result[1] + inode_times

    # Set the custom inode function.
    with patch.object(DirectorySnapshot, "inode", new=inode):
        # If we make the diff of the same directory, since by default the
        # DirectorySnapshotDiff compares the snapshots using the device_id (and it will
        # be different), it thinks that the same file has been deleted and created again.
        snapshot = DirectorySnapshot(p(""))
        diff_with_device = DirectorySnapshotDiff(ref, snapshot)
        assert diff_with_device.files_deleted == [(p("file"))]
        assert diff_with_device.files_created == [(p("file"))]

        # Otherwise, if we choose to ignore the device, the file will not be detected as
        # deleted and re-created.
        snapshot = DirectorySnapshot(p(""))
        diff_without_device = DirectorySnapshotDiff(ref, snapshot, ignore_device=True)
        assert not len(diff_without_device)
        assert diff_without_device.files_deleted == []
        assert diff_without_device.files_created == []


def stat_with_changed_device(path):
    # Change the device ID while preserving the fields used by DirectorySnapshot.
    stat = os.stat(path)
    values = list(stat)
    values[2] += 1
    extra = {"st_atime": stat.st_atime, "st_mtime": stat.st_mtime, "st_ctime": stat.st_ctime}
    if hasattr(stat, "st_birthtime"):
        extra["st_birthtime"] = stat.st_birthtime
    return os.stat_result(values, extra)


@pytest.mark.parametrize("is_directory", [False, True])
@pytest.mark.parametrize("modified", [False, True])
@pytest.mark.parametrize("ignore_device", [False, True])
def test_move_with_changed_device(p, is_directory, modified, ignore_device):
    source = p("before")
    destination = p("after")
    if is_directory:
        mkdir(source)
    else:
        touch(source)
    os.utime(source, (1000, 1000))
    ref = DirectorySnapshot(p(""))
    mv(source, destination)
    os.utime(destination, (1000, 1010 if modified else 1000))

    snapshot = DirectorySnapshot(p(""), stat=stat_with_changed_device)
    diff = DirectorySnapshotDiff(ref, snapshot, ignore_device=ignore_device)
    kind = "dirs" if is_directory else "files"
    if ignore_device:
        assert getattr(diff, f"{kind}_moved") == [(source, destination)]
        assert getattr(diff, f"{kind}_deleted") == []
        assert getattr(diff, f"{kind}_created") == []
        assert (source in getattr(diff, f"{kind}_modified")) == modified
    else:
        assert getattr(diff, f"{kind}_moved") == []
        assert source in getattr(diff, f"{kind}_deleted")
        assert destination in getattr(diff, f"{kind}_created")


def test_ignore_device_preserves_hard_link_moves(p):
    touch(p("a"))
    try:
        os.link(p("a"), p("b"))
    except OSError as e:
        pytest.skip(f"Hard links are unavailable: {e}")

    def listdir(path):
        with os.scandir(path) as entries:
            yield from sorted(entries, key=lambda entry: entry.name)

    ref = DirectorySnapshot(p(""))
    mv(p("a"), p("c"))
    snapshot = DirectorySnapshot(p(""), listdir=listdir)
    expected = DirectorySnapshotDiff(ref, snapshot)
    changed = DirectorySnapshot(p(""), stat=stat_with_changed_device, listdir=listdir)
    diff = DirectorySnapshotDiff(ref, changed, ignore_device=True)
    assert set(diff.files_moved) == set(expected.files_moved)
    assert diff.files_created == expected.files_created
    assert diff.files_deleted == expected.files_deleted


@pytest.mark.parametrize("ignore_device", [False, True])
@pytest.mark.parametrize("reverse", [False, True])
def test_empty_snapshot(p, ignore_device, reverse):
    # Create a file and declare a DirectorySnapshot and a EmptyDirectorySnapshot.
    # When we make the diff, although both objects were declared with the same items on
    # the directory, the file and directories created BEFORE the DirectorySnapshot will
    # be detected as newly created.

    touch(p("a"))
    mkdir(p("b", "c"), parents=True)
    ref = DirectorySnapshot(p(""))
    empty = EmptyDirectorySnapshot()
    assert repr(empty) == "{}"

    diff = (
        DirectorySnapshotDiff(ref, empty, ignore_device=ignore_device)
        if reverse
        else DirectorySnapshotDiff(empty, ref, ignore_device=ignore_device)
    )
    assert len(diff) == 4
    kind = "deleted" if reverse else "created"
    assert getattr(diff, f"files_{kind}") == [p("a")]
    assert sorted(getattr(diff, f"dirs_{kind}")) == sorted([p(""), p("b"), p("b", "c")])


def test_snapshot_diff_respects_overridden_paths(p):
    hidden = p("hidden")

    class FilteredSnapshot(DirectorySnapshot):
        @property
        def paths(self):
            return super().paths - {hidden}

    touch(hidden)
    touch(p("visible"))
    full = DirectorySnapshot(p(""))
    filtered = FilteredSnapshot(p(""))

    assert DirectorySnapshotDiff(full, filtered).files_deleted == [hidden]
    assert DirectorySnapshotDiff(filtered, full).files_created == [hidden]


def test_attrib_on_chmod(p):
    touch(p("a"))
    mkdir(p("dir1"))
    ref = DirectorySnapshot(p(""))
    mode = stat.S_IREAD if platform.is_windows() else 0o777
    chmod(p("a"), mode)
    chmod(p("dir1"), mode)
    new_snapshot = DirectorySnapshot(p(""))
    diff = DirectorySnapshotDiff(ref, new_snapshot)
    try:
        assert diff.files_attrib == [p("a")]
        assert diff.dirs_attrib == [p("dir1")]
        assert diff.files_modified == []
        assert diff.dirs_modified == []
        assert new_snapshot.mode(p("a")) == os.stat(p("a")).st_mode
    finally:
        chmod(p("a"), stat.S_IWRITE if platform.is_windows() else 0o644)
        chmod(p("dir1"), stat.S_IWRITE if platform.is_windows() else 0o755)


class _FakeDirEntry:
    def __init__(self, name: str) -> None:
        self.name = name


def _fake_snapshot(root: str, entries: dict[str, tuple]) -> DirectorySnapshot:
    """Build a DirectorySnapshot from injected stat/listdir functions.

    ``entries`` maps a file/dir name to ``(inode, size, mtime, is_dir, [birthtime])``.
    """
    stats = {root: os.stat_result((stat.S_IFDIR | 0o755, 1, 1, 1, 0, 0, 0, 0, 0, 0))}
    birthtimes: dict[bytes | str, int] = {}
    for name, spec in entries.items():
        inode = spec[0]
        size = spec[1]
        mtime = spec[2]
        is_dir = spec[3] if len(spec) > 3 else False
        birthtime = spec[4] if len(spec) > 4 else None

        mode = (stat.S_IFDIR | 0o755) if is_dir else (stat.S_IFREG | 0o644)
        extra: dict[str, Any] = {"st_atime": mtime, "st_mtime": mtime, "st_ctime": mtime}
        full_path = os.path.join(root, name)
        if birthtime is not None:
            btime_ns = int(birthtime * 1_000_000_000) if isinstance(birthtime, float) else int(birthtime)
            if hasattr(os.stat_result, "st_birthtime"):
                extra["st_birthtime"] = birthtime if isinstance(birthtime, float) else (birthtime / 1e9)
            birthtimes[full_path] = btime_ns

        stats[full_path] = os.stat_result((mode, inode, 1, 1, 0, 0, size, mtime, mtime, mtime), extra)

    def fake_listdir(path: str | None) -> list[_FakeDirEntry]:
        return [_FakeDirEntry(name) for name in entries] if path == root else []

    snapshot = DirectorySnapshot(root, recursive=False, stat=stats.__getitem__, listdir=fake_listdir)
    snapshot._birthtimes.update(birthtimes)  # noqa: SLF001
    return snapshot


def test_modified_file_rotated_over_an_existing_file(p: Any) -> None:
    ref = _fake_snapshot(p(""), {"log": (42, 10, 1, False), "log.1": (43, 11, 1, False)})
    # Append to log, rotate it to log.1, then start a new log. Both names still exist.
    snapshot = _fake_snapshot(p(""), {"log": (44, 0, 2, False), "log.1": (42, 12, 2, False)})

    diff = DirectorySnapshotDiff(ref, snapshot)

    assert diff.files_moved == [(p("log"), p("log.1"))]
    assert diff.files_created == [p("log")]
    assert diff.files_deleted == [p("log.1")]
    assert diff.files_modified == [p("log")]


@pytest.mark.parametrize(
    ("spec_old", "spec_new", "is_dir_old", "is_dir_new"),
    [
        # 1. Inode reused, differing birth time (macOS, Linux statx, #992)
        ((42, 10, 1000, 500.0), (42, 10, 1000, 900.0), False, False),
        # 2. Inode reused, file deleted and directory created with same inode (#303)
        ((42, 4096, 1000, None), (42, 4096, 1000, None), False, True),
    ],
)
def test_inode_reuse_is_not_a_move(
    p: Any,
    spec_old: tuple[Any, ...],
    spec_new: tuple[Any, ...],
    *,
    is_dir_old: bool,
    is_dir_new: bool,
) -> None:
    # The injected birth times model platforms where birth time is supported.
    with patch("watchdog.utils.dirsnapshot.platform.is_windows", return_value=False):
        ref = _fake_snapshot(p(""), {"old": (spec_old[0], spec_old[1], spec_old[2], is_dir_old, spec_old[3])})
        snapshot = _fake_snapshot(p(""), {"new": (spec_new[0], spec_new[1], spec_new[2], is_dir_new, spec_new[3])})
        diff = DirectorySnapshotDiff(ref, snapshot)

    assert diff.files_moved == []
    assert diff.dirs_moved == []

    deleted_list = diff.dirs_deleted if is_dir_old else diff.files_deleted
    created_list = diff.dirs_created if is_dir_new else diff.files_created
    assert deleted_list == [p("old")]
    assert created_list == [p("new")]


@pytest.mark.parametrize(
    ("was_dir", "is_dir", "old_birthtime", "new_birthtime"),
    [
        (False, False, 100, 200),
        (True, True, 100, 200),
        (False, True, None, None),
        (True, False, None, None),
        (False, False, 0, 200),
    ],
)
@pytest.mark.parametrize("modified", [False, True])
def test_same_path_replacement(p, was_dir, is_dir, old_birthtime, new_birthtime, modified):
    # An inode can be reused at its original path, even with the same size/mtime.
    with patch("watchdog.utils.dirsnapshot.platform.is_windows", return_value=False):
        ref = _fake_snapshot(p(""), {"entry": (42, 10, 1000, was_dir, old_birthtime)})
        snapshot = _fake_snapshot(
            p(""), {"entry": (42, 20 if modified else 10, 2000 if modified else 1000, is_dir, new_birthtime)}
        )
        diff = DirectorySnapshotDiff(ref, snapshot)

    assert diff.files_deleted == ([] if was_dir else [p("entry")])
    assert diff.dirs_deleted == ([p("entry")] if was_dir else [])
    assert diff.files_created == ([] if is_dir else [p("entry")])
    assert diff.dirs_created == ([p("entry")] if is_dir else [])
    assert diff.files_moved == diff.dirs_moved == []
    assert diff.files_modified == diff.dirs_modified == []
    assert diff.files_attrib == diff.dirs_attrib == []


@pytest.mark.parametrize("os_platform", ["freebsd14", "freebsd15"])
@pytest.mark.parametrize("is_dir", [False, True])
@pytest.mark.parametrize("new_mtime", [500, 2500])
def test_freebsd_backdated_birthtime_is_not_a_replacement(p, os_platform, is_dir, new_mtime):
    with (
        patch("watchdog.utils.dirsnapshot.platform.is_windows", return_value=False),
        patch("sys.platform", os_platform),
    ):
        ref = _fake_snapshot(p(""), {"entry": (42, 10, 2000, is_dir, 1500.0)})
        snapshot = _fake_snapshot(p(""), {"entry": (42, 10, new_mtime, is_dir, 500.0)})
        diff = DirectorySnapshotDiff(ref, snapshot)

    assert diff.files_created == diff.dirs_created == []
    assert diff.files_deleted == diff.dirs_deleted == []
    assert diff.files_moved == diff.dirs_moved == []
    assert diff.files_modified == ([] if is_dir else [p("entry")])
    assert diff.dirs_modified == ([p("entry")] if is_dir else [])


def test_non_freebsd_older_birthtime_is_a_replacement(p):
    with (
        patch("watchdog.utils.dirsnapshot.platform.is_windows", return_value=False),
        patch("sys.platform", "linux"),
    ):
        ref = _fake_snapshot(p(""), {"entry": (42, 10, 2000, False, 1500.0)})
        snapshot = _fake_snapshot(p(""), {"entry": (42, 10, 500, False, 500.0)})
        diff = DirectorySnapshotDiff(ref, snapshot)

    assert diff.files_created == diff.files_deleted == [p("entry")]
    assert diff.files_modified == []


@pytest.mark.skipif(not sys.platform.startswith("freebsd"), reason="FreeBSD filesystem timestamp behavior")
def test_freebsd_touch_backdated_file(p):
    touch(p("entry"))
    ref = DirectorySnapshot(p(""))
    os.utime(p("entry"), (1000, 1000))
    diff = DirectorySnapshotDiff(ref, DirectorySnapshot(p("")))
    assert diff.files_created == diff.files_deleted == []
    assert diff.files_modified == [p("entry")]


@pytest.mark.parametrize("is_dir", [False, True])
@pytest.mark.parametrize("birthtimes", [(100, 100), (0, 0), (None, 100), (100, None), (None, None)])
@pytest.mark.parametrize("modified", [False, True])
def test_same_path_unchanged_identity(p, is_dir, birthtimes, modified):
    # Missing birth times preserve the inode-only fallback; matching ones allow edits.
    with patch("watchdog.utils.dirsnapshot.platform.is_windows", return_value=False):
        ref = _fake_snapshot(p(""), {"entry": (42, 10, 1000, is_dir, birthtimes[0])})
        snapshot = _fake_snapshot(
            p(""), {"entry": (42, 20 if modified else 10, 2000 if modified else 1000, is_dir, birthtimes[1])}
        )
        diff = DirectorySnapshotDiff(ref, snapshot)

    assert diff.files_deleted == diff.dirs_deleted == []
    assert diff.files_created == diff.dirs_created == []
    assert diff.files_moved == diff.dirs_moved == []
    assert diff.files_modified == ([p("entry")] if modified and not is_dir else [])
    assert diff.dirs_modified == ([p("entry")] if modified and is_dir else [])
    assert diff.files_attrib == diff.dirs_attrib == []


def test_matching_birthtime_is_detected_as_move(p: Any) -> None:
    """True file move preserving inode and birth time is detected as a move."""
    ref = _fake_snapshot(p(""), {"old": (42, 10, 1000, False, 500.0)})
    snapshot = _fake_snapshot(p(""), {"new": (42, 10, 1000, False, 500.0)})
    diff = DirectorySnapshotDiff(ref, snapshot)

    assert diff.files_moved == [(p("old"), p("new"))]
    assert diff.files_deleted == []
    assert diff.files_created == []


@pytest.mark.parametrize("is_dir", [False, True])
def test_linux_birthtime_is_captured_before_inode_reuse(p: Any, *, is_dir: bool) -> None:
    live_birthtimes = {p("old"): 100}
    with (
        patch("watchdog.utils.dirsnapshot.platform.is_windows", return_value=False),
        patch("watchdog.utils.dirsnapshot.platform.is_linux", return_value=True),
        patch("watchdog.utils.dirsnapshot.is_statx_available", return_value=True),
        patch(
            "watchdog.utils.dirsnapshot.get_statx_birthtime_ns",
            side_effect=lambda path, **kwargs: live_birthtimes.get(path),
        ),
    ):
        ref = _fake_snapshot(p(""), {"old": (42, 10, 1000, is_dir)})
        live_birthtimes.clear()
        live_birthtimes[p("new")] = 200
        snapshot = _fake_snapshot(p(""), {"new": (42, 10, 1000, is_dir)})
        diff = DirectorySnapshotDiff(ref, snapshot)

        assert ref.birthtime(p("old")) == 100
        assert snapshot.birthtime(p("new")) == 200
    assert diff.files_moved == []
    assert diff.dirs_moved == []
    assert (diff.dirs_deleted if is_dir else diff.files_deleted) == [p("old")]
    assert (diff.dirs_created if is_dir else diff.files_created) == [p("new")]


@pytest.mark.parametrize("birthtime", [None, 0])
def test_linux_birthtime_does_not_retry_snapshot_lookup(p: Any, birthtime: int | None) -> None:
    with (
        patch("watchdog.utils.dirsnapshot.platform.is_windows", return_value=False),
        patch("watchdog.utils.dirsnapshot.platform.is_linux", return_value=True),
        patch("watchdog.utils.dirsnapshot.is_statx_available", return_value=True),
        patch("watchdog.utils.dirsnapshot.get_statx_birthtime_ns", return_value=birthtime) as statx,
    ):
        snapshot = _fake_snapshot(p(""), {"file": (42, 10, 1000, False)})
        assert statx.call_count == 2  # The root and its file are captured once each.
        statx.return_value = 200
        assert snapshot.birthtime(p("file")) == birthtime
        assert snapshot.birthtime(p("file")) == birthtime
        assert statx.call_count == 2


@pytest.mark.skipif(not platform.is_linux(), reason="Requires Linux statx birth times.")
def test_linux_birthtime_survives_rename(p: Any) -> None:
    from watchdog.utils.statx import get_statx_birthtime_ns

    touch(p("old"))
    birthtime = get_statx_birthtime_ns(p("old"))
    if birthtime is None:
        pytest.skip("The filesystem does not expose statx birth times.")

    ref = DirectorySnapshot(p(""))
    mv(p("old"), p("new"))
    snapshot = DirectorySnapshot(p(""))

    assert ref.birthtime(p("old")) == birthtime
    assert snapshot.birthtime(p("new")) == birthtime
    assert DirectorySnapshotDiff(ref, snapshot).files_moved == [(p("old"), p("new"))]


def test_windows_birthtime_does_not_populate_cache(p: Any) -> None:
    with (
        patch("watchdog.utils.dirsnapshot.platform.is_windows", return_value=True),
        patch("watchdog.utils.dirsnapshot.get_statx_birthtime_ns") as statx,
    ):
        snapshot = _fake_snapshot(p(""), {"file": (42, 10, 1000, False)})
        assert snapshot.birthtime(p("file")) is None
        assert snapshot.birthtime(p("")) is None
        assert snapshot._birthtimes == {}  # noqa: SLF001
        statx.assert_not_called()


@pytest.mark.parametrize("ignore_device", [False, True])
@pytest.mark.parametrize(("source", "destination"), [("a", "c"), ("c", "a")])
def test_hard_link_rename_has_no_duplicate_create_or_delete(p, ignore_device, source, destination):
    touch(p(source))
    try:
        os.link(p(source), p("b"))
    except OSError as e:
        pytest.skip(f"Hard links are unavailable: {e}")

    def listdir(path):
        with os.scandir(path) as entries:
            yield from sorted(entries, key=lambda entry: entry.name)

    ref = DirectorySnapshot(p(""), listdir=listdir)
    mv(p(source), p(destination))
    snapshot = DirectorySnapshot(p(""), listdir=listdir)
    diff = DirectorySnapshotDiff(ref, snapshot, ignore_device=ignore_device)

    assert diff.files_moved == [(p(source), p(destination))]
    assert diff.files_deleted == []
    assert diff.files_created == []


@pytest.mark.skipif(platform.is_windows(), reason="Creating symlinks requires privileges on Windows.")
def test_symlink_loop_is_not_retraversed(p):
    # A symlink pointing at an ancestor must not replay the whole tree at
    # every alias level (#1507).
    mkdir(p("dir1"))
    symlink(p(""), p("dir1", "loop"))
    snapshot = DirectorySnapshot(p(""))
    assert set(snapshot.paths) == {p(""), p("dir1"), p("dir1", "loop")}


@pytest.mark.skipif(platform.is_windows(), reason="Creating symlinks requires privileges on Windows.")
def test_symlink_loop_reports_modification_once(p):
    # Before the fix one real modification was reported once per alias level
    # of a symlink loop, each time with a bogus alias path (#1507).
    mkdir(p("dir1"))
    symlink(p(""), p("dir1", "loop"))
    touch(p("a"))
    ref = DirectorySnapshot(p(""))
    wait()
    touch(p("a"))
    diff = DirectorySnapshotDiff(ref, DirectorySnapshot(p("")))
    assert diff.files_modified == [p("a")]


@pytest.mark.skipif(platform.is_windows(), reason="Creating symlinks requires privileges on Windows.")
def test_symlink_to_sibling_directory_is_walked_once_per_path(p):
    # A directory reachable both directly and through a sibling symlink is
    # walked once per path, whatever order scandir yields: both spellings
    # are in every snapshot, so a poll-to-poll diff never reports moves
    # between them (#1509 review).
    mkdir(p("dir1"))
    mkdir(p("dir2"))
    touch(p("dir2", "a"))
    symlink(p("dir2"), p("dir1", "link"), target_is_directory=True)
    snapshot = DirectorySnapshot(p(""))
    assert p("dir2", "a") in snapshot.paths
    assert p("dir1", "link", "a") in snapshot.paths


@pytest.mark.skipif(platform.is_windows(), reason="Creating symlinks requires privileges on Windows.")
def test_walk_subclass_overriding_is_called(p):
    # walk() keeps its one-argument signature: a subclass overriding it is
    # called as before (#1509 review).
    calls = []

    class Subclassed(DirectorySnapshot):
        def walk(self, root):
            calls.append(root)
            yield from super().walk(root)

    mkdir(p("a"))
    Subclassed(p(""))
    assert calls == [p("")]


@pytest.mark.skipif(platform.is_windows(), reason="Creating symlinks requires privileges on Windows.")
def test_zero_inode_directories_are_all_walked(p):
    # Filesystems that report no inode (some VFS, FAT and network mounts)
    # gave every directory the same (0, st_dev) identity, so the walk
    # skipped every directory after the first (#1509 review).
    root = p("")
    mode_dir = stat.S_IFDIR | 0o755
    stats = {
        root: os.stat_result((mode_dir, 1, 1, 1, 0, 0, 0, 0, 0, 0)),
        p("a"): os.stat_result((mode_dir, 0, 1, 1, 0, 0, 0, 1000, 1000, 1000)),
        p("b"): os.stat_result((mode_dir, 0, 1, 1, 0, 0, 0, 1000, 1000, 1000)),
    }

    def fake_listdir(path):
        return [_FakeDirEntry(name) for name in ("a", "b")] if path == root else []

    with patch("watchdog.utils.dirsnapshot.platform.is_windows", return_value=True):
        snapshot = DirectorySnapshot(root, recursive=True, stat=stats.__getitem__, listdir=fake_listdir)
    assert {p("a"), p("b")} <= set(snapshot.paths)


@pytest.mark.parametrize("ignore_device", [False, True])
def test_hard_links_renamed_together_are_paired_one_to_one(p, ignore_device):
    # Each renamed hard link must be reported by exactly one move, even though
    # all of them share the same inode.
    touch(p("a"))
    try:
        os.link(p("a"), p("b"))
    except OSError as e:
        pytest.skip(f"Hard links are unavailable: {e}")

    def listdir(path):
        with os.scandir(path) as entries:
            yield from sorted(entries, key=lambda entry: entry.name)

    ref = DirectorySnapshot(p(""), listdir=listdir)
    mv(p("a"), p("c"))
    mv(p("b"), p("d"))
    snapshot = DirectorySnapshot(p(""), listdir=listdir)
    diff = DirectorySnapshotDiff(ref, snapshot, ignore_device=ignore_device)

    assert sorted(diff.files_moved) == [(p("a"), p("c")), (p("b"), p("d"))]
    assert diff.files_deleted == []
    assert diff.files_created == []


@pytest.mark.parametrize("ignore_device", [False, True])
def test_hard_links_in_renamed_directory_are_moved_once(p, ignore_device):
    mkdir(p("dir1"))
    touch(p("dir1", "a"))
    try:
        os.link(p("dir1", "a"), p("dir1", "b"))
    except OSError as e:
        pytest.skip(f"Hard links are unavailable: {e}")

    ref = DirectorySnapshot(p(""))
    mv(p("dir1"), p("dir2"))
    snapshot = DirectorySnapshot(p(""))
    diff = DirectorySnapshotDiff(ref, snapshot, ignore_device=ignore_device)

    assert diff.dirs_moved == [(p("dir1"), p("dir2"))]
    assert sorted(diff.files_moved) == [(p("dir1", "a"), p("dir2", "a")), (p("dir1", "b"), p("dir2", "b"))]
    assert diff.files_deleted == []
    assert diff.files_created == []


def test_renaming_one_hard_link_keeps_the_other(p):
    touch(p("a"))
    try:
        os.link(p("a"), p("b"))
    except OSError as e:
        pytest.skip(f"Hard links are unavailable: {e}")

    ref = DirectorySnapshot(p(""))
    mv(p("b"), p("c"))
    diff = DirectorySnapshotDiff(ref, DirectorySnapshot(p("")))

    assert diff.files_moved == [(p("b"), p("c"))]
    assert diff.files_deleted == []
    assert diff.files_created == []
