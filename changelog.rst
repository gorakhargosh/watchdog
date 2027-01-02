.. :changelog:

Changelog
---------

7.1.2-dev
~~~~~~~~~

202x-xx-xx • `full history <https://github.com/gorakhargosh/watchdog/compare/v7.1.1...HEAD>`__

**Other Changes**

- [ci] Build ``manylinux_2_17_riscv64`` and ``musllinux_1_1_riscv64`` pure-Python wheels in the distribution builder workflow. (`#1574 <https://github.com/gorakhargosh/watchdog/pull/1574>`__, thanks to @luhenry)
- [ci] Build ``musllinux_1_1_*`` pure-Python wheels (``x86_64``, ``aarch64``, ``i686``, ``ppc64le``, ``s390x``, ``armv7l``) in the distribution builder workflow. (`#1517 <https://github.com/gorakhargosh/watchdog/pull/1517>`__, thanks to @dianatofficial)
- [core] The ``ShellCommandTrick`` command is now parsed with ``shlex`` and executed without a shell (``shell=False``) by default, preventing shell injection through file names. As a consequence, shell operators (``;``, ``&&``, ``|``, ``>``, ``$(...)``) used in the command are no longer interpreted. On Windows, paths substituted into the command are quoted so that file names containing spaces arrive as a single argument. When no command is set, events are printed directly instead of spawning an ``echo`` subprocess. Passing an explicit ``shell_executable`` keeps the previous behaviour of interpreting the command in that shell. (`#1181 <https://github.com/gorakhargosh/watchdog/issues/1181>`__, `#1163 <https://github.com/gorakhargosh/watchdog/issues/1163>`__, thanks to @Skeletor-Pirate)
- [core] ``generate_sub_moved_events()`` no longer corrupts the source paths of the synthetic moved events when the destination directory is given with a trailing separator (``oldfile.txt`` instead of ``old/file.txt``), and no longer doubles the separator when only the source directory has one. (`#1598 <https://github.com/gorakhargosh/watchdog/pull/1598>`__, thanks to @rafixbo)
- [inotify] Scheduling the same path more than once with different ``event_filter`` or ``follow_symlink`` values no longer narrows the events of the earlier watch: masks are merged with ``IN_MASK_ADD``. (`#1503 <https://github.com/gorakhargosh/watchdog/issues/1503>`__, thanks to @rahul05ranjan)
- [polling] Emit ``FileDeletedEvent`` for the watched file when a file watch's parent directory is removed or replaced by a file (instead of emitting ``DirDeletedEvent`` for the parent directory, which the file watch filters out). Avoid emitting a duplicate deletion if the file was already removed in an earlier poll. Also stop directory watches cleanly with ``DirDeletedEvent`` when the watched directory is replaced by a file (and raise ``NotADirectoryError`` in ``on_thread_start()`` if the watch root is not a directory so ``RestartPolicy`` retries cleanly). (`#1506 <https://github.com/gorakhargosh/watchdog/issues/1506>`__, thanks to @gaminbhoot)
- [fsevents] Snapshot the canonical watch path (``self._absolute_watch_path``) when ``suppress_history=True`` so symlinked watch roots match FSEvents' canonical paths during history suppression. (`#1571 <https://github.com/gorakhargosh/watchdog/pull/1571>`__, thanks to @gaminbhoot)
- [fsevents] Emit ``EventsLostEvent`` (with a warning log) when macOS FSEvents reports dropped events or a required rescan (``MustScanSubDirs``, ``UserDropped``, ``KernelDropped``, or ``EventIdsWrapped``), matching ``InotifyObserver`` and ``WindowsApiObserver``. (`#124 <https://github.com/gorakhargosh/watchdog/issues/124>`__, thanks to @prateek-dagar)
- [fsevents] Report direct child directory creation, deletion and moves out of a non-recursive watch. Events for entries deeper in the watched tree remain filtered. (`#1491 <https://github.com/gorakhargosh/watchdog/issues/1491>`__, thanks to @FFspiky)
- [inotify] A watch whose ``event_filter`` names ``FileAttribEvent`` or ``DirAttribEvent`` delivers those events again — the two classes had no kernel-mask mapping, so an attribute change such as ``chmod`` delivered nothing while filtered on — and a filter naming ``DirModifiedEvent`` no longer misses a deleted directory (``IN_DELETE`` joined its mask). (`#1502 <https://github.com/gorakhargosh/watchdog/issues/1502>`__, thanks to @rahul05ranjan)
- [inotify] A recursive watch of the current directory (``"."``) reports events in its subdirectories again. Since 7.1.1 they were dropped, and each subdirectory logged "Path ... is not under watched root". (`#1516 <https://github.com/gorakhargosh/watchdog/pull/1516>`__, thanks to @phatstraws)
- [inotify] Preserve recursive watches when a watched directory is moved into a newly created parent, including when a queued delete event races with recreation at the destination. (`#1526 <https://github.com/gorakhargosh/watchdog/issues/1526>`__, thanks to @alexruperez and @upfufpuf)
- [inotify] Internal refactoring of ``InotifyEmitter`` and ``InotifyWatchGroup``: the watch tree is now a separate ``WatchTree`` class, ``InotifyFullEmitter`` overrides event-building methods instead of passing ``full_events``, and ``_select_event_type()`` moved to ``watchdog.events``. The ``full_events`` keyword argument of ``InotifyEmitter.queue_events()`` and ``build_and_queue_event()`` was removed. (`#1477 <https://github.com/gorakhargosh/watchdog/pull/1477>`__, thanks to @rhaularj)
- [inotify] Deliver deletion events for files and directories moved out of a non-recursive watch when the matching deletion event is in ``event_filter``. (`#1515 <https://github.com/gorakhargosh/watchdog/pull/1515>`__, thanks to @wissaaamm)
- [inotify] Reconcile recursive watches in place after an inotify queue overflow, instead of removing every watch and adding it again. Removing a watch queued an ``IN_IGNORED`` event, so on a tree with more directories than ``fs.inotify.max_queued_events`` allows, a single overflow led to another, forever. (`#1428 <https://github.com/gorakhargosh/watchdog/pull/1428>`__, thanks to @CMircea)
- [inotify] Raise ``PermissionError`` when ``inotify_add_watch()`` fails with ``EACCES`` instead of registering an invalid ``wd=-1`` watch, so watching an unreadable root fails and recursive watches skip unreadable subdirectories without spurious duplicate-callback warnings.
- [inotify] A watch scheduled on a symlinked directory now reports entries created in the target directory, so a recursive watch discovers new subdirectories, even when ``follow_symlink`` is ``False``. The explicitly scheduled root is always followed; symlinks inside the watched tree still honour ``follow_symlink``, and event paths keep the symlink prefix. (`#353 <https://github.com/gorakhargosh/watchdog/issues/353>`__, thanks to @vinod-codes)
- [inotify] Propagate fatal ``InotifyFD`` reader and dispatcher thread errors to registered ``InotifyEmitter`` instances via ``on_error()`` so emitters exit cleanly and report failures through ``on_exception()`` and ``BaseObserver.exceptions`` instead of hanging. (`#1578 <https://github.com/gorakhargosh/watchdog/pull/1578>`__, thanks to @prateek-dagar)
- [inotify] Replace ``DelayedQueue(0.5)`` in ``InotifyMoveEventGrouper`` with ``MovePairer`` (``watchdog.utils.move_pairer``) using O(1) in-place pairing and a ``0.02s`` default grace period (configurable via ``InotifyMoveEventGrouper.delay``), significantly reducing move-out latency and peak memory. (`#1611 <https://github.com/gorakhargosh/watchdog/pull/1611>`__, `#649 <https://github.com/gorakhargosh/watchdog/issues/649>`__, thanks to @prateek-dagar)
- [kqueue] Emit all matching events when kqueue coalesces multiple non-rename vnode flags (e.g. ``NOTE_ATTRIB``, ``NOTE_WRITE``, ``NOTE_DELETE``) into a single kevent, instead of stopping after the first flag. (`#1572 <https://github.com/gorakhargosh/watchdog/pull/1572>`__, thanks to @gaminbhoot)
- [observers] Add opt-in automatic emitter revival via ``RestartPolicy`` (``BaseObserver(..., restart_policy=...)`` and runtime ``observer.restart_policy``), ``EmitterState.RECOVERING``, and ``BaseObserver.on_emitter_revived()`` with exponential backoff and ``EventsLostEvent`` emission on restart. (`#648 <https://github.com/gorakhargosh/watchdog/issues/648>`__, `#334 <https://github.com/gorakhargosh/watchdog/issues/334>`__, thanks to @prateek-dagar)
- [observers] Add ``BaseObserver.emitter_states``, ``BaseObserver.is_healthy()``, and ``EmitterState`` in ``watchdog.utils.supervisor`` so callers can inspect per-watch emitter health instead of relying solely on ``observer.is_alive()``. (`#1580 <https://github.com/gorakhargosh/watchdog/pull/1580>`__, thanks to @prateek-dagar)
- [observers] Add ``drain`` and ``drain_timeout`` options to ``BaseObserver.stop()`` (with ``drain_completed`` status), record unhandled emitter exceptions on ``EventEmitter.exception``, and ensure unexpected dispatcher exits tear down active emitters cleanly. (`#876 <https://github.com/gorakhargosh/watchdog/issues/876>`__, `#857 <https://github.com/gorakhargosh/watchdog/issues/857>`__, thanks to @prateek-dagar)
- [observers] Add ``EventEmitter.flush()`` synchronization barrier with native implementations for ``FSEventsEmitter`` (via ``FSEventStreamFlushSync``) and ``KqueueEmitter``. (`#1511 <https://github.com/gorakhargosh/watchdog/pull/1511>`__, thanks to @prateek-dagar)
- [observers] Allow ``Observer.schedule(None, path)`` to register a watch without an initial handler; use :meth:`watchdog.observers.api.BaseObserver.add_handler_for_watch` to attach handlers afterward. (`#1039 <https://github.com/gorakhargosh/watchdog/issues/1039>`__, thanks to @Prosperibe12)
- [observers] Implement ``InotifyEmitter.flush()`` and ``WindowsApiEmitter.flush()``, and add reusable ``FlushWakePipe``, ``wake_queued_flushes()``, and ``wait_for_flush()`` helpers in ``watchdog.utils.flush``. (`#1524 <https://github.com/gorakhargosh/watchdog/pull/1524>`__, thanks to @prateek-dagar)
- [observers] Add ``emit_existing`` option to ``BaseObserver.schedule()`` to emit synthetic ``DirCreatedEvent`` and ``FileCreatedEvent`` instances (``is_synthetic=True``) for pre-existing entries on startup, reconciled against concurrent live events via ``EventEmitter.flush()`` (and snapshot locking on ``PollingEmitter``). (`#1010 <https://github.com/gorakhargosh/watchdog/issues/1010>`__, thanks to @prateek-dagar)
- [observers] Keep delivering matching events when ``schedule()`` receives an iterator as its ``event_filter``. (`#1587 <https://github.com/gorakhargosh/watchdog/pull/1587>`__, thanks to @lux-liang)
- [observers] Log a warning and keep existing watches active when ``Observer.start()`` is called on an already running observer. (`#1513 <https://github.com/gorakhargosh/watchdog/pull/1513>`__, thanks to @wissaaamm)
- [observers] Report event handler exceptions through the overridable ``FileSystemEventHandler.on_exception()`` hook (logging by default) and continue dispatching events while ensuring queued entries are marked done. (`#793 <https://github.com/gorakhargosh/watchdog/issues/793>`__, thanks to @Aschenbath)
- [observers] Route unhandled emitter thread exceptions onto the dispatcher thread via ``BaseObserver.on_emitter_error()`` and ``FileSystemEventHandler.on_exception()`` with ``ExceptionSource`` and ``is_recoverable_error()`` classification in ``watchdog.utils.errors``, and expose recorded errors via ``BaseObserver.exceptions``. (`#481 <https://github.com/gorakhargosh/watchdog/issues/481>`__, `#334 <https://github.com/gorakhargosh/watchdog/issues/334>`__, `#259 <https://github.com/gorakhargosh/watchdog/issues/259>`__, thanks to @prateek-dagar)
- [snapshot] ``DirectorySnapshotDiff`` now compares matching entries once and avoids building path sets for standard snapshots, reducing CPU and memory use when polling mostly unchanged directories. (`#1573 <https://github.com/gorakhargosh/watchdog/pull/1573>`__, thanks to @taogezhizun)
- [snapshot] A symlink loop pointing back at an ancestor no longer replays the tree at every alias level: ``DirectorySnapshot.walk()`` keeps only the directories it is currently walking and never re-enters one of them, sibling symlinks are walked once per path so a snapshot never depends on ``scandir`` order, and directories on filesystems that report no inode fall back to their real path instead of all sharing one identity. (`#1507 <https://github.com/gorakhargosh/watchdog/issues/1507>`__, thanks to @rahul05ranjan)
- [snapshot] ``DirectorySnapshotDiff`` pairs the deleted and created paths of a shared inode one to one, so renaming several hard links at once (for instance by renaming their directory) no longer reports two moves to the same destination; inode number ``0`` is no longer paired as a move. (`#1530 <https://github.com/gorakhargosh/watchdog/pull/1530>`__, thanks to @marco8154)
- [snapshot] Compare modification times at nanosecond precision when available so polling does not miss submicrosecond changes to files of the same size, including after a rename. (`#1585 <https://github.com/gorakhargosh/watchdog/pull/1585>`__, thanks to @34823)
- [snapshot] ``DirectorySnapshotDiff`` no longer requires ``st_size`` from custom ``stat`` functions. (`#1596 <https://github.com/gorakhargosh/watchdog/pull/1596>`__, thanks to @ryanchou1994)
- [utils] Extract ``WatchTree`` and ``DirNode`` from ``watchdog.observers.inotify`` into ``watchdog.utils.watch_tree`` as a generic descriptor-indexed tree for reuse across observer backends (e.g. ``kqueue`` and future ``fanotify`` support). (`#1501 <https://github.com/gorakhargosh/watchdog/pull/1501>`__, thanks to @prateek-dagar)
- [watchmedo] ``watchmedo tricks`` no longer fails with a ``TypeError`` when a trick is listed in ``tricks.yaml`` without any option (``- mypackage.tricks.MyTrick:``). (`#1610 <https://github.com/gorakhargosh/watchdog/pull/1610>`__, thanks to @ryanchou1994)
- [windows] Re-enable ``pypy-3.11`` and ``pypy-3.12`` on Windows CI and fix the underlying shutdown races (including a ``CancelIoEx`` stop deadlock). (`#974 <https://github.com/gorakhargosh/watchdog/issues/974>`__, thanks to @prateek-dagar)
- [windows] Optimize ``DirectoryChangeReader`` hot-path performance by replacing repeated buffer slicing in ``_parse_event_buffer()`` and ``_parse_extended_event_buffer()`` with offset-based ``struct.unpack_from()`` parsing, adding ``slots=True`` to ``WinAPINativeEvent``, and switching ``_buf_queue`` to ``queue.SimpleQueue``. (`#1521 <https://github.com/gorakhargosh/watchdog/pull/1521>`__, thanks to @prateek-dagar)
- [windows] Fix ``_is_observed_path_deleted()`` by comparing ``GetFinalPathNameByHandleW(..., VOLUME_NAME_NT)`` against the handle's initial NT path (fixing the Win32-vs-NT mismatch and zero-return ``errcheck``) so non-deletion errors (including common SMB disconnects) are no longer treated as root deletion, and ignore ``WinError(0)`` during shutdown. (`#1154 <https://github.com/gorakhargosh/watchdog/issues/1154>`__, thanks to @prateek-dagar)
- [windows] Use ``FileAttributes`` from ``ReadDirectoryChangesExW`` (Windows 10 1709+ / Server 2019+ on NTFS) to populate ``WinAPINativeEvent.is_directory``, emitting ``DirDeletedEvent`` for deleted directories and avoiding per-event ``os.path.isdir()`` syscalls, with automatic fallback to ``os.path.isdir()`` / ``FileDeletedEvent`` under legacy ``ReadDirectoryChangesW``. (`#92 <https://github.com/gorakhargosh/watchdog/issues/92>`__, `#1153 <https://github.com/gorakhargosh/watchdog/issues/1153>`__, thanks to @prateek-dagar)

