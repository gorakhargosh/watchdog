""":module: watchdog.observers.winapi
:synopsis: Windows API-Python interface (removes dependency on ``pywin32``).
:author: theller@ctypes.org (Thomas Heller)
:author: will@willmcgugan.com (Will McGugan)
:author: ryan@rfk.id.au (Ryan Kelly)
:author: yesudeep@gmail.com (Yesudeep Mangalapilly)
:author: thomas.amland@gmail.com (Thomas Amland)
:author: Mickaël Schoentgen <contact@tiger-222.fr>
:platforms: windows
"""

from __future__ import annotations

import contextlib
import ctypes
import queue
import struct
import threading
import time
from ctypes.wintypes import BOOL, DWORD, HANDLE, LPCWSTR, LPVOID, LPWSTR
from dataclasses import dataclass
from functools import reduce
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from typing import Any

    from watchdog.utils import Seconds

# Invalid handle value.
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

# File notification constants.
FILE_NOTIFY_CHANGE_FILE_NAME = 0x01
FILE_NOTIFY_CHANGE_DIR_NAME = 0x02
FILE_NOTIFY_CHANGE_ATTRIBUTES = 0x04
FILE_NOTIFY_CHANGE_SIZE = 0x08
FILE_NOTIFY_CHANGE_LAST_WRITE = 0x010
FILE_NOTIFY_CHANGE_LAST_ACCESS = 0x020
FILE_NOTIFY_CHANGE_CREATION = 0x040
FILE_NOTIFY_CHANGE_SECURITY = 0x0100

FILE_FLAG_BACKUP_SEMANTICS = 0x02000000
FILE_FLAG_OVERLAPPED = 0x40000000
FILE_LIST_DIRECTORY = 1
FILE_SHARE_READ = 0x01
FILE_SHARE_WRITE = 0x02
FILE_SHARE_DELETE = 0x04
OPEN_EXISTING = 3

# File attribute constants (used with FILE_NOTIFY_EXTENDED_INFORMATION.FileAttributes).
FILE_ATTRIBUTE_DIRECTORY = 0x10

VOLUME_NAME_NT = 0x02

# File action constants.
FILE_ACTION_CREATED = 1
FILE_ACTION_DELETED = 2
FILE_ACTION_MODIFIED = 3
FILE_ACTION_RENAMED_OLD_NAME = 4
FILE_ACTION_RENAMED_NEW_NAME = 5
FILE_ACTION_DELETED_SELF = 0xFFFE
FILE_ACTION_OVERFLOW = 0xFFFF

# Aliases
FILE_ACTION_ADDED = FILE_ACTION_CREATED
FILE_ACTION_REMOVED = FILE_ACTION_DELETED
FILE_ACTION_REMOVED_SELF = FILE_ACTION_DELETED_SELF

THREAD_TERMINATE = 0x0001

# IO waiting constants.
WAIT_ABANDONED = 0x00000080
WAIT_IO_COMPLETION = 0x000000C0
WAIT_OBJECT_0 = 0x00000000
WAIT_TIMEOUT = 0x00000102

# Error codes
ERROR_INVALID_FUNCTION = 1
ERROR_FILE_NOT_FOUND = 2
ERROR_PATH_NOT_FOUND = 3
ERROR_NOT_SUPPORTED = 50
ERROR_OPERATION_ABORTED = 995
ERROR_ELEMENT_NOT_FOUND = 1168


class OVERLAPPED(ctypes.Structure):
    _fields_ = (
        ("Internal", LPVOID),
        ("InternalHigh", LPVOID),
        ("Offset", DWORD),
        ("OffsetHigh", DWORD),
        ("Pointer", LPVOID),
        ("hEvent", HANDLE),
    )


def _errcheck_bool(value: Any | None, func: Any, args: Any) -> Any:
    if not value:
        raise ctypes.WinError()  # type: ignore[attr-defined]
    return args


def _errcheck_handle(value: Any | None, func: Any, args: Any) -> Any:
    if not value:
        raise ctypes.WinError()  # type: ignore[attr-defined]
    if value == INVALID_HANDLE_VALUE:
        raise ctypes.WinError()  # type: ignore[attr-defined]
    return args


def _errcheck_dword(value: Any | None, func: Any, args: Any) -> Any:
    if value == 0xFFFFFFFF:
        raise ctypes.WinError()  # type: ignore[attr-defined]
    return args


