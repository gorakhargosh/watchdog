""":module: watchdog.tricks
:synopsis: Utility event handlers.
:author: yesudeep@google.com (Yesudeep Mangalapilly)
:author: Mickaël Schoentgen <contact@tiger-222.fr>

Classes
-------
.. autoclass:: Trick
   :members:
   :show-inheritance:

.. autoclass:: LoggerTrick
   :members:
   :show-inheritance:

.. autoclass:: ShellCommandTrick
   :members:
   :show-inheritance:

.. autoclass:: AutoRestartTrick
   :members:
   :show-inheritance:

"""

from __future__ import annotations

import contextlib
import functools
import logging
import os
import re
import shlex
import signal
import subprocess
import sys
import threading
import time
from string import Template
from typing import TYPE_CHECKING

from watchdog.events import (
    EVENT_TYPE_CLOSED_NO_WRITE,
    EVENT_TYPE_OPENED,
    EventsLostEvent,
    FileSystemEvent,
    PatternMatchingEventHandler,
)
from watchdog.utils import echo, platform, renamed_attribute, resolve_renamed_argument
from watchdog.utils.event_debouncer import EventDebouncer
from watchdog.utils.process_watcher import ProcessWatcher

if TYPE_CHECKING:
    from watchdog.utils import Seconds

logger = logging.getLogger(__name__)
echo_events = functools.partial(echo.echo, write=lambda msg: logger.info(msg))


def _strip_quoting_marks(token: str) -> str:
    """Remove surrounding quotes from a token.

    ``shlex.split(posix=False)`` keeps the quotes around tokens on Windows,
    which would otherwise be passed to the subprocess verbatim.
    """
    if len(token) >= 2 and token[0] == token[-1] and token[0] in "'\"":
        return token[1:-1]
    return token


def _decode_raw_path(path: str | bytes) -> str:
    """Return the given event path as ``str``, decoding bytes on the way.

    Paths coming from OS callbacks may be ``bytes``; template substitution
    and ``shlex`` need ``str`` values to work on them.
    """
    if isinstance(path, bytes):
        return path.decode(sys.getfilesystemencoding(), errors="replace")
    return path


_PLACEHOLDER_TOKEN_RE = re.compile(r"\$\{?(watch_src_path|watch_dest_path|watch_event_type|watch_object)\}?")
_QUOTED_PLACEHOLDER_RE = re.compile(r"([\"'])\$\{?(watch_src_path|watch_dest_path|watch_event_type|watch_object)\}?\1")


def _substitute_argv(argv: list[str], context: dict[str, str]) -> list[str]:
    """Substitute placeholders into already-split argv tokens.

    Substituting after ``shlex.split()`` keeps each value inside the token
    it was written in: a quoted placeholder (``"${watch_src_path}"``) does
    not gain literal quote characters, a path containing spaces stays a
    single argument, and shell metacharacters in paths are never parsed.
    A token that is a single placeholder with an empty value (for instance
    ``${watch_dest_path}`` on a non-moved event) is dropped instead of
    becoming an empty argument.
    """
    substituted = []
    for token in argv:
        value = Template(token).safe_substitute(**context)
        match = _PLACEHOLDER_TOKEN_RE.fullmatch(token)
        if not value and match is not None and not context[match.group(1)]:
            continue
        substituted.append(value)
    return substituted


def _quote_for_shell(value: str) -> str:
    """Quote a substituted value for a shell command string."""
    if platform.is_windows():
        return '"' + value.replace('"', "") + '"' if value else ""
    return shlex.quote(value)


def _substitute_for_shell(command: str, context: dict[str, str]) -> str:
    """Substitute placeholders into a shell command string.

    Values are quoted so the shell treats each as one word. A placeholder
    the command already quotes (``"${watch_src_path}"``) is replaced by
    the quoted value directly, so quoting is not applied twice.
    """
    command = _QUOTED_PLACEHOLDER_RE.sub(lambda match: _quote_for_shell(context[match.group(2)]), command)
    quoted = {name: _quote_for_shell(value) for name, value in context.items()}
    return Template(command).safe_substitute(**quoted)


def _unquote_placeholder_tokens(argv: list[str]) -> list[str]:
    """Remove quoting marks around placeholders in Windows argv tokens.

    ``shlex.split(posix=False)`` keeps the quotes the command was written
    with. A quoted placeholder must lose them before substitution, both
    as a whole token (``"${watch_src_path}"``) and embedded in one
    (``--file="${watch_src_path}"``), so the substituted path does not
    carry literal quote characters into the argument.
    """
    return [
        _QUOTED_PLACEHOLDER_RE.sub(lambda match: f"${{{match.group(2)}}}", _strip_quoting_marks(token))
        for token in argv
    ]