7.1.1
~~~~~

2026-11-20 • `full history <https://github.com/gorakhargosh/watchdog/compare/v7.1.0...v7.1.1>`__

**Other Changes**

- [core] Allow pattern matching to evaluate relative paths against the watched root directory, supporting intuitive non-recursive patterns (e.g. ``*.json``, ``logs/*.log``) under ``full_match()``. (`#1430 <https://github.com/gorakhargosh/watchdog/issues/1430>`__ Thanks to @prateek-dagar)
- [core] ``RegexMatchingEventHandler`` now accepts a single string for ``ignore_regexes``, as it already does for ``regexes``, instead of compiling each character as a separate regex. (`#1419 <https://github.com/gorakhargosh/watchdog/pull/1419>`__, thanks to @arieleven)
- [observers] Fix race condition between ``Observer.start()`` and ``Observer.schedule()``, and release observer lock during event handler dispatch to prevent blocking concurrent ``schedule()`` and ``unschedule()`` calls. (`#1044 <https://github.com/gorakhargosh/watchdog/issues/1044>`__, thanks to @prateek-dagar)
- [fsevents] Fix compiler warnings in the C extension. (`#1411 <https://github.com/gorakhargosh/watchdog/issues/1411>`__, thanks to @BoboTiG)
- [inotify] A recursive watch that hits the inotify watch or instance limit (``ENOSPC``, ``EMFILE``) on a subdirectory raises ``OSError`` from ``start()`` and ``schedule()`` again, as in 6.0.0, instead of silently watching part of the tree. A subdirectory created later that cannot be watched is logged as a warning. (`#1454 <https://github.com/gorakhargosh/watchdog/issues/1454>`__, thanks to @Kernel-Hunter)
- [inotify] Defer allocating an observer's inotify instance and reader thread until its first scheduled watch. Empty observers no longer consume inotify instances; resource-limit errors are raised by ``schedule()`` rather than construction. (`#1432 <https://github.com/gorakhargosh/watchdog/issues/1432>`__, thanks to @kushaldave002)
- [inotify] Do not log an error when ``InotifyEmitter.queue_events()`` is invoked while the emitter is inactive. (`#1462 <https://github.com/gorakhargosh/watchdog/issues/1462>`__, thanks to @prateek-dagar)
- [inotify] Events read before a kernel queue overflow are delivered instead of discarded, ahead of the ``EventsLostEvent``. (`#1440 <https://github.com/gorakhargosh/watchdog/issues/1440>`__, thanks to @KurathSec and @fstrasz)
- [inotify] Properly format the duplicate-callback ``RuntimeWarning`` message. (`#1435 <https://github.com/gorakhargosh/watchdog/issues/1435>`__, thanks to @BoboTiG)
- [inotify] Refactor watch tracking from flat string path dictionaries to a hierarchical directory tree (``DirNode``), making recursive subtree moves atomic operations with cycle detection and ancestor placeholder pruning. (`#1459 <https://github.com/gorakhargosh/watchdog/pull/1459>`__, thanks to @prateek-dagar)
- [inotify] Report lost events: after a kernel queue overflow, each watch gets an ``EventsLostEvent`` for its directory or file, dispatched to the new ``FileSystemEventHandler.on_events_lost()`` once the watches are repaired. Pattern and regex handlers (and so tricks) receive it only through ``on_events_lost()``. (`#1440 <https://github.com/gorakhargosh/watchdog/issues/1440>`__, thanks to @fstrasz)
- [inotify] Stop watching directories moved out of a watched tree and emit synthetic deletion/moved events for their subdirectories. (`#354 <https://github.com/gorakhargosh/watchdog/issues/354>`__, thanks to @prateek-dagar)
- [kqueue] Queue each event once per kqueue wakeup. A move reported the parent ``DirModifiedEvent`` twice, and a write reported ``FileModifiedEvent`` twice. (`#1442 <https://github.com/gorakhargosh/watchdog/issues/1442>`__, thanks to @karolyi)
- [kqueue] Register the kevents when the emitter is created, not on the emitter thread's first ``kqueue.control()`` call. Deletes, renames and attribute changes made in between were lost, every time on free-threaded Python. (`#1445 <https://github.com/gorakhargosh/watchdog/pull/1445>`__, thanks to @karolyi)
- [kqueue] Stop the emitter with a ``DirDeletedEvent`` when the watched directory is removed or moved, instead of letting its thread die with ``FileNotFoundError``. The kevents read in the same batch are still reported. (`#1436 <https://github.com/gorakhargosh/watchdog/issues/1436>`__, thanks to @karolyi)
- [windows] A ``ReadDirectoryChangesW`` or ``ReadDirectoryChangesExW`` buffer overflow is now signalled instead of being silently dropped as zero events. (`#1019 <https://github.com/gorakhargosh/watchdog/issues/1019>`__, thanks to @MohammedAlkindi)
- [windows] Deliver events while the watched tree keeps changing: ``DirectoryChangeReader.get_events()`` now returns within its timeout instead of waiting until no buffer has arrived for a full timeout. (`#1469 <https://github.com/gorakhargosh/watchdog/issues/1469>`__, thanks to @zzoraemon043)
- [windows] Make the ``DirectoryChangeReader`` thread a daemon so an unstopped observer does not block interpreter exit. (`#1470 <https://github.com/gorakhargosh/watchdog/issues/1470>`__, thanks to @devskad)
- [windows] Report lost events: when the ``ReadDirectoryChangesW`` buffer of a watch overflows, the watch gets an ``EventsLostEvent``, dispatched to ``FileSystemEventHandler.on_events_lost()``, as on inotify. (`#1440 <https://github.com/gorakhargosh/watchdog/issues/1440>`__, thanks to @fstrasz)
- [windows] ``WindowsApiObserver``, ``WindowsApiEmitter``, and ``DirectoryChangeReader`` accept a ``notify_filter`` bitmask, the ``dwNotifyFilter`` passed to ``ReadDirectoryChangesW`` and ``ReadDirectoryChangesExW``. The default is still ``WATCHDOG_FILE_NOTIFY_FLAGS``, including ``FILE_NOTIFY_CHANGE_LAST_ACCESS``. Mask that flag out (``WATCHDOG_FILE_NOTIFY_FLAGS & ~FILE_NOTIFY_CHANGE_LAST_ACCESS``) when access-time updates are not useful. (`#1447 <https://github.com/gorakhargosh/watchdog/issues/1447>`__, thanks to @gero-robert)
- [dirsnapshot] Avoid duplicate create or delete events when a renamed file has another hard link in the watched directory. (`#1425 <https://github.com/gorakhargosh/watchdog/issues/1425>`__, thanks to @parijat1222q)
- [dirsnapshot] Capture Linux birth times while taking a snapshot so deleted paths retain their historical identity during move detection. (`#1429 <https://github.com/gorakhargosh/watchdog/issues/1429>`__,  thanks to @FFspiky)
- [dirsnapshot] Detect replacements at the same path when an inode is reused but the entry type or available birth time changes, instead of missing the replacement or reporting it as a modification. (`#1464 <https://github.com/gorakhargosh/watchdog/pull/1464>`__, thanks to @anticipate218)
- [dirsnapshot] Fix false move detection on inode recycling by verifying file type, birth time, and nanosecond stat invariants. (`#992 <https://github.com/gorakhargosh/watchdog/issues/992>`__, `#303 <https://github.com/gorakhargosh/watchdog/issues/303>`__ Thanks to @prateek-dagar)
- [watchmedo] Without ``--command``, ``shell-command`` printed every event as "<type> <object> from <src> to" with an empty destination. It now prints the destination for moved events only. (`#1448 <https://github.com/gorakhargosh/watchdog/pull/1448>`__, thanks to @Kernel-Hunter)
- [watchmedo] ``AutoRestartTrick.stop()`` now waits for an in-flight restart and joins the ``ProcessWatcher`` it actually stopped, so a restart racing with the stop can no longer leave a watcher thread and its subprocess running. (`#1291 <https://github.com/gorakhargosh/watchdog/issues/1291>`__, thanks to @Skeletor-Pirate)
- [ci] Run the test suite in FreeBSD 14 (kqueue, also on free-threaded 3.13t) and FreeBSD 15 (inotify) VMs on pull requests. (`#1445 <https://github.com/gorakhargosh/watchdog/pull/1445>`__, thanks to @karolyi)

7.1.0
~~~~~

2026-11-04 • `full history <https://github.com/gorakhargosh/watchdog/compare/v7.0.0...v7.1.0>`__

**Other Changes**

- [fsevents] Fix building the extension on PyPy 3.12 by updating the bundled ``pythoncapi_compat.h``. (`#1397 <https://github.com/gorakhargosh/watchdog/issues/1397>`__)
- [inotify] Create the inotify instance lazily so observer and polling imports succeed when the inotify instance limit is reached. (`#1389 <https://github.com/gorakhargosh/watchdog/issues/1389>`__)
- [inotify] Reconcile recursively watched directories renamed before their source watch was registered, and simulate existing descendants so their initial changes are reported. (`#1383 <https://github.com/gorakhargosh/watchdog/pull/1383>`__)
- [inotify] Reconcile recursive watches after the kernel reports an inotify queue overflow so subsequent filesystem changes are observed. (`#654 <https://github.com/gorakhargosh/watchdog/pull/654>`__)
- [inotify] Watch directories moved into a recursively watched directory from outside of it, so that changes inside them are reported. (`#1094 <https://github.com/gorakhargosh/watchdog/issues/1094>`__)
- [inotify] Fix the inotify thread dying with a ``KeyError`` when a directory tree is copied or extracted into a recursively watched directory, which stopped all inotify observers in the process. (`#1388 <https://github.com/gorakhargosh/watchdog/pull/1388>`__)
- [observers] Align ``BaseObserver`` with ``BaseThread`` by using ``on_thread_start()`` instead of overriding ``start()``. (`#286 <https://github.com/gorakhargosh/watchdog/issues/286>`__)
- [watchmedo] Fix ``watchmedo generate-tricks-yaml`` output so that ``watchmedo tricks`` can load it: trick options are now nested under the trick name instead of under unsupported ``args``/``kwargs`` keys. (`#1403 <https://github.com/gorakhargosh/watchdog/pull/1403>`__)

- Thanks to our beloved contributors: @BoboTiG, @prateek-dagar, @monosans, @taltal-beep, @Aschenbath, @yangfan-yf-yf, @alexruperez, @PDGGK, @Skeletor-Pirate

7.0.0
~~~~~

2026-10-31 • `full history <https://github.com/gorakhargosh/watchdog/compare/v6.0.0...v7.0.0>`__

**Breaking Changes**

- Drop support for Python 3.9 and 3.10.
- [core] Changed pattern matching mechanism from using ``path.match()`` to ``path.full_match()``. Users must update patterns to glob-like syntax: e.g., `*.py` to `**/*.py`. (`#1101 <https://github.com/gorakhargosh/watchdog/pull/1101>`__)
- [core] Added ``FileAttribEvent`` and ``DirAttribEvent`` for file and directory metadata modifications (such as permissions or timestamps), separate from content modifications. These events no longer trigger ``on_modified()``; implement ``on_attrib()`` to handle them. On Windows 10 (1709+) and Windows Server 2016+, ``ReadDirectoryChangesExW`` is used to differentiate attribute modifications, with fallback to ``ReadDirectoryChangesW`` on older versions or unsupported file shares. (`#260 <https://github.com/gorakhargosh/watchdog/issues/260>`__)
- [watchmedo] Changed the default ``--patterns`` value from ``"*"`` to ``"**"``, so the default matches absolute paths at any depth under the ``full_match()`` semantics introduced by #1101, and updated the CLI help text and docs to the ``**/`` glob syntax. (`#1212 <https://github.com/gorakhargosh/watchdog/issues/1212>`__)

**Other Changes**

- Add support for Python 3.15 (`#1226 <https://github.com/gorakhargosh/watchdog/issues/1226>`__)
- [core] Add context manager support to ``Observer`` class. The observer can now be used with a ``with`` statement for automatic start/stop management. (`#1090 <https://github.com/gorakhargosh/watchdog/pull/1149>`__)
- [core] Add support for the ``follow_symlink`` keyword argument to ``ObservedWatch``. (`#1086 <https://github.com/gorakhargosh/watchdog/pull/1086>`__)
- [core] Added the ``ignore_policy`` argument to ``PatternMatchingEventHandler`` and ``RegexMatchingEventHandler`` to configure multi-path event filtering (moves/renames). ``PatternMatchingEventHandler`` is now strict by default, aligning with ``RegexMatchingEventHandler``. (`#412 <https://github.com/gorakhargosh/watchdog/issues/412>`__, `#423 <https://github.com/gorakhargosh/watchdog/issues/423>`__)
- [core] Added the ``watchdog.utils.Seconds`` type alias and used it for the time-duration parameters (``timeout``, ``polling_interval``, ``kill_after``, ...) instead of documenting the unit in each docstring. Duration parameters previously hinted as ``int`` now accept ``float``.
- [core] Adjust ``Observer.schedule()`` ``path`` type annotation to reflect the ``pathlib.Path`` support. (`#1096 <https://github.com/gorakhargosh/watchdog/pull/1096>`__)
- [core] Allow scheduling watches on individual files in ``Observer.schedule()``. (`#1034 <https://github.com/gorakhargosh/watchdog/issues/1034>`__)
- [core] Call ``task_done()`` for the stop sentinel in ``dispatch_events()`` to prevent ``join()`` from hanging. (`#1159 <https://github.com/gorakhargosh/watchdog/pull/1159>`__)
- [core] ``case_sensitive=False`` matching now really ignores case on Python ``<`` 3.13. The ``PurePath.full_match()`` fallback compiled its regex without ``re.IGNORECASE``, so only the patterns were lower-cased and a path such as ``FOO.PY`` never matched ``**/*.py``. (`#1263 <https://github.com/gorakhargosh/watchdog/pull/1263>`__)
- [core] ``dispatch_events()`` no longer re-adds a watch that ``unschedule()`` removed, which leaked one ``_handlers`` entry per watch that had an event in flight. (`#1261 <https://github.com/gorakhargosh/watchdog/pull/1261>`__)
- [core] Do not retain an event handler when ``Observer.schedule()`` fails to create or start its emitter.
- [core] ``EventEmitter`` and ``EventDispatcher`` reject a bool ``timeout``. ``bool`` subclasses ``int``, so ``timeout=True`` was stored and treated as ``1.0`` seconds. (`#1287 <https://github.com/gorakhargosh/watchdog/pull/1287>`__)
- [core] Fixed ``generate_sub_moved_events()`` corrupting paths when the directory name appears multiple times in the path. (`#1158 <https://github.com/gorakhargosh/watchdog/pull/1158>`__)
- [core] ``ObservedWatch`` equality now includes ``follow_symlink``, so scheduling a path a second time with a different ``follow_symlink`` value no longer collapses onto the first watch and silently drops the request. (`#1262 <https://github.com/gorakhargosh/watchdog/pull/1262>`__)
- [core] ``RegexMatchingEventHandler`` no longer matches its regexes against an empty destination path for events that are not moves. Since events became dataclasses, ``hasattr(event, "dest_path")`` is always true, so a regex matching the empty string (e.g. ``^(?!.*\.pyc$).*$``) let every event through, and such an ignore regex dropped every event. ``PatternMatchingEventHandler`` had the same check.
- [core] ``remove_handler_for_watch()`` no longer re-adds a watch that ``unschedule()`` removed, which leaked one empty ``_handlers`` entry per call. (`#1285 <https://github.com/gorakhargosh/watchdog/pull/1285>`__)
- [core] Add ``win_arm64`` to the list of platform-specific wheels published to PyPI. (`#1137 <https://github.com/gorakhargosh/watchdog/issues/1137>`__)
- [core] Add ``manylinux_2_17`` to the list of platform-specific wheels published to PyPI. (`#1125 <https://github.com/gorakhargosh/watchdog/issues/1125>`__)
- [inotify] Add support for the ``follow_symlink`` keyword argument. (`#1086 <https://github.com/gorakhargosh/watchdog/pull/1086>`__)
- [inotify] Do not suppress registration errors for the requested root path. A missing root now raises ``FileNotFoundError`` from ``observer.start()``, or from ``observer.schedule()`` when already running. Recursive descendant failures remain tolerated. (`#1157 <https://github.com/gorakhargosh/watchdog/issues/1157>`__)
- [inotify] Keep watching newly created subdirectories when recursive watches filter out creation events. (`#990 <https://github.com/gorakhargosh/watchdog/issues/990>`__)
- [inotify] Reduce number of created inotify instance. (`#1099 <https://github.com/gorakhargosh/watchdog/pull/1099>`__)
- [inotify] Snapshot the watch group before the blocking read in ``InotifyEmitter.queue_events()`` so stopping the emitter cannot raise ``AttributeError`` on a cleared ``self._inotify``.
- [fsevents] Added the ``latency`` keyword argument to ``FSEventsEmitter`` and ``FSEventsObserver`` (defaulting to ``watchdog.observers.fsevents.DEFAULT_FSEVENTS_LATENCY``), exposing the FSEvents stream latency previously hard-coded at 10 ms. Raising it coalesces duplicate events. (`#835 <https://github.com/gorakhargosh/watchdog/issues/835>`__)
- [fsevents] Add support for the ``follow_symlink`` keyword argument. (`#1086 <https://github.com/gorakhargosh/watchdog/pull/1086>`__)
- [fsevents] Support free-threading and give each emitter its own stream and run loop to prevent shutdown leaks. (`#1140 <https://github.com/gorakhargosh/watchdog/issues/1140>`__)
- [fsevents] Use multi-phase initialization (PEP 489). (`#1108 <https://github.com/gorakhargosh/watchdog/issues/1108>`__)
- [windows] A rename whose ``RENAMED_OLD`` and ``RENAMED_NEW`` records arrive in different ``get_events()`` batches no longer emits a move event with an empty ``src_path``. (`#1286 <https://github.com/gorakhargosh/watchdog/pull/1286>`__)
- [windows] Changing only the case of a name no longer emits a deletion event on top of the move event. (`#752 <https://github.com/gorakhargosh/watchdog/issues/752>`__)
- [windows] Event file names are decoded as UTF-16LE, so a name starting with U+FEFF or U+FFFE no longer reports the wrong path. (`#1228 <https://github.com/gorakhargosh/watchdog/pull/1228>`__)
- [windows] Fixed an unsynchronized access to ``WindowsApiEmitter._reader``: ``queue_events()`` now
  reads it under the same lock used by ``on_thread_stop()``. (`#1170 <https://github.com/gorakhargosh/watchdog/issues/1170>`__)
- [windows] Use double-buffering for ``read_directory_changes`` to avoid missed events under high load. (`#1152 <https://github.com/gorakhargosh/watchdog/pull/1152>`__)
- [polling] A transient ``OSError`` while polling, such as a network share that is briefly unreachable, no longer emits a ``DirDeletedEvent`` for the watched directory and stops the emitter. The error is logged and the next poll tries again, so changes made in the meantime are still reported. Only ``FileNotFoundError`` and ``NotADirectoryError`` are still treated as a deletion. (`#1065 <https://github.com/gorakhargosh/watchdog/issues/1065>`__)
- [polling] Detect permission, ownership, and file attribute modifications in ``DirectorySnapshotDiff`` and emit ``FileAttribEvent`` and ``DirAttribEvent`` in ``PollingObserver``. (`#881 <https://github.com/gorakhargosh/watchdog/issues/881>`__)
- [bsd] Do not let a ``PermissionError`` raised while registering a kevent kill the emitter thread. (`#1115 <https://github.com/gorakhargosh/watchdog/issues/1115>`__)
- [freebsd] Supports ``inotify`` on FreeBSD 15+. (`#1147 <https://github.com/gorakhargosh/watchdog/pull/1147>`__)
- [utils] Deduplicate consecutive ``None`` items in ``SkipRepeatsQueue``. (`#1348 <https://github.com/gorakhargosh/watchdog/pull/1348>`__)
- [utils] Deprecated the ``debounce_interval_seconds`` argument and attribute of ``EventDebouncer`` and ``AutoRestartTrick`` in favour of ``debounce_interval``, and the ``DelayedQueue.delay_sec`` attribute in favour of ``delay``. The old names still work but emit a ``DeprecationWarning``.
- [utils] ``DirectorySnapshotDiff(ignore_device=True)`` now detects moved files and directories when the device ID changes between snapshots.
- [utils] Fix ``EventDebouncer`` starvation on high frequency events and ensure pending events are delivered upon stop. (`#998 <https://github.com/gorakhargosh/watchdog/pull/998>`__)
- [utils] Fixed ``DirectorySnapshotDiff`` reporting a newly created symlink as a move of its target (and a removed symlink as a move onto its target), so ``PollingObserver`` now emits a create/delete event to match the native observers. (`#1176 <https://github.com/gorakhargosh/watchdog/pull/1176>`__)
- [utils] Fixed ``repr(EmptyDirectorySnapshot)``, before that it was throwing an ``AttributeError: 'EmptyDirectorySnapshot' object has no attribute '_stat_info'``.
- [utils] Implemented ``len(DirectorySnapshotDiff)`` to return the total number of changes.
- [utils] Make ``SkipRepeatsQueue.put()`` and ``put_nowait()`` reject duplicate items after ``shutdown()`` on Python 3.13+.
- [utils] Serialize ``SkipRepeatsQueue`` producers to prevent consecutive duplicates, respecting blocking and timeout limits while acquiring the producer lock. (`#1338 <https://github.com/gorakhargosh/watchdog/pull/1338>`__)
- [utils] Use a monotonic clock for ``DelayedQueue`` delays so system clock adjustments do not stall or prematurely release events. (`#1296 <https://github.com/gorakhargosh/watchdog/pull/1296>`__)
- [tricks] Allow configuring ``shell_executable`` and ``cwd`` for ``ShellCommandTrick`` and ``watchmedo shell-command``. (`#921 <https://github.com/gorakhargosh/watchdog/issues/921>`__)
- [watchmedo] Support running watchmedo via ``python -m watchdog``. (`#1162 <https://github.com/gorakhargosh/watchdog/pull/1162>`__)
- [watchmedo] The ``AutoRestartTrick`` stop signal is now actually delivered on Windows. The subprocess is started in its own process group and signalled with ``CTRL_BREAK_EVENT``, so it can run cleanup handlers and its descendants are no longer orphaned on every restart. (`#1221 <https://github.com/gorakhargosh/watchdog/issues/1221>`__)
- [watchmedo] ``AutoRestartTrick``'s ``--signal SIGBREAK`` now routes through ``CTRL_BREAK_EVENT`` on Windows too, instead of falling back to the hard kill that skips the child's cleanup handlers. (`#1221 <https://github.com/gorakhargosh/watchdog/issues/1221>`__)
- [watchmedo] Show file system events by default in ``watchmedo log``. (`#913 <https://github.com/gorakhargosh/watchdog/issues/913>`__)
- [tests] Remove the ``eventlet`` tests and test dependency.
- [docs] Document that ``BaseThread`` always runs as a daemon thread, instead of inheriting ``daemon`` from the creating thread as the inherited ``threading.Thread`` documentation states. (`#1117 <https://github.com/gorakhargosh/watchdog/issues/1117>`__)
- [docs] ``FileSystemEvent`` no longer claims to be immutable; its fields stay writable and the hash is derived from them, so mutating an event held in a dict or set strands it there. (`#1240 <https://github.com/gorakhargosh/watchdog/issues/1240>`__)
- [docs] Note that ``FileClosedEvent``, ``FileClosedNoWriteEvent`` and ``FileOpenedEvent``, and their ``on_closed()``, ``on_closed_no_write()`` and ``on_opened()`` handlers, are emitted only by ``InotifyObserver`` on Linux. (`#1235 <https://github.com/gorakhargosh/watchdog/pull/1235>`__)

- Thanks to our beloved contributors: @BoboTiG, @Corentin-pro, @Liam-DeVoe, @kirkhansen, @JoachimCoenen, @HaoZeke, @LincolnPuzey, @adicohen1005, @zastrowm, @ngoldbaum, @QWERTIOX, @cclauss, @blitztide, @nascheme, @Prosperibe12, @bysiber, @abra-code, @toroleapinc, @maxtaran2010, @gorakhargosh, @Sanjays2402, @prateek-dagar, @BortnikMaxim, @MohammedAlkindi, @Skeletor-Pirate, @btschwertfeger, @zain-asif-dev, @subikshajegadish, @FanWu-ai, @ryanchou1994, @Rosuav, @TobiasRzepka, @GreatBahram, @arindamsikder, @apoorvdarshan, @kokotatan, @Om-singhaI, @amprew, @Pitchfork-and-Torch, @Dev-iL, @CLCK0622, @Enesuygurs, @galafis, @vaibhav8a, @ivg, @newchannelid432-code, @Aschenbath, @Joelbit-io, @Alex0AI

6.0.0
~~~~~

2024-11-01 • `full history <https://github.com/gorakhargosh/watchdog/compare/v5.0.3...v6.0.0>`__

- Pin test dependencies.
- [docs] Add typing info to quick start. (`#1082 <https://github.com/gorakhargosh/watchdog/pull/1082>`__)
- [inotify] Use of ``select.poll()`` instead of deprecated ``select.select()``, if available. (`#1078 <https://github.com/gorakhargosh/watchdog/pull/1078>`__)
- [inotify] Fix reading inotify file descriptor after closing it. (`#1081 <https://github.com/gorakhargosh/watchdog/pull/1081>`__)
- [utils] The ``stop_signal`` keyword-argument type of the ``AutoRestartTrick`` class can now be either a ``signal.Signals`` or an ``int``.
- [utils] Added the ``__repr__()`` method to the ``Trick`` class.
- [utils] Removed the unused ``echo_class()`` function from the ``echo`` module.
- [utils] Removed the unused ``echo_instancemethod()`` function from the ``echo`` module.
- [utils] Removed the unused ``echo_module()`` function from the ``echo`` module.
- [utils] Removed the unused ``is_class_private_name()`` function from the ``echo`` module.
- [utils] Removed the unused ``is_classmethod()`` function from the ``echo`` module.
- [utils] Removed the unused ``ic_method(met()`` function from the ``echo`` module.
- [utils] Removed the unused ``method_name()`` function from the ``echo`` module.
- [utils] Removed the unused ``name()`` function from the ``echo`` module.
- [watchmedo] Fixed Mypy issues.
- [watchmedo] Added the ``__repr__()`` method to the ``HelpFormatter`` class.
- [watchmedo] Removed the ``--trace`` CLI argument from the ``watchmedo log`` command, useless since events are logged by default at the ``LoggerTrick`` class level.
- [windows] Fixed Mypy issues.
- Thanks to our beloved contributors: @BoboTiG, @g-pichler, @ethan-vanderheijden, @nhairs

5.0.3
~~~~~

2024-09-27 • `full history <https://github.com/gorakhargosh/watchdog/compare/v5.0.2...v5.0.3>`__

- [inotify] Improve cleaning up ``Inotify`` threads, and add ``eventlet`` test cases (`#1070 <https://github.com/gorakhargosh/watchdog/pull/1070>`__)
- Thanks to our beloved contributors: @BoboTiG, @ethan-vanderheijden

5.0.2
~~~~~

2024-09-03 • `full history <https://github.com/gorakhargosh/watchdog/compare/v5.0.1...v5.0.2>`__

- Enable OS specific Mypy checks (`#1064 <https://github.com/gorakhargosh/watchdog/pull/1064>`__)
- [watchmedo] Fix ``tricks`` argument type of ``schedule_tricks()`` (`#1063 <https://github.com/gorakhargosh/watchdog/pull/1063>`__)
- Thanks to our beloved contributors: @gnought, @BoboTiG

5.0.1
~~~~~

2024-09-02 • `full history <https://github.com/gorakhargosh/watchdog/compare/v5.0.0...v5.0.1>`__

- [kqueue] Fix ``TypeError: kqueue.control() only accepts positional parameters``  (`#1062 <https://github.com/gorakhargosh/watchdog/pull/1062>`__)
- Thanks to our beloved contributors: @apoirier, @BoboTiG

5.0.0
~~~~~

2024-08-26 • `full history <https://github.com/gorakhargosh/watchdog/compare/v4.0.2...v5.0.0>`__

**Breaking Changes**

- Drop support for Python 3.8 (`#1055 <https://github.com/gorakhargosh/watchdog/pull/1055>`__)
- [core] Enforced usage of proper keyword-arguments (`#1057 <https://github.com/gorakhargosh/watchdog/pull/1057>`__)
- [core] Renamed the ``BaseObserverSubclassCallable`` class to ``ObserverType`` (`#1055 <https://github.com/gorakhargosh/watchdog/pull/1055>`__)
- [inotify] Renamed the ``inotify_event_struct`` class to ``InotifyEventStruct`` (`#1055 <https://github.com/gorakhargosh/watchdog/pull/1055>`__)
- [inotify] Renamed the ``UnsupportedLibc`` exception to ``UnsupportedLibcError`` (`#1057 <https://github.com/gorakhargosh/watchdog/pull/1057>`__)
- [inotify] Removed the ``InotifyConstants.IN_CLOSE`` constant (`#1046 <https://github.com/gorakhargosh/watchdog/pull/1046>`__)
- [watchmedo] Renamed the ``LogLevelException`` exception to ``LogLevelError`` (`#1057 <https://github.com/gorakhargosh/watchdog/pull/1057>`__)
- [watchmedo] Renamed the ``WatchdogShutdown`` exception to ``WatchdogShutdownError`` (`#1057 <https://github.com/gorakhargosh/watchdog/pull/1057>`__)
- [windows] Renamed the ``FILE_NOTIFY_INFORMATION`` class to ``FileNotifyInformation`` (`#1055 <https://github.com/gorakhargosh/watchdog/pull/1055>`__)
- [windows] Removed the unused ``WATCHDOG_TRAVERSE_MOVED_DIR_DELAY`` constant (`#1057 <https://github.com/gorakhargosh/watchdog/pull/1057>`__)

**Other Changes**

- [core] Enable ``disallow_untyped_calls`` Mypy rule (`#1055 <https://github.com/gorakhargosh/watchdog/pull/1055>`__)
- [core] Enable ``disallow_untyped_defs`` Mypy rule (`#1060 <https://github.com/gorakhargosh/watchdog/pull/1060>`__)
- [core] Improve typing references for events (`#1040 <https://github.com/gorakhargosh/watchdog/issues/1040>`__)
- [inotify] Add support for ``IN_CLOSE_NOWRITE`` events. A ``FileClosedNoWriteEvent`` event will be fired, and its ``on_closed_no_write()`` dispatcher has been introduced (`#1046 <https://github.com/gorakhargosh/watchdog/pull/1046>`__)
- Thanks to our beloved contributors: @BoboTiG

4.0.2
~~~~~

2024-08-11 • `full history <https://github.com/gorakhargosh/watchdog/compare/v4.0.1...v4.0.2>`__

- Add support for Python 3.13 (`#1052 <https://github.com/gorakhargosh/watchdog/pull/1052>`__)
- [core] Run ``ruff``, apply several fixes (`#1033 <https://github.com/gorakhargosh/watchdog/pull/1033>`__)
- [core] Remove execution rights from ``events.py``
- [documentation] Update ``PatternMatchingEventHandler`` docstrings (`#1048 <https://github.com/gorakhargosh/watchdog/pull/1048>`__)
- [documentation] Simplify the quickstart example (`#1047 <https://github.com/gorakhargosh/watchdog/pull/1047>`__)
- [fsevents] Add missing ``event_filter`` keyword-argument to ``FSEventsObserver.schedule()`` (`#1049 <https://github.com/gorakhargosh/watchdog/pull/1049>`__)
- [utils] Fix a possible race condition in ``AutoRestartTrick`` (`#1002 <https://github.com/gorakhargosh/watchdog/pull/1002>`__)
- [watchmedo] Remove execution rights from ``watchmedo.py``
- Thanks to our beloved contributors: @BoboTiG, @nbelakovski, @ivg

4.0.1
~~~~~

2024-05-23 • `full history <https://github.com/gorakhargosh/watchdog/compare/v4.0.0...v4.0.1>`__

- [inotify] Fix missing ``event_filter`` for the full emitter (`#1032 <https://github.com/gorakhargosh/watchdog/pull/1032>`__)
- Thanks to our beloved contributors: @mraspaud, @BoboTiG

4.0.0
~~~~~

2024-02-06 • `full history <https://github.com/gorakhargosh/watchdog/compare/v3.0.0...v4.0.0>`__

- Drop support for Python 3.7.
- Add support for Python 3.12.
- [snapshot] Add typing to ``dirsnapshot`` (`#1012 <https://github.com/gorakhargosh/watchdog/pull/1012>`__)
- [snapshot] Added ``DirectorySnapshotDiff.ContextManager`` (`#1011 <https://github.com/gorakhargosh/watchdog/pull/1011>`__)
- [events] ``FileSystemEvent``, and subclasses, are now ``dataclass``es, and their ``repr()`` has changed
- [windows] ``WinAPINativeEvent`` is now a ``dataclass``, and its ``repr()`` has changed
- [events] Log ``FileOpenedEvent``, and ``FileClosedEvent``, events in ``LoggingEventHandler``
- [tests] Improve ``FileSystemEvent`` coverage
- [watchmedo] Log all events in ``LoggerTrick``
- [windows] The ``observers.read_directory_changes.WATCHDOG_TRAVERSE_MOVED_DIR_DELAY`` hack was removed. The constant will be kept to prevent breaking other software.
- Thanks to our beloved contributors: @BoboTiG, @msabramo

3.0.0
~~~~~

2023-03-20 • `full history <https://github.com/gorakhargosh/watchdog/compare/v2.3.1...v3.0.0>`__

- Drop support for Python 3.6.
- ``watchdog`` is now PEP 561 compatible, and tested with ``mypy``
- Fix missing ``>`` in ``FileSystemEvent.__repr__()``  (`#980 <https://github.com/gorakhargosh/watchdog/pull/980>`__)
- [ci] Lots of improvements
- [inotify] Return from ``InotifyEmitter.queue_events()`` if not launched when thread is inactive (`#963 <https://github.com/gorakhargosh/watchdog/pull/963>`__)
- [tests] Stability improvements
- [utils] Remove handling of ``threading.Event.isSet`` spelling (`#962 <https://github.com/gorakhargosh/watchdog/pull/962>`__)
- [watchmedo] Fixed tricks YAML generation (`#965 <https://github.com/gorakhargosh/watchdog/pull/965>`__)
- Thanks to our beloved contributors: @kurtmckee, @altendky, @agroszer, @BoboTiG

2.3.1
~~~~~

2023-02-28 • `full history <https://github.com/gorakhargosh/watchdog/compare/v2.3.0...v2.3.1>`__

- Run ``black`` on the entire source code
- Bundle the ``requirements-tests.txt`` file in the source distribution (`#939 <https://github.com/gorakhargosh/watchdog/pull/939>`__)
- [watchmedo] Exclude ``FileOpenedEvent`` events from ``AutoRestartTrick``, and ``ShellCommandTrick``, to restore watchdog < 2.3.0 behavior. A better solution should be found in the future. (`#949 <https://github.com/gorakhargosh/watchdog/pull/949>`__)
- [watchmedo] Log ``FileOpenedEvent``, and ``FileClosedEvent``, events in ``LoggerTrick``
- Thanks to our beloved contributors: @BoboTiG

2.3.0
~~~~~

2023-02-23 • `full history <https://github.com/gorakhargosh/watchdog/compare/v2.2.1...v2.3.0>`__

- [inotify] Add support for ``IN_OPEN`` events: a ``FileOpenedEvent`` event will be fired (`#941 <https://github.com/gorakhargosh/watchdog/pull/941>`__)
- [watchmedo] Add optional event debouncing for ``auto-restart``, only restarting once if many events happen in quick succession (``--debounce-interval``) (`#940 <https://github.com/gorakhargosh/watchdog/pull/940>`__)
- [watchmedo] Exit gracefully on ``KeyboardInterrupt`` exception (Ctrl+C) (`#945 <https://github.com/gorakhargosh/watchdog/pull/945>`__)
- [watchmedo] Add option to not auto-restart the command after it exits (``--no-restart-on-command-exit``) (`#946 <https://github.com/gorakhargosh/watchdog/pull/946>`__)
- Thanks to our beloved contributors: @BoboTiG, @dstaple, @taleinat, @cernekj

2.2.1
~~~~~

2023-01-01 • `full history <https://github.com/gorakhargosh/watchdog/compare/v2.2.0...v2.2.1>`__

- Enable ``mypy`` to discover type hints as specified in PEP 561 (`#933 <https://github.com/gorakhargosh/watchdog/pull/933>`__)
- [ci] Set the expected Python version when building release files
- [ci] Update actions versions in use
- [watchmedo] [regression] Fix usage of missing ``signal.SIGHUP`` attribute on non-Unix OSes (`#935 <https://github.com/gorakhargosh/watchdog/pull/935>`__)
- Thanks to our beloved contributors: @BoboTiG, @simon04, @piotrpdev

2.2.0
~~~~~

2022-12-05 • `full history <https://github.com/gorakhargosh/watchdog/compare/v2.1.9...v2.2.0>`__

- [build] Wheels are now available for Python 3.11 (`#932 <https://github.com/gorakhargosh/watchdog/pull/932>`__)
- [documentation] HTML documentation builds are now tested for errors (`#902 <https://github.com/gorakhargosh/watchdog/pull/902>`__)
- [documentation] Fix typos here, and there (`#910 <https://github.com/gorakhargosh/watchdog/pull/910>`__)
- [fsevents2] The ``fsevents2`` observer is now deprecated (`#909 <https://github.com/gorakhargosh/watchdog/pull/909>`__)
- [tests] The error message returned by musl libc for error code ``-1`` is now allowed (`#923 <https://github.com/gorakhargosh/watchdog/pull/923>`__)
- [utils] Remove unnecessary code in ``dirsnapshot.py`` (`#930 <https://github.com/gorakhargosh/watchdog/pull/930>`__)
- [watchmedo] Handle shutdown events from ``SIGHUP`` (`#912 <https://github.com/gorakhargosh/watchdog/pull/912>`__)
- Thanks to our beloved contributors: @kurtmckee, @babymastodon, @QuantumEnergyE, @timgates42, @BoboTiG

2.1.9
~~~~~

2022-06-10 • `full history <https://github.com/gorakhargosh/watchdog/compare/v2.1.8...v2.1.9>`__

- [fsevents] Fix flakey test to assert that there are no errors when stopping the emitter.
- [inotify] Suppress occasional ``OSError: [Errno 9] Bad file descriptor`` at shutdown. (`#805 <https://github.com/gorakhargosh/watchdog/issues/805>`__)
- [watchmedo] Make ``auto-restart`` restart the sub-process if it terminates. (`#896 <https://github.com/gorakhargosh/watchdog/pull/896>`__)
- [watchmedo] Avoid zombie sub-processes when running ``shell-command`` without ``--wait``. (`#405 <https://github.com/gorakhargosh/watchdog/issues/405>`__)
- Thanks to our beloved contributors: @samschott, @taleinat, @altendky, @BoboTiG

2.1.8
~~~~~

2022-05-15 • `full history <https://github.com/gorakhargosh/watchdog/compare/v2.1.7...v2.1.8>`__

- Fix adding failed emitters on observer schedule. (`#872 <https://github.com/gorakhargosh/watchdog/issues/872>`__)
- [inotify] Fix hang when unscheduling watch on a path in an unmounted filesystem. (`#869 <https://github.com/gorakhargosh/watchdog/pull/869>`__)
- [watchmedo] Fix broken parsing of ``--kill-after`` argument for the ``auto-restart`` command. (`#870 <https://github.com/gorakhargosh/watchdog/issues/870>`__)
- [watchmedo] Fix broken parsing of boolean arguments. (`#887 <https://github.com/gorakhargosh/watchdog/issues/887>`__)
- [watchmedo] Fix broken parsing of commands from ``auto-restart``, and ``shell-command``. (`#888 <https://github.com/gorakhargosh/watchdog/issues/888>`__)
- [watchmedo] Support setting verbosity level via ``-q/--quiet`` and ``-v/--verbose`` arguments. (`#889 <https://github.com/gorakhargosh/watchdog/pull/889>`__)
- Thanks to our beloved contributors: @taleinat, @kianmeng, @palfrey, @IlayRosenberg, @BoboTiG

2.1.7
~~~~~

2022-03-25 • `full history <https://github.com/gorakhargosh/watchdog/compare/v2.1.6...v2.1.7>`__

- Eliminate timeout in waiting on event queue. (`#861 <https://github.com/gorakhargosh/watchdog/pull/861>`__)
- [inotify] Fix ``not`` equality implementation for ``InotifyEvent``. (`#848 <https://github.com/gorakhargosh/watchdog/pull/848>`__)
- [watchmedo] Fix calling commands from within a Python script. (`#879 <https://github.com/gorakhargosh/watchdog/pull/879>`__)
- [watchmedo] ``PyYAML`` is loaded only when strictly necessary. Simple usages of ``watchmedo`` are possible without the module being installed. (`#847 <https://github.com/gorakhargosh/watchdog/pull/847>`__)
- Thanks to our beloved contributors: @sattlerc, @JanzenLiu, @BoboTiG

2.1.6
~~~~~

2021-10-01 • `full history <https://github.com/gorakhargosh/watchdog/compare/v2.1.5...v2.1.6>`__

- [bsd] Fixed returned paths in ``kqueue.py`` and restored the overall results of the test suite. (`#842 <https://github.com/gorakhargosh/watchdog/pull/842>`__)
- [bsd] Updated FreeBSD CI support .(`#841 <https://github.com/gorakhargosh/watchdog/pull/841>`__)
- [watchmedo] Removed the ``argh`` dependency in favor of the builtin ``argparse`` module. (`#836 <https://github.com/gorakhargosh/watchdog/pull/836>`__)
- [watchmedo] Removed unexistant ``WindowsApiAsyncObserver`` references and ``--debug-force-winapi-async`` arguments.
- [watchmedo] Improved the help output.
- Thanks to our beloved contributors: @knobix, @AndreaRe9, @BoboTiG

2.1.5
~~~~~

2021-08-23 • `full history <https://github.com/gorakhargosh/watchdog/compare/v2.1.4...v2.1.5>`__

- Fix regression introduced in 2.1.4 (reverted "Allow overriding or adding custom event handlers to event dispatch map. (`#814 <https://github.com/gorakhargosh/watchdog/pull/814>`__)"). (`#830 <https://github.com/gorakhargosh/watchdog/pull/830>`__)
- Convert regexes of type ``str`` to ``list``. (`831 <https://github.com/gorakhargosh/watchdog/pull/831>`__)
- Thanks to our beloved contributors: @unique1o1, @BoboTiG

2.1.4
~~~~~

2021-08-19 • `full history <https://github.com/gorakhargosh/watchdog/compare/v2.1.3...v2.1.4>`__

- [watchmedo] Fix usage of ``os.setsid()`` and ``os.killpg()`` Unix-only functions. (`#809 <https://github.com/gorakhargosh/watchdog/pull/809>`__)
- [mac] Fix missing ``FileModifiedEvent`` on permission or ownership changes of a file. (`#815 <https://github.com/gorakhargosh/watchdog/pull/815>`__)
- [mac] Convert absolute watch path in ``FSEeventsEmitter`` with ``os.path.realpath()``. (`#822 <https://github.com/gorakhargosh/watchdog/pull/822>`__)
- Fix a possible ``AttributeError`` in ``SkipRepeatsQueue._put()``. (`#818 <https://github.com/gorakhargosh/watchdog/pull/818>`__)
- Allow overriding or adding custom event handlers to event dispatch map. (`#814 <https://github.com/gorakhargosh/watchdog/pull/814>`__)
- Fix tests on big endian platforms. (`#828 <https://github.com/gorakhargosh/watchdog/pull/828>`__)
- Thanks to our beloved contributors: @replabrobin, @BoboTiG, @SamSchott, @AndreiB97, @NiklasRosenstein, @ikokollari, @mgorny

2.1.3
~~~~~

2021-06-26 • `full history <https://github.com/gorakhargosh/watchdog/compare/v2.1.2...v2.1.3>`__

- Publish macOS ``arm64`` and ``universal2`` wheels. (`#740 <https://github.com/gorakhargosh/watchdog/pull/740>`__)
- Thanks to our beloved contributors: @kainjow, @BoboTiG

2.1.2
~~~~~

2021-05-19 • `full history <https://github.com/gorakhargosh/watchdog/compare/v2.1.1...v2.1.2>`__

- [mac] Fix relative path handling for non-recursive watch. (`#797 <https://github.com/gorakhargosh/watchdog/pull/797>`__)
- [windows] On PyPy, events happening right after ``start()`` were missed. Add a workaround for that. (`#796 <https://github.com/gorakhargosh/watchdog/pull/796>`__)
- Thanks to our beloved contributors: @oprypin, @CCP-Aporia, @BoboTiG

2.1.1
~~~~~

2021-05-10 • `full history <https://github.com/gorakhargosh/watchdog/compare/v2.1.0...v2.1.1>`__

- [mac] Fix callback exceptions when the watcher is deleted but still receiving events (`#786 <https://github.com/gorakhargosh/watchdog/pull/786>`__)
- Thanks to our beloved contributors: @rom1win, @BoboTiG, @CCP-Aporia


2.1.0
~~~~~

2021-05-04 • `full history <https://github.com/gorakhargosh/watchdog/compare/v2.0.3...v2.1.0>`__

- [inotify] Simplify ``libc`` loading (`#776 <https://github.com/gorakhargosh/watchdog/pull/776>`__)
- [mac] Add support for non-recursive watches in ``FSEventsEmitter`` (`#779 <https://github.com/gorakhargosh/watchdog/pull/779>`__)
- [watchmedo] Add support for ``--debug-force-*`` arguments to ``tricks`` (`#781 <https://github.com/gorakhargosh/watchdog/pull/781>`__)
- Thanks to our beloved contributors: @CCP-Aporia, @aodj, @UnitedMarsupials, @BoboTiG


2.0.3
~~~~~

2021-04-22 • `full history <https://github.com/gorakhargosh/watchdog/compare/v2.0.2...v2.0.3>`__

- [mac] Use ``logger.debug()`` instead of ``logger.info()`` (`#774 <https://github.com/gorakhargosh/watchdog/pull/774>`__)
- Updated documentation links (`#777 <https://github.com/gorakhargosh/watchdog/pull/777>`__)
- Thanks to our beloved contributors: @globau, @imba-tjd, @BoboTiG


2.0.2
~~~~~

2021-02-22 • `full history <https://github.com/gorakhargosh/watchdog/compare/v2.0.1...v2.0.2>`__

- [mac] Add missing exception objects (`#766 <https://github.com/gorakhargosh/watchdog/pull/766>`__)
- Thanks to our beloved contributors: @CCP-Aporia, @BoboTiG


2.0.1
~~~~~

2021-02-17 • `full history <https://github.com/gorakhargosh/watchdog/compare/v2.0.0...v2.0.1>`__

- [mac] Fix a segmentation fault when dealing with unicode paths (`#763 <https://github.com/gorakhargosh/watchdog/pull/763>`__)
- Moved the CI from Travis-CI to GitHub Actions (`#764 <https://github.com/gorakhargosh/watchdog/pull/764>`__)
- Thanks to our beloved contributors: @SamSchott, @BoboTiG


2.0.0
~~~~~

2021-02-11 • `full history <https://github.com/gorakhargosh/watchdog/compare/v1.0.2...v2.0.0>`__

- Avoid deprecated ``PyEval_InitThreads`` on Python 3.7+ (`#746 <https://github.com/gorakhargosh/watchdog/pull/746>`__)
- [inotify] Add support for ``IN_CLOSE_WRITE`` events. A ``FileCloseEvent`` event will be fired. Note that ``IN_CLOSE_NOWRITE`` events are not handled to prevent much noise. (`#184 <https://github.com/gorakhargosh/watchdog/pull/184>`__, `#245 <https://github.com/gorakhargosh/watchdog/pull/245>`__, `#280 <https://github.com/gorakhargosh/watchdog/pull/280>`__, `#313 <https://github.com/gorakhargosh/watchdog/pull/313>`__, `#690 <https://github.com/gorakhargosh/watchdog/pull/690>`__)
- [inotify] Allow to stop the emitter multiple times (`#760 <https://github.com/gorakhargosh/watchdog/pull/760>`__)
- [mac] Support coalesced filesystem events (`#734 <https://github.com/gorakhargosh/watchdog/pull/734>`__)
- [mac] Drop support for macOS 10.12 and earlier (`#750 <https://github.com/gorakhargosh/watchdog/pull/750>`__)
- [mac] Fix an issue when renaming an item changes only the casing (`#750 <https://github.com/gorakhargosh/watchdog/pull/750>`__)
- Thanks to our beloved contributors: @bstaletic, @lukassup, @ysard, @SamSchott, @CCP-Aporia, @BoboTiG


1.0.2
~~~~~

2020-12-18 • `full history <https://github.com/gorakhargosh/watchdog/compare/v1.0.1...v1.0.2>`__

- Wheels are published for GNU/Linux, macOS and Windows (`#739 <https://github.com/gorakhargosh/watchdog/pull/739>`__)
- [mac] Fix missing ``event_id`` attribute in ``fsevents`` (`#721 <https://github.com/gorakhargosh/watchdog/pull/721>`__)
- [mac] Return byte paths if a byte path was given in ``fsevents`` (`#726 <https://github.com/gorakhargosh/watchdog/pull/726>`__)
- [mac] Add compatibility with old macOS versions (`#733 <https://github.com/gorakhargosh/watchdog/pull/733>`__)
- Uniformize event for deletion of watched dir (`#727 <https://github.com/gorakhargosh/watchdog/pull/727>`__)
- Thanks to our beloved contributors: @SamSchott, @CCP-Aporia, @di, @BoboTiG


1.0.1
~~~~~

2020-12-10 • Fix version with good metadatas.


1.0.0
~~~~~

2020-12-10 • `full history <https://github.com/gorakhargosh/watchdog/compare/v0.10.4...v1.0.0>`__

- Versioning is now following the `semver <https://semver.org/>`__
- Drop support for Python 2.7, 3.4 and 3.5
- [mac] Regression fixes for native ``fsevents`` (`#717 <https://github.com/gorakhargosh/watchdog/pull/717>`__)
- [windows] ``winapi.BUFFER_SIZE`` now defaults to ``64000`` (instead of ``2048``) (`#700 <https://github.com/gorakhargosh/watchdog/pull/700>`__)
- [windows] Introduced ``winapi.PATH_BUFFER_SIZE`` (defaults to ``2048``) to keep the old behavior with path-realted functions (`#700 <https://github.com/gorakhargosh/watchdog/pull/700>`__)
- Use ``pathlib`` from the standard library, instead of pathtools (`#556 <https://github.com/gorakhargosh/watchdog/pull/556>`__)
- Allow file paths on Unix that don't follow the file system encoding (`#703 <https://github.com/gorakhargosh/watchdog/pull/703>`__)
- Removed the long-time deprecated ``events.LoggingFileSystemEventHandler`` class, use ``LoggingEventHandler`` instead
- Thanks to our beloved contributors: @SamSchott, @bstaletic, @BoboTiG, @CCP-Aporia


0.10.4
~~~~~~

2020-11-21 • `full history <https://github.com/gorakhargosh/watchdog/compare/v0.10.3...v0.10.4>`__

- Add ``logger`` parameter for the ``LoggingEventHandler`` (`#676 <https://github.com/gorakhargosh/watchdog/pull/676>`__)
- Replace mutable default arguments with ``if None`` implementation (`#677 <https://github.com/gorakhargosh/watchdog/pull/677>`__)
- Expand tests to Python 2.7 and 3.5-3.10 for GNU/Linux, macOS and Windows
- [mac] Performance improvements for the ``fsevents`` module (`#680 <https://github.com/gorakhargosh/watchdog/pull/680>`__)
- [mac] Prevent compilation of ``watchdog_fsevents.c`` on non-macOS machines (`#687 <https://github.com/gorakhargosh/watchdog/pull/687>`__)
- [watchmedo] Handle shutdown events from ``SIGTERM`` and ``SIGINT`` more reliably (`#693 <https://github.com/gorakhargosh/watchdog/pull/693>`__)
- Thanks to our beloved contributors: @Sraw, @CCP-Aporia, @BoboTiG, @maybe-sybr


0.10.3
~~~~~~

2020-06-25 • `full history <https://github.com/gorakhargosh/watchdog/compare/v0.10.2...v0.10.3>`__

- Ensure ``ObservedWatch.path`` is a string (`#651 <https://github.com/gorakhargosh/watchdog/pull/651>`__)
- [inotify] Allow to monitor single file (`#655 <https://github.com/gorakhargosh/watchdog/pull/655>`__)
- [inotify] Prevent raising an exception when a file in a monitored folder has no permissions (`#669 <https://github.com/gorakhargosh/watchdog/pull/669>`__, `#670 <https://github.com/gorakhargosh/watchdog/pull/670>`__)
- Thanks to our beloved contributors: @brant-ruan, @rec, @andfoy, @BoboTiG


0.10.2
~~~~~~

2020-02-08 • `full history <https://github.com/gorakhargosh/watchdog/compare/v0.10.1...v0.10.2>`__

- Fixed the ``build_ext`` command on macOS Catalina (`#628 <https://github.com/gorakhargosh/watchdog/pull/628>`__)
- Fixed the installation of macOS requirements on non-macOS OSes (`#635 <https://github.com/gorakhargosh/watchdog/pull/635>`__)
- Refactored ``dispatch()`` method of ``FileSystemEventHandler``,
  ``PatternMatchingEventHandler`` and ``RegexMatchingEventHandler``
- [bsd] Improved tests support on non Windows/Linux platforms (`#633 <https://github.com/gorakhargosh/watchdog/pull/633>`__, `#639 <https://github.com/gorakhargosh/watchdog/pull/639>`__)
- [bsd] Added FreeBSD CI support (`#532 <https://github.com/gorakhargosh/watchdog/pull/532>`__)
- [bsd] Restored full support (`#638 <https://github.com/gorakhargosh/watchdog/pull/638>`__, `#641 <https://github.com/gorakhargosh/watchdog/pull/641>`__)
- Thanks to our beloved contributors: @BoboTiG, @evilham, @danilobellini


0.10.1
~~~~~~

2020-01-30 • `full history <https://github.com/gorakhargosh/watchdog/compare/v0.10.0...v0.10.1>`__

- Fixed Python 2.7 to 3.6 installation when the OS locale is set to POSIX (`#615 <https://github.com/gorakhargosh/watchdog/pull/615>`__)
- Fixed the ``build_ext`` command on macOS  (`#618 <https://github.com/gorakhargosh/watchdog/pull/618>`__, `#620 <https://github.com/gorakhargosh/watchdog/pull/620>`__)
- Moved requirements to ``setup.cfg``  (`#617 <https://github.com/gorakhargosh/watchdog/pull/617>`__)
- [mac] Removed old C code for Python 2.5 in the `fsevents` C implementation
- [snapshot] Added ``EmptyDirectorySnapshot`` (`#613 <https://github.com/gorakhargosh/watchdog/pull/613>`__)
- Thanks to our beloved contributors: @Ajordat, @tehkirill, @BoboTiG


0.10.0
~~~~~~

2020-01-26 • `full history <https://github.com/gorakhargosh/watchdog/compare/v0.9.0...v0.10.0>`__

**Breaking Changes**

- Dropped support for Python 2.6, 3.2 and 3.3
- Emitters that failed to start are now removed
- [snapshot] Removed the deprecated ``walker_callback`` argument,
  use ``stat`` instead
- [watchmedo] The utility is no more installed by default but via the extra
  ``watchdog[watchmedo]``

**Other Changes**

- Fixed several Python 3 warnings
- Identify synthesized events with ``is_synthetic`` attribute (`#369 <https://github.com/gorakhargosh/watchdog/pull/369>`__)
- Use ``os.scandir()`` to improve memory usage (`#503 <https://github.com/gorakhargosh/watchdog/pull/503>`__)
- [bsd] Fixed flavors of FreeBSD detection (`#529 <https://github.com/gorakhargosh/watchdog/pull/529>`__)
- [bsd] Skip unprocessable socket files (`#509 <https://github.com/gorakhargosh/watchdog/issue/509>`__)
- [inotify] Fixed events containing non-ASCII characters (`#516 <https://github.com/gorakhargosh/watchdog/issues/516>`__)
- [inotify] Fixed the way ``OSError`` are re-raised (`#377 <https://github.com/gorakhargosh/watchdog/issues/377>`__)
- [inotify] Fixed wrong source path after renaming a top level folder (`#515 <https://github.com/gorakhargosh/watchdog/pull/515>`__)
- [inotify] Removed  delay from non-move events (`#477 <https://github.com/gorakhargosh/watchdog/pull/477>`__)
- [mac] Fixed a bug when calling ``FSEventsEmitter.stop()`` twice (`#466 <https://github.com/gorakhargosh/watchdog/pull/466>`__)
- [mac] Support for unscheduling deleted watch (`#541 <https://github.com/gorakhargosh/watchdog/issue/541>`__)
- [mac] Fixed missing field initializers and unused parameters in
  ``watchdog_fsevents.c``
- [snapshot] Don't walk directories without read permissions (`#408 <https://github.com/gorakhargosh/watchdog/pull/408>`__)
- [snapshot] Fixed a race condition crash when a directory is swapped for a file (`#513 <https://github.com/gorakhargosh/watchdog/pull/513>`__)
- [snasphot] Fixed an ``AttributeError`` about forgotten ``path_for_inode`` attr (`#436 <https://github.com/gorakhargosh/watchdog/issues/436>`__)
- [snasphot] Added the ``ignore_device=False`` parameter to the ctor (`597 <https://github.com/gorakhargosh/watchdog/pull/597>`__)
- [watchmedo] Fixed the path separator used (`#478 <https://github.com/gorakhargosh/watchdog/pull/478>`__)
- [watchmedo] Fixed the use of ``yaml.load()`` for ``yaml.safe_load()`` (`#453 <https://github.com/gorakhargosh/watchdog/issues/453>`__)
- [watchmedo] Handle all available signals (`#549 <https://github.com/gorakhargosh/watchdog/issue/549>`__)
- [watchmedo] Added the ``--debug-force-polling`` argument (`#404 <https://github.com/gorakhargosh/watchdog/pull/404>`__)
- [windows] Fixed issues when the observed directory is deleted (`#570 <https://github.com/gorakhargosh/watchdog/issues/570>`__ and `#601 <https://github.com/gorakhargosh/watchdog/pull/601>`__)
- [windows] ``WindowsApiEmitter`` made easier to subclass (`#344 <https://github.com/gorakhargosh/watchdog/pull/344>`__)
- [windows] Use separate ctypes DLL instances
- [windows] Generate sub created events only if ``recursive=True`` (`#454 <https://github.com/gorakhargosh/watchdog/pull/454>`__)
- Thanks to our beloved contributors: @BoboTiG, @LKleinNux, @rrzaripov,
  @wildmichael, @TauPan, @segevfiner, @petrblahos, @QuantumEnergyE,
  @jeffwidman, @kapsh, @nickoala, @petrblahos, @julianolf, @tonybaloney,
  @mbakiev, @pR0Ps, javaguirre, @skurfer, @exarkun, @joshuaskelly,
  @danilobellini, @Ajordat


0.9.0
~~~~~

2018-08-28 • `full history <https://github.com/gorakhargosh/watchdog/compare/v0.8.3...v0.9.0>`__

- Deleting the observed directory now emits a ``DirDeletedEvent`` event
- [bsd] Improved the platform detection (`#378 <https://github.com/gorakhargosh/watchdog/pull/378>`__)
- [inotify] Fixed a crash when the root directory being watched by was deleted (`#374 <https://github.com/gorakhargosh/watchdog/pull/374>`__)
- [inotify] Handle systems providing uClibc
- [linux] Fixed a possible ``DirDeletedEvent`` duplication when
  deleting a directory
- [mac] Fixed unicode path handling ``fsevents2.py`` (`#298 <https://github.com/gorakhargosh/watchdog/pull/298>`__)
- [watchmedo] Added the ``--debug-force-polling`` argument (`#336 <https://github.com/gorakhargosh/watchdog/pull/336>`__)
- [windows] Fixed the ``FILE_LIST_DIRECTORY`` constant (`#376 <https://github.com/gorakhargosh/watchdog/pull/376>`__)
- Thanks to our beloved contributors: @vulpeszerda, @hpk42, @tamland, @senden9,
  @gorakhargosh, @nolsto, @mafrosis, @DonyorM, @anthrotype, @danilobellini,
  @pierregr, @ShinNoNoir, @adrpar, @gforcada, @pR0Ps, @yegorich, @dhke


0.8.3
~~~~~

2015-02-11 • `full history <https://github.com/gorakhargosh/watchdog/compare/v0.8.2...v0.8.3>`__

- Fixed the use of the root logger (`#274 <https://github.com/gorakhargosh/watchdog/issues/274>`__)
- [inotify] Refactored libc loading and improved error handling in
  ``inotify_c.py``
- [inotify] Fixed a possible unbound local error in ``inotify_c.py``
- Thanks to our beloved contributors: @mmorearty, @tamland, @tony,
  @gorakhargosh


0.8.2
~~~~~

2014-10-29 • `full history <https://github.com/gorakhargosh/watchdog/compare/v0.8.1...v0.8.2>`__

- Event emitters are no longer started on schedule if ``Observer`` is not
  already running
- [mac] Fixed unused arguments to pass clang compilation (`#265 <https://github.com/gorakhargosh/watchdog/pull/265>`__)
- [snapshot] Fixed a possible race condition crash on directory deletion (`#281 <https://github.com/gorakhargosh/watchdog/pull/281>`__)
- [windows] Fixed an error when watching the same folder again (`#270 <https://github.com/gorakhargosh/watchdog/pull/270>`__)
- Thanks to our beloved contributors: @tamland, @apetrone, @Falldog,
  @theospears


0.8.1
~~~~~

2014-07-28 • `full history <https://github.com/gorakhargosh/watchdog/compare/v0.8.0...v0.8.1>`__

- Fixed ``anon_inode`` descriptors leakage  (`#249 <https://github.com/gorakhargosh/watchdog/pull/249>`__)
- [inotify] Fixed thread stop dead lock (`#250 <https://github.com/gorakhargosh/watchdog/issues/250>`__)
- Thanks to our beloved contributors: @Witos, @adiroiban, @tamland


0.8.0
~~~~~

2014-07-02 • `full history <https://github.com/gorakhargosh/watchdog/compare/v0.7.1...v0.8.0>`__

- Fixed ``argh`` deprecation warnings (`#242 <https://github.com/gorakhargosh/watchdog/pull/242>`__)
- [snapshot] Methods returning internal stats info were replaced by
  ``mtime()``, ``inode()`` and ``path()`` methods
- [snapshot] Deprecated the ``walker_callback`` argument
- [watchmedo] Fixed ``auto-restart`` to terminate all children processes (`#225 <https://github.com/gorakhargosh/watchdog/pull/225>`__)
- [watchmedo] Added the ``--no-parallel`` argument (`#227 <https://github.com/gorakhargosh/watchdog/issues/227>`__)
- [windows] Fixed the value of ``INVALID_HANDLE_VALUE`` (`#123 <https://github.com/gorakhargosh/watchdog/issues/123>`__)
- [windows] Fixed octal usages to work with Python 3 as well (`#223 <https://github.com/gorakhargosh/watchdog/issues/223>`__)
- Thanks to our beloved contributors: @tamland, @Ormod, @berdario, @cro,
  @BernieSumption, @pypingou, @gotcha, @tommorris, @frewsxcv