def _errcheck_final_path_length(value: Any | None, func: Any, args: Any) -> Any:
    """Validate ``GetFinalPathNameByHandleW`` return value and return the TCHAR length.

    ``GetFinalPathNameByHandleW`` returns ``0`` on failure (unlike
    ``WaitForSingleObjectEx``, which returns ``0xFFFFFFFF``) and returns the
    written or required buffer length on success.
    """
    if not value:
        raise ctypes.WinError()  # type: ignore[attr-defined]
    return int(value)


kernel32 = ctypes.WinDLL("kernel32")  # type: ignore[attr-defined]

ReadDirectoryChangesW = kernel32.ReadDirectoryChangesW
ReadDirectoryChangesW.restype = BOOL
ReadDirectoryChangesW.errcheck = _errcheck_bool
ReadDirectoryChangesW.argtypes = (
    HANDLE,  # hDirectory
    LPVOID,  # lpBuffer
    DWORD,  # nBufferLength
    BOOL,  # bWatchSubtree
    DWORD,  # dwNotifyFilter
    ctypes.POINTER(DWORD),  # lpBytesReturned
    ctypes.POINTER(OVERLAPPED),  # lpOverlapped
    LPVOID,  # FileIOCompletionRoutine # lpCompletionRoutine
)

# ReadDirectoryChangesExW was added in Windows 10, version 1709 (Fall 2017) and Windows Server 2016.
# It supports returning extended information to differentiate content and metadata modifications.
# References:
# - https://learn.microsoft.com/en-us/windows/win32/api/winbase/nf-winbase-readdirectorychangesexw
# - https://learn.microsoft.com/en-us/windows/win32/api/winnt/ns-winnt-file_notify_extended_information
READ_DIRECTORY_NOTIFY_INFORMATION = 1
READ_DIRECTORY_NOTIFY_EXTENDED_INFORMATION = 2

ReadDirectoryChangesExW = getattr(kernel32, "ReadDirectoryChangesExW", None)
if ReadDirectoryChangesExW is not None:
    ReadDirectoryChangesExW.restype = BOOL
    ReadDirectoryChangesExW.errcheck = _errcheck_bool
    ReadDirectoryChangesExW.argtypes = (
        HANDLE,  # hDirectory
        LPVOID,  # lpBuffer
        DWORD,  # nBufferLength
        BOOL,  # bWatchSubtree
        DWORD,  # dwNotifyFilter
        ctypes.POINTER(DWORD),  # lpBytesReturned
        ctypes.POINTER(OVERLAPPED),  # lpOverlapped
        LPVOID,  # FileIOCompletionRoutine # lpCompletionRoutine
        DWORD,  # ReadDirectoryNotifyInformationClass
    )

CreateFileW = kernel32.CreateFileW
CreateFileW.restype = HANDLE
CreateFileW.errcheck = _errcheck_handle
CreateFileW.argtypes = (
    LPCWSTR,  # lpFileName
    DWORD,  # dwDesiredAccess
    DWORD,  # dwShareMode
    LPVOID,  # lpSecurityAttributes
    DWORD,  # dwCreationDisposition
    DWORD,  # dwFlagsAndAttributes
    HANDLE,  # hTemplateFile
)

CloseHandle = kernel32.CloseHandle
CloseHandle.restype = BOOL
CloseHandle.argtypes = (HANDLE,)  # hObject

CancelIoEx = kernel32.CancelIoEx
CancelIoEx.restype = BOOL
CancelIoEx.errcheck = _errcheck_bool
CancelIoEx.argtypes = (
    HANDLE,  # hObject
    ctypes.POINTER(OVERLAPPED),  # lpOverlapped
)

CreateEvent = kernel32.CreateEventW
CreateEvent.restype = HANDLE
CreateEvent.errcheck = _errcheck_handle
CreateEvent.argtypes = (
    LPVOID,  # lpEventAttributes
    BOOL,  # bManualReset
    BOOL,  # bInitialState
    LPCWSTR,  # lpName
)

SetEvent = kernel32.SetEvent
SetEvent.restype = BOOL
SetEvent.errcheck = _errcheck_bool
SetEvent.argtypes = (HANDLE,)  # hEvent

WaitForSingleObjectEx = kernel32.WaitForSingleObjectEx
WaitForSingleObjectEx.restype = DWORD
WaitForSingleObjectEx.errcheck = _errcheck_dword
WaitForSingleObjectEx.argtypes = (
    HANDLE,  # hObject
    DWORD,  # dwMilliseconds
    BOOL,  # bAlertable
)