class Trick(PatternMatchingEventHandler):
    """Your tricks should subclass this class."""

    def __repr__(self) -> str:
        return f"<{type(self).__name__}>"

    @classmethod
    def generate_yaml(cls) -> str:
        return f"""- {cls.__module__}.{cls.__name__}:
    patterns:
    - "**/*.py"
    - "**/*.js"
    ignore_patterns:
    - "**/version.py"
    ignore_directories: false
"""


class LoggerTrick(Trick):
    """A simple trick that does only logs events."""

    @echo_events
    def on_any_event(self, event: FileSystemEvent) -> None:
        pass

    @echo_events
    def on_events_lost(self, event: EventsLostEvent) -> None:
        pass


class ShellCommandTrick(Trick):
    """Executes shell commands in response to matched events.

    The command is parsed with :func:`shlex.split` and executed without a
    shell, so shell metacharacters (``;``, ``&&``, ``|``, ``>``, ``$(...)``)
    in file names cannot be interpreted. Note that, for the same reason, shell
    operators used in the command itself are no longer supported.

    :param shell_command:
        The shell command to execute.
    :param patterns:
        Matches event paths with these patterns.
    :param ignore_patterns:
        Ignores event paths with these patterns.
    :param ignore_directories:
        Ignores events for directories (default: False).
    :param wait_for_process:
        Wait for process to finish to avoid multiple simultaneous instances.
    :param drop_during_process:
        Ignore events that occur while command is still being executed
        to avoid multiple simultaneous instances.
    :param shell_executable:
        Path to the shell binary to use instead of the system default (e.g. ``/bin/bash``).
    :param cwd:
        Working directory in which to execute the command.
    """

    def __init__(
        self,
        shell_command: str,
        *,
        patterns: list[str] | None = None,
        ignore_patterns: list[str] | None = None,
        ignore_directories: bool = False,
        wait_for_process: bool = False,
        drop_during_process: bool = False,
        shell_executable: str | None = None,
        cwd: str | None = None,
    ) -> None:
        super().__init__(
            patterns=patterns,
            ignore_patterns=ignore_patterns,
            ignore_directories=ignore_directories,
        )
        self.shell_command = shell_command
        self.wait_for_process = wait_for_process
        self.drop_during_process = drop_during_process
        self.shell_executable = shell_executable
        self.cwd = cwd

        self.process: subprocess.Popen[bytes] | None = None
        self._process_watchers: set[ProcessWatcher] = set()

    def on_any_event(self, event: FileSystemEvent) -> None:
        if event.event_type in {EVENT_TYPE_OPENED, EVENT_TYPE_CLOSED_NO_WRITE}:
            # FIXME: see issue #949, and find a way to better handle that scenario
            return

        if self.drop_during_process and self.is_process_running():
            return

        object_type = "directory" if event.is_directory else "file"
        src_path = _decode_raw_path(event.src_path)
        dest_path = _decode_raw_path(event.dest_path)

        if self.shell_command is None:
            # No shell command configured: print the event directly instead of
            # spawning an ``echo`` subprocess (there is no portable ``echo`` binary).
            if dest_path:
                sys.stdout.write(f"{event.event_type} {object_type} from {src_path} to {dest_path}\n")
            else:
                sys.stdout.write(f"{event.event_type} {object_type} {src_path}\n")
            return

        context = {
            "watch_src_path": src_path,
            "watch_dest_path": dest_path,
            "watch_event_type": event.event_type,
            "watch_object": object_type,
        }

        if self.shell_executable:
            # The caller explicitly asked for a shell: honor ``shell_executable``
            # and interpret the command (including shell operators) with it.
            command = _substitute_for_shell(self.shell_command, context)
            self.process = subprocess.Popen(
                command,
                shell=True,
                executable=self.shell_executable,
                cwd=self.cwd,
            )
        else:
            # No shell requested: split the command with ``shlex`` first and
            # substitute into the resulting tokens, so shell metacharacters
            # in watched paths cannot be interpreted without the user asking
            # for a shell and quoted placeholders stay intact. On Windows,
            # ``shlex.split(posix=False)`` preserves backslashes and the
            # substituted path stays a single argv element, which
            # ``subprocess`` quotes for ``CreateProcess`` as needed.
            argv = shlex.split(self.shell_command, posix=not platform.is_windows())
            if platform.is_windows():
                argv = _unquote_placeholder_tokens(argv)
            argv = _substitute_argv(argv, context)
            self.process = subprocess.Popen(argv, shell=False, cwd=self.cwd)
        if self.wait_for_process:
            self.process.wait()
        else:
            process_watcher = ProcessWatcher(self.process, None)
            self._process_watchers.add(process_watcher)
            process_watcher.process_termination_callback = functools.partial(
                self._process_watchers.discard,
                process_watcher,
            )
            process_watcher.start()

    def is_process_running(self) -> bool:
        return bool(self._process_watchers or (self.process is not None and self.process.poll() is None))