CreateIoCompletionPort = kernel32.CreateIoCompletionPort
CreateIoCompletionPort.restype = HANDLE
CreateIoCompletionPort.errcheck = _errcheck_handle
CreateIoCompletionPort.argtypes = (
    HANDLE,  # FileHandle
    HANDLE,  # ExistingCompletionPort
    LPVOID,  # CompletionKey
    DWORD,  # NumberOfConcurrentThreads
)

GetQueuedCompletionStatus = kernel32.GetQueuedCompletionStatus
GetQueuedCompletionStatus.restype = BOOL
GetQueuedCompletionStatus.errcheck = _errcheck_bool
GetQueuedCompletionStatus.argtypes = (
    HANDLE,  # CompletionPort
    LPVOID,  # lpNumberOfBytesTransferred
    LPVOID,  # lpCompletionKey
    ctypes.POINTER(OVERLAPPED),  # lpOverlapped
    DWORD,  # dwMilliseconds
)

PostQueuedCompletionStatus = kernel32.PostQueuedCompletionStatus
PostQueuedCompletionStatus.restype = BOOL
PostQueuedCompletionStatus.errcheck = _errcheck_bool
PostQueuedCompletionStatus.argtypes = (
    HANDLE,  # CompletionPort
    DWORD,  # lpNumberOfBytesTransferred
    DWORD,  # lpCompletionKey
    ctypes.POINTER(OVERLAPPED),  # lpOverlapped
)


GetFinalPathNameByHandleW = kernel32.GetFinalPathNameByHandleW
GetFinalPathNameByHandleW.restype = DWORD
GetFinalPathNameByHandleW.errcheck = _errcheck_final_path_length
GetFinalPathNameByHandleW.argtypes = (
    HANDLE,  # hFile
    LPWSTR,  # lpszFilePath
    DWORD,  # cchFilePath
    DWORD,  # DWORD
)


class FileNotifyInformation(ctypes.Structure):
    _fields_ = (
        ("NextEntryOffset", DWORD),
        ("Action", DWORD),
        ("FileNameLength", DWORD),
        ("FileName", (ctypes.c_char * 1)),
    )


LPFNI = ctypes.POINTER(FileNotifyInformation)


class FileNotifyExtendedInformation(ctypes.Structure):
    """Corresponds to FILE_NOTIFY_EXTENDED_INFORMATION in winnt.h.

    Supported in Windows 10, version 1709+ and Windows Server 2016+.
    https://learn.microsoft.com/en-us/windows/win32/api/winnt/ns-winnt-file_notify_extended_information
    """

    _fields_ = (
        ("NextEntryOffset", DWORD),
        ("Action", DWORD),
        ("CreationTime", ctypes.c_int64),
        ("LastModificationTime", ctypes.c_int64),
        ("LastChangeTime", ctypes.c_int64),
        ("LastAccessTime", ctypes.c_int64),
        ("AllocatedLength", ctypes.c_int64),
        ("FileSize", ctypes.c_int64),
        ("FileAttributes", DWORD),
        ("ReparsePointTag", DWORD),
        ("FileId", ctypes.c_int64),
        ("ParentFileId", ctypes.c_int64),
        ("FileNameLength", DWORD),
        ("FileName", (ctypes.c_char * 1)),
    )


LPFNEI = ctypes.POINTER(FileNotifyExtendedInformation)


# We don't need to recalculate these flags every time a call is made to
# the win32 API functions.
WATCHDOG_FILE_FLAGS = FILE_FLAG_BACKUP_SEMANTICS
WATCHDOG_FILE_SHARE_FLAGS = reduce(
    lambda x, y: x | y,
    [
        FILE_SHARE_READ,
        FILE_SHARE_WRITE,
        FILE_SHARE_DELETE,
    ],
)
# Every dwNotifyFilter bit ReadDirectoryChangesW documents. Validation accepts
# any non-empty subset, so a narrower mask can drop flags the default includes.
_FILE_NOTIFY_CHANGE_ALL = (
    FILE_NOTIFY_CHANGE_FILE_NAME
    | FILE_NOTIFY_CHANGE_DIR_NAME
    | FILE_NOTIFY_CHANGE_ATTRIBUTES
    | FILE_NOTIFY_CHANGE_SIZE
    | FILE_NOTIFY_CHANGE_LAST_WRITE
    | FILE_NOTIFY_CHANGE_LAST_ACCESS
    | FILE_NOTIFY_CHANGE_CREATION
    | FILE_NOTIFY_CHANGE_SECURITY
)
# Default dwNotifyFilter. Includes last-access time: on NTFS an access-time
# update can be reported for a read, which floods a watcher that only cares
# about content and name changes. Pass a narrower mask as ``notify_filter``.
WATCHDOG_FILE_NOTIFY_FLAGS = _FILE_NOTIFY_CHANGE_ALL


def _require_notify_filter(notify_filter: int) -> int:
    """Return ``notify_filter`` when it is a usable ``dwNotifyFilter`` mask.

    ``bool`` is rejected because it subclasses ``int``: ``True`` would
    otherwise select ``FILE_NOTIFY_CHANGE_FILE_NAME`` alone.
    """
    if isinstance(notify_filter, bool) or not isinstance(notify_filter, int):
        error = f"notify_filter must be an int bitmask of FILE_NOTIFY_CHANGE_* flags, got {notify_filter!r}"
        raise TypeError(error)
    if notify_filter <= 0 or notify_filter & ~_FILE_NOTIFY_CHANGE_ALL:
        error = f"notify_filter must be a non-empty combination of FILE_NOTIFY_CHANGE_* flags, got {notify_filter:#x}"
        raise ValueError(error)
    return notify_filter


# ReadDirectoryChangesW buffer length.
# To handle cases with lot of changes, this seems the highest safest value we can use.
# Note: it will fail with ERROR_INVALID_PARAMETER when it is greater than 64 KB and
#       the application is monitoring a directory over the network.
#       This is due to a packet size limitation with the underlying file sharing protocols.
#       https://docs.microsoft.com/en-us/windows/win32/api/winbase/nf-winbase-readdirectorychangesw#remarks
BUFFER_SIZE = 64000

# Buffer length for path-related stuff.
# Introduced to keep the old behavior when we bumped BUFFER_SIZE from 2048 to 64000 in v1.0.0.
PATH_BUFFER_SIZE = 2048


# Precompiled little-endian header layouts matching FileNotifyInformation (12 bytes)
# and FileNotifyExtendedInformation (84 bytes) for offset-based O(N) buffer parsing
# without repeated suffix slicing.
_FNI_HEADER = struct.Struct("<III")
_FNEI_HEADER = struct.Struct("<IIqqqqqqIIqqI")


def _parse_event_buffer(read_buffer: bytes) -> list[tuple[int, str]]:
    """Parse a buffer of ``FILE_NOTIFY_INFORMATION`` structures.

    :param read_buffer:
        The raw byte buffer returned by ``ReadDirectoryChangesW``.
    :returns:
        A list of ``(action, filename)`` tuples.
    """
    n_bytes = len(read_buffer)
    offset = 0
    results: list[tuple[int, str]] = []
    while offset < n_bytes:
        num_to_skip, action, filename_length = _FNI_HEADER.unpack_from(read_buffer, offset)
        name_start = offset + _FNI_HEADER.size
        # ReadDirectoryChangesW writes UTF-16LE without a byte-order mark, so the
        # "utf-16" codec would eat a leading U+FEFF and let a leading U+FFFE flip
        # the byte order of the rest of the name.
        filename = read_buffer[name_start : name_start + filename_length].decode("utf-16-le")
        results.append((action, filename))
        if num_to_skip <= 0:
            break
        offset += num_to_skip
    return results


def _parse_extended_event_buffer(read_buffer: bytes) -> list[WinAPINativeEvent]:
    """Parse a buffer of ``FILE_NOTIFY_EXTENDED_INFORMATION`` structures.

    Returns :class:`WinAPINativeEvent` instances directly so additional extended
    fields can be added without breaking positional tuple unpacking.

    ``FileAttributes`` is populated by ``ReadDirectoryChangesExW`` (Windows 10
    version 1709+ / Windows Server 2019+ on NTFS). When ``FileAttributes`` is
    ``0``, ``is_directory`` is left as ``None`` so callers fall back to
    ``os.path.isdir()``.

    :param read_buffer:
        The raw byte buffer returned by ``ReadDirectoryChangesExW``.
    :returns:
        A list of :class:`WinAPINativeEvent` instances.
    """
    n_bytes = len(read_buffer)
    offset = 0
    results: list[WinAPINativeEvent] = []
    while offset < n_bytes:
        (
            num_to_skip,
            action,
            _creation_time,
            last_modification_time,
            last_change_time,
            _last_access_time,
            _allocated_length,
            _file_size,
            file_attributes,
            _reparse_point_tag,
            _file_id,
            _parent_file_id,
            filename_length,
        ) = _FNEI_HEADER.unpack_from(read_buffer, offset)
        name_start = offset + _FNEI_HEADER.size
        filename = read_buffer[name_start : name_start + filename_length].decode("utf-16-le")
        is_attrib = action == FILE_ACTION_MODIFIED and last_change_time > last_modification_time
        # ReadDirectoryChangesExW (Windows 10 1709+ / Server 2019+ on NTFS) sets
        # at least one attribute bit for real files/directories. A zero FileAttributes
        # value indicates unavailable metadata (e.g. synthetic records or drivers that
        # leave attributes unset), so keep is_directory=None to trigger os.path.isdir() fallback.
        is_directory = bool(file_attributes & FILE_ATTRIBUTE_DIRECTORY) if file_attributes else None
        results.append(WinAPINativeEvent(action, filename, is_attrib=is_attrib, is_directory=is_directory))
        if num_to_skip <= 0:
            break
        offset += num_to_skip
    return results