class AutoRestartTrick(Trick):
    """Starts a long-running subprocess and restarts it on matched events.

    The command parameter is a list of command arguments, such as
    `['bin/myserver', '-c', 'etc/myconfig.ini']`.

    Call `start()` after creating the Trick. Call `stop()` when stopping
    the process.

    :param command:
        The long-running command to run and restart.
    :param patterns:
        Matches event paths with these patterns.
    :param ignore_patterns:
        Ignores event paths with these patterns.
    :param ignore_directories:
        Ignores events for directories (default: False).
    :param stop_signal:
        Stop the subprocess with this signal (default SIGINT).
    :param kill_after:
        When stopping, kill the subprocess after the specified timeout
        (default 10.0).
    :param debounce_interval:
        After a file change, wait until the specified interval
        passes with no file changes, and only then restart (default: 0.0).
    :param restart_on_command_exit:
        Auto-restart the command after it exits (default: True).
    :param debounce_interval_seconds:
        Deprecated, use ``debounce_interval`` instead.
    """

    def __init__(
        self,
        command: list[str],
        *,
        patterns: list[str] | None = None,
        ignore_patterns: list[str] | None = None,
        ignore_directories: bool = False,
        stop_signal: signal.Signals | int = signal.SIGINT,
        kill_after: Seconds = 10,
        debounce_interval: Seconds | None = None,
        restart_on_command_exit: bool = True,
        debounce_interval_seconds: Seconds | None = None,
    ):
        debounce_interval = resolve_renamed_argument(
            "debounce_interval_seconds",
            debounce_interval_seconds,
            "debounce_interval",
            debounce_interval,
            default=0,
            removed_in="9.0.0",
        )
        if kill_after < 0:
            error = "kill_after must be non-negative."
            raise ValueError(error)
        if debounce_interval < 0:
            error = "debounce_interval must be non-negative."
            raise ValueError(error)

        super().__init__(
            patterns=patterns,
            ignore_patterns=ignore_patterns,
            ignore_directories=ignore_directories,
        )

        self.command = command
        self.stop_signal = stop_signal.value if isinstance(stop_signal, signal.Signals) else stop_signal
        self.kill_after = kill_after
        self.debounce_interval = debounce_interval
        self.restart_on_command_exit = restart_on_command_exit

        self.process: subprocess.Popen[bytes] | None = None
        self.process_watcher: ProcessWatcher | None = None
        self.event_debouncer: EventDebouncer | None = None
        self.restart_count = 0

        self._is_process_stopping = False
        self._is_trick_stopping = False
        self._stopping_lock = threading.RLock()
        # Watchers stopped by a restart are joined by `stop()`, wherever the
        # restart ran from (see #1291).
        self._watchers_to_join: list[ProcessWatcher] = []

    debounce_interval_seconds = renamed_attribute(
        "debounce_interval_seconds",
        "debounce_interval",
        removed_in="9.0.0",
    )

    def start(self) -> None:
        if self.debounce_interval:
            self.event_debouncer = EventDebouncer(
                debounce_interval=self.debounce_interval,
                events_callback=lambda events: self._restart_process(),
            )
            self.event_debouncer.start()
        self._start_process()

    def stop(self) -> None:
        # Ensure the body of the function is only run once.
        with self._stopping_lock:
            if self._is_trick_stopping:
                return
            self._is_trick_stopping = True

        # Stop the debouncer outside the stopping lock: its thread invokes
        # `_restart_process()` while holding its own condition, so acquiring
        # both locks in the opposite order here could deadlock.
        if self.event_debouncer is not None:
            self.event_debouncer.stop()

        with self._stopping_lock:
            # `_restart_process()` holds this lock for its whole body and
            # re-checks the stopping flag under it, so no restart can be in
            # flight here and no watcher can be created after this point.
            self._stop_process()
            watchers_to_join = self._watchers_to_join
            self._watchers_to_join = []

        # Don't leak threads: Wait for background threads to stop. Joining
        # outside the lock is required, as a watcher thread may be waiting for
        # it after a restart was refused.
        if self.event_debouncer is not None:
            self.event_debouncer.join()
        for process_watcher in watchers_to_join:
            process_watcher.join()

    def _start_process(self) -> None:
        # Holding the stopping lock across the check and the launch is what
        # makes `stop()` and a concurrent restart mutually exclusive. Without
        # it, `_restart_process()` could pass the check below, then `stop()`
        # would run to completion, and only afterwards would the replacement
        # process and watcher appear -- never stopped, never joined (#1291).
        with self._stopping_lock:
            if self._is_trick_stopping:
                return

            # Put the child in its own process group so `kill_process()` can reach
            # the whole tree. POSIX uses `setsid()`, which Windows does not have;
            # Windows uses the `CREATE_NEW_PROCESS_GROUP` creation flag, which is
            # `0` (i.e. no-op) elsewhere.
            self.process = subprocess.Popen(
                self.command,
                preexec_fn=getattr(os, "setsid", None),
                creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
            )
            if self.restart_on_command_exit:
                self.process_watcher = ProcessWatcher(self.process, self._restart_process)
                self.process_watcher.start()

    def _stop_process(self) -> None:
        # Ensure the body of the function is not run in parallel in different threads.
        with self._stopping_lock:
            if self._is_process_stopping:
                return
            self._is_process_stopping = True

        try:
            if self.process_watcher is not None:
                self.process_watcher.stop()
                # Callers hold `_stopping_lock`, which also protects this list.
                self._watchers_to_join.append(self.process_watcher)
                self.process_watcher = None

            if self.process is not None:
                try:
                    kill_process(self.process.pid, self.stop_signal)
                except OSError:
                    # Process is already gone
                    pass
                else:
                    kill_time = time.time() + self.kill_after
                    while time.time() < kill_time:
                        if self.process.poll() is not None:
                            break
                        time.sleep(0.25)
                    else:
                        # Process is already gone
                        with contextlib.suppress(OSError):
                            kill_process(self.process.pid, 9)
                self.process = None
        finally:
            self._is_process_stopping = False

    @echo_events
    def on_any_event(self, event: FileSystemEvent) -> None:
        if event.event_type in {EVENT_TYPE_OPENED, EVENT_TYPE_CLOSED_NO_WRITE}:
            # FIXME: see issue #949, and find a way to better handle that scenario
            return

        if self.event_debouncer is not None:
            self.event_debouncer.handle_event(event)
        else:
            self._restart_process()

    def _restart_process(self) -> None:
        # The whole restart is atomic with respect to `stop()`: holding the
        # lock here means `stop()` either sees the replacement process and
        # watcher, or refuses the restart, but never misses one in between.
        with self._stopping_lock:
            if self._is_trick_stopping:
                return
            self._stop_process()
            self._start_process()
            # Keep the join backlog bounded in long-running sessions: whatever
            # already exited needs no `join()` anymore.
            self._watchers_to_join = [watcher for watcher in self._watchers_to_join if watcher.is_alive()]
            self.restart_count += 1


if platform.is_windows():

    def kill_process(pid: int, stop_signal: int) -> None:
        # SIGBREAK is SIGINT's Windows sibling: `--signal SIGBREAK` (see
        # watchmedo.py) reaches this function with it, so it must be routed
        # through the same CTRL_BREAK_EVENT path rather than hard-killed below.
        if stop_signal in (signal.SIGINT, getattr(signal, "SIGBREAK", None)):
            # `os.kill()` maps every signal but the console control events to
            # `TerminateProcess()`, which delivers nothing: the child is hard
            # killed, so its `atexit`/`finally` cleanup never runs and anything
            # it spawned is orphaned. `CTRL_BREAK_EVENT` is delivered to the
            # child's whole process group (see `_start_process()`), making it
            # the closest equivalent of `killpg()` on POSIX.
            try:
                os.kill(pid, getattr(signal, "CTRL_BREAK_EVENT", 1))
            except OSError:
                # No console to route the event through; hard kill as before.
                os.kill(pid, stop_signal)
        else:
            os.kill(pid, stop_signal)

else:

    def kill_process(pid: int, stop_signal: int) -> None:
        os.killpg(os.getpgid(pid), stop_signal)