def _get_final_path_name(handle: HANDLE) -> str:
    """Return the NT device path for ``handle`` via ``GetFinalPathNameByHandleW``.

    Uses ``VOLUME_NAME_NT`` so both the initial baseline and later error-path
    checks stay in the same canonical namespace regardless of relative paths,
    drive-letter mappings, or casing.

    :param handle:
        An open Win32 directory handle.
    :returns:
        The NT device path string (e.g. ``\\Device\\HarddiskVolume3\\...``).
    """
    buf_size = PATH_BUFFER_SIZE
    while True:
        buff = ctypes.create_unicode_buffer(buf_size)
        length = GetFinalPathNameByHandleW(handle, buff, buf_size, VOLUME_NAME_NT)
        if length < buf_size:
            return buff.value
        # Buffer was too small (or path grew between calls); retry with exact size + NUL.
        buf_size = length + 1


def _is_observed_path_deleted(handle: HANDLE, path: str) -> bool:
    """Return ``True`` if the directory referred to by ``handle`` was deleted or moved.

    ``path`` must be the initial NT device path returned by
    :func:`_get_final_path_name` when ``handle`` was opened (``VOLUME_NAME_NT``).
    Comparing two ``VOLUME_NAME_NT`` paths avoids the Win32-vs-NT namespace mismatch
    (#1154) and detects hard deletions, renames, Recycle Bin moves, and atomic
    directory replacements without sleeping or polling.

    OS errors other than ``ERROR_FILE_NOT_FOUND`` / ``ERROR_PATH_NOT_FOUND`` (for
    example SMB/network disconnects) return ``False`` so the caller re-raises the
    underlying error instead of emitting a false ``DirDeletedEvent``.
    """
    # Comparison of observed path and actual path, returned by
    # GetFinalPathNameByHandleW. If directory moved to the trash bin, or
    # deleted, actual path will not be equal to observed path.
    try:
        actual_path = _get_final_path_name(handle)
    except OSError as e:
        # Only treat explicit missing-path errors as deletion; network/SMB errors
        # (e.g. ERROR_NETNAME_DELETED) must return False so the real OSError propagates.
        # TODO: Also handle STATUS_DELETE_PENDING (e.g. via FileStandardInfo.DeletePending):
        # concurrent root deletion can fail ReadDirectoryChangesExW with WinError 5
        # (ERROR_ACCESS_DENIED) before GetFinalPathNameByHandleW reports missing path
        # (seen intermittently in tests/test_emitter.py::test_delete_self on Windows 3.14t).
        return getattr(e, "winerror", None) in (ERROR_FILE_NOT_FOUND, ERROR_PATH_NOT_FOUND)
    # Any path inequality (including moves to $Recycle.Bin, renames, or atomic
    # directory replacements) means the handle no longer points at the watched path.
    return actual_path != path


def _generate_observed_path_deleted_event(*, extended: bool = False) -> bytes:
    """Create a synthetic event notifying that the observed directory was deleted.

    :param extended:
        Whether to format the synthetic event as a
        ``FILE_NOTIFY_EXTENDED_INFORMATION`` structure (``True``) or a legacy
        ``FILE_NOTIFY_INFORMATION`` structure (``False``).
    :returns:
        A byte buffer containing the synthetic deleted-self event record.
    """
    path_bytes = ".".encode("utf-16-le")
    byte_len = len(path_bytes)
    buff = ctypes.create_string_buffer(PATH_BUFFER_SIZE)
    offset: int
    if extended:
        header = FileNotifyExtendedInformation(
            0,
            FILE_ACTION_DELETED_SELF,
            0,
            0,
            0,
            0,
            0,
            0,
            0,
            0,
            0,
            0,
            byte_len,
            b"",
        )
        offset = FileNotifyExtendedInformation.FileName.offset
        ctypes.memmove(buff, ctypes.addressof(header), offset)
    else:
        header_fni = FileNotifyInformation(0, FILE_ACTION_DELETED_SELF, byte_len, b"")
        offset = FileNotifyInformation.FileName.offset
        ctypes.memmove(buff, ctypes.addressof(header_fni), offset)
    ctypes.memmove(ctypes.addressof(buff) + offset, path_bytes, byte_len)
    total_size = offset + byte_len
    return buff.raw[:total_size]


def _generate_overflow_event(*, extended: bool = False) -> bytes:
    """Create a synthetic event notifying that the read buffer overflowed.

    :param extended:
        Whether to format the synthetic event as a
        ``FILE_NOTIFY_EXTENDED_INFORMATION`` structure (``True``) or a legacy
        ``FILE_NOTIFY_INFORMATION`` structure (``False``).
    :returns:
        A byte buffer containing the synthetic overflow event record.
    """
    path_bytes = ".".encode("utf-16-le")
    byte_len = len(path_bytes)
    buff = ctypes.create_string_buffer(PATH_BUFFER_SIZE)
    offset: int
    if extended:
        header = FileNotifyExtendedInformation(
            0,
            FILE_ACTION_OVERFLOW,
            0,
            0,
            0,
            0,
            0,
            0,
            0,
            0,
            0,
            0,
            byte_len,
            b"",
        )
        offset = FileNotifyExtendedInformation.FileName.offset
        ctypes.memmove(buff, ctypes.addressof(header), offset)
    else:
        header_fni = FileNotifyInformation(0, FILE_ACTION_OVERFLOW, byte_len, b"")
        offset = FileNotifyInformation.FileName.offset
        ctypes.memmove(buff, ctypes.addressof(header_fni), offset)
    ctypes.memmove(ctypes.addressof(buff) + offset, path_bytes, byte_len)
    total_size = offset + byte_len
    return buff.raw[:total_size]


def _get_directory_handle(path: str) -> HANDLE:
    """Returns a Windows handle to the specified directory path."""
    return CreateFileW(
        path,
        FILE_LIST_DIRECTORY,
        WATCHDOG_FILE_SHARE_FLAGS,
        None,
        OPEN_EXISTING,
        WATCHDOG_FILE_FLAGS,
        None,
    )


def _cancel_handle_io(handle: HANDLE) -> None:
    try:
        CancelIoEx(handle, None)
    except OSError as e:
        if e.winerror == ERROR_ELEMENT_NOT_FOUND:  # type: ignore[attr-defined]
            # Happens when the directory has been deleted, ignore.
            return
        raise


def _close_directory_handle(handle: HANDLE) -> None:
    with contextlib.suppress(OSError):
        CloseHandle(handle)


@dataclass(slots=True, unsafe_hash=True)
class WinAPINativeEvent:
    """Represents a native event emitted by the Windows directory change API.

    :param action: The native Windows action flag (e.g. ``FILE_ACTION_MODIFIED``).
    :param src_path: The relative source path of the affected file or directory.
    :param is_attrib: Indicates whether the event is an attribute/metadata change
                      rather than a content modification.
    :param is_directory: Whether the affected path is a directory, populated from
                         ``FILE_NOTIFY_EXTENDED_INFORMATION.FileAttributes`` when
                         available (Windows 10 1709+ / Server 2019+ on NTFS),
                         or ``None`` when unknown.
    """

    action: int
    src_path: str
    is_attrib: bool = False
    is_directory: bool | None = None

    @property
    def is_added(self) -> bool:
        return self.action == FILE_ACTION_ADDED

    @property
    def is_removed(self) -> bool:
        return self.action == FILE_ACTION_REMOVED

    @property
    def is_modified(self) -> bool:
        return self.action == FILE_ACTION_MODIFIED and not self.is_attrib

    @property
    def is_renamed_old(self) -> bool:
        return self.action == FILE_ACTION_RENAMED_OLD_NAME

    @property
    def is_renamed_new(self) -> bool:
        return self.action == FILE_ACTION_RENAMED_NEW_NAME

    @property
    def is_removed_self(self) -> bool:
        return self.action == FILE_ACTION_REMOVED_SELF

    @property
    def is_overflow(self) -> bool:
        return self.action == FILE_ACTION_OVERFLOW


def _drop_case_only_rename_deletions(events: list[WinAPINativeEvent]) -> list[WinAPINativeEvent]:
    """Drop the spurious deletion reported ahead of a case-only rename.

    Renaming ``file`` to ``FILE`` makes ReadDirectoryChangesW report a
    ``FILE_ACTION_REMOVED`` for the old name on top of the usual
    ``FILE_ACTION_RENAMED_OLD_NAME``/``FILE_ACTION_RENAMED_NEW_NAME`` pair, so such a
    rename would surface as a deletion followed by a move. A rename that also changes
    the name reports the pair alone, hence the deletion is dropped only when the very
    next record renames that same path: nothing can rename a genuinely deleted path.
    """
    return [
        event
        for index, event in enumerate(events)
        if not (
            event.is_removed
            and index + 1 < len(events)
            and events[index + 1].is_renamed_old
            and events[index + 1].src_path == event.src_path
        )
    ]


class DirectoryChangeReader:
    """Uses ReadDirectoryChangesW() or ReadDirectoryChangesExW() to detect file system changes.  A separate
    thread is used to make that call in order to reduce the time window
    in that events may be lost.  The processing of data received from
    ReadDirectoryChangesW() is queued and processed by another thread.

    :param path:
        Directory to watch.
    :param recursive:
        ``True`` to watch subdirectories.
    :param notify_filter:
        ``dwNotifyFilter`` bitmask of ``FILE_NOTIFY_CHANGE_*`` flags. Defaults
        to :data:`WATCHDOG_FILE_NOTIFY_FLAGS`.
    :type notify_filter:
        ``int``
    """

    def __init__(self, path: str, *, recursive: bool, notify_filter: int = WATCHDOG_FILE_NOTIFY_FLAGS) -> None:
        self._path = path
        self._recursive = recursive
        self._notify_filter = _require_notify_filter(notify_filter)
        self._reader_thread: threading.Thread | None = None
        self._handle: HANDLE | None = None
        self._observed_nt_path: str | None = None
        self._should_stop = False
        # SimpleQueue avoids unnecessary task tracking and condition-variable overhead
        # for this unbounded producer-consumer queue.
        self._buf_queue: queue.SimpleQueue[tuple[bytes, bool]] = queue.SimpleQueue()
        self._lock = threading.Lock()
        self._extended = ReadDirectoryChangesExW is not None

    def _run_inner(self, handle: HANDLE, event_buffer: ctypes.Array[ctypes.c_char], nbytes: DWORD) -> None:
        # This runs in its own thread and it makes a single call to
        # ReadDirectoryChangesExW() (if supported) or ReadDirectoryChangesW().
        # This blocks until at least some events are available (or there is an error).
        # We will re-use the _event_buffer and so we copy the data into a second buffer
        # (double-buffering technique) and queue it for another thread to process.
        # This reduces the time window in which we could miss events.
        notify_filter = self._notify_filter
        try:
            if self._extended and ReadDirectoryChangesExW is not None:
                try:
                    ReadDirectoryChangesExW(
                        handle,
                        ctypes.byref(event_buffer),
                        len(event_buffer),
                        self._recursive,
                        notify_filter,
                        ctypes.byref(nbytes),
                        None,
                        None,
                        READ_DIRECTORY_NOTIFY_EXTENDED_INFORMATION,
                    )
                except OSError as e:
                    # Remote network shares (SMB/CIFS) or non-NTFS volumes may not support
                    # extended directory notifications and return ERROR_INVALID_FUNCTION (1)
                    # or ERROR_NOT_SUPPORTED (50). Fall back to ReadDirectoryChangesW.
                    # Ref: https://learn.microsoft.com/windows/win32/api/winbase/nf-winbase-readdirectorychangesw#return-value
                    if getattr(e, "winerror", None) in (ERROR_INVALID_FUNCTION, ERROR_NOT_SUPPORTED):
                        self._extended = False
                        ReadDirectoryChangesW(
                            handle,
                            ctypes.byref(event_buffer),
                            len(event_buffer),
                            self._recursive,
                            notify_filter,
                            ctypes.byref(nbytes),
                            None,
                            None,
                        )
                    else:
                        raise
            else:
                ReadDirectoryChangesW(
                    handle,
                    ctypes.byref(event_buffer),
                    len(event_buffer),
                    self._recursive,
                    notify_filter,
                    ctypes.byref(nbytes),
                    None,
                    None,
                )
            # ReadDirectoryChangesW() can succeed while reporting zero bytes
            # returned: this signals that its buffer overflowed and some file
            # system events were lost, not that nothing happened.
            buf = (
                _generate_overflow_event(extended=self._extended)
                if nbytes.value == 0
                else event_buffer.raw[: nbytes.value]
            )
        except OSError as e:
            winerror = getattr(e, "winerror", None)
            if winerror == ERROR_OPERATION_ABORTED:
                # Normal I/O cancellation triggered by stop() via CancelIoEx.
                return
            if winerror == 0 and self._should_stop:
                # CancelIoEx during stop() can cause ReadDirectoryChangesW to fail
                # with GetLastError() == 0; only suppress it while stopping.
                return
            observed_path = self._observed_nt_path
            if observed_path is not None and _is_observed_path_deleted(handle, observed_path):
                # Handle the case when the root path is deleted
                with self._lock:
                    # Additional calls to ReadDirectoryChangesW() will fail so stop.
                    self._should_stop = True
                # Create synthetic event for deletion
                buf = _generate_observed_path_deleted_event(extended=self._extended)
            else:
                raise
        self._buf_queue.put((buf, self._extended))

    def _run(self) -> None:
        with self._lock:
            assert self._handle is None
            handle = self._handle = _get_directory_handle(self._path)
        try:
            # Capture the initial NT device path in the same VOLUME_NAME_NT namespace
            # used by _is_observed_path_deleted() so later comparisons match (#1154).
            self._observed_nt_path = _get_final_path_name(handle)
        except OSError:
            # If the underlying filesystem driver does not support GetFinalPathNameByHandleW,
            # leave _observed_nt_path unset so read errors propagate rather than faking deletion.
            self._observed_nt_path = None
        # To improve performance and reduce the window in which events can be
        # missed, we re-use these for each call to _run_inner().
        event_buffer = ctypes.create_string_buffer(BUFFER_SIZE)
        nbytes = DWORD()
        self._buf_queue.put((b"", self._extended))  # indicates that this thread has started
        try:
            while not self._should_stop:
                self._run_inner(handle, event_buffer, nbytes)
        finally:
            # Note that a HANDLE value can be re-used by the OS once we close
            # it.  So we need to be careful not to hang on to the value after
            # we close it.
            with self._lock:
                self._handle = None
            _close_directory_handle(handle)

    def start(self) -> None:
        with self._lock:
            assert self._reader_thread is None
            if self._should_stop:
                return  # stop already called, do not start
            self._reader_thread = threading.Thread(target=self._run, daemon=True)
        self._reader_thread.start()
        # Wait for empty bytes object, indicating reader thread has started.
        # This reduces the time window between this method returning and the
        # actual ReadDirectoryChangesW() call, which reduces the time that
        # events could be missed.
        _ = self._buf_queue.get(timeout=2)

    def stop(self) -> None:
        with self._lock:
            if self._should_stop:
                return  # already stopping
            self._should_stop = True
            reader_thread = self._reader_thread
            if reader_thread is None:
                return  # never started
            self._reader_thread = None
        # Re-issue CancelIoEx until the reader exits so a stop() landing
        # between _run()'s while-check and ReadDirectoryChangesW() cannot
        # miss cancelling the newly issued read and deadlock join().
        while reader_thread.is_alive():
            with self._lock:
                if self._handle is not None:
                    # Note that we don't close the handle here but let the reader
                    # thread do that.  The _should_stop flag will tell it to exit the
                    # _run loop, cleanup and exit.  Since it might be blocked inside
                    # ReadDirectoryChangesW, we call CancelIoEx to wake it. This
                    # cancel call is done while holding self._lock so that the run
                    # thread cannot race with us and close the handle before we
                    # make this call.
                    _cancel_handle_io(self._handle)
            reader_thread.join(timeout=0.05)

    def get_events(self, timeout: Seconds) -> list[WinAPINativeEvent]:
        events: list[WinAPINativeEvent] = []
        # Collect for ``timeout`` from the first buffer: waiting a full ``timeout``
        # after each buffer never returns while the watched tree keeps changing.
        # Starting the clock at the first buffer, not at the call, keeps buffers
        # that arrive together (such as the two halves of a case-only rename) in
        # the same batch.
        deadline: float | None = None
        while True:
            wait = timeout if deadline is None else max(deadline - time.monotonic(), 0)
            try:
                buf, is_extended = self._buf_queue.get(timeout=wait)
            except queue.Empty:
                break
            if deadline is None:
                deadline = time.monotonic() + timeout
            if not buf:
                continue
            if is_extended:
                events.extend(_parse_extended_event_buffer(buf))
            else:
                for action, src_path in _parse_event_buffer(buf):
                    events.append(WinAPINativeEvent(action, src_path, is_attrib=False, is_directory=None))
        return _drop_case_only_rename_deletions(events)
