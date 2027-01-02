from __future__ import annotations

import logging
import os
import signal
import subprocess
import sys
import threading
import time
from unittest.mock import Mock, patch

import pytest

# Skip if import PyYAML failed. PyYAML missing possible because
# watchdog installed without watchmedo. See Installation section
# in README.rst
yaml = pytest.importorskip("yaml")

from yaml.constructor import ConstructorError  # noqa: E402
from yaml.scanner import ScannerError  # noqa: E402

from watchdog import watchmedo  # noqa: E402
from watchdog.events import (  # noqa: E402
    EventsLostEvent,
    FileModifiedEvent,
    FileMovedEvent,
    FileOpenedEvent,
    FileSystemEventHandler,
)
from watchdog.observers.api import BaseObserver  # noqa: E402
from watchdog.tricks import AutoRestartTrick, LoggerTrick, ShellCommandTrick, kill_process  # noqa: E402
from watchdog.utils import WatchdogShutdownError, platform  # noqa: E402
from watchdog.utils.process_watcher import ProcessWatcher  # noqa: E402


def test_load_config_valid(tmpdir):
    """Verifies the load of a valid yaml file"""

    yaml_file = os.path.join(tmpdir, "config_file.yaml")
    with open(yaml_file, "w") as f:
        f.write("one: value\ntwo:\n- value1\n- value2\n")

    config = watchmedo.load_config(yaml_file)
    assert isinstance(config, dict)
    assert "one" in config
    assert "two" in config
    assert isinstance(config["two"], list)
    assert config["one"] == "value"
    assert config["two"] == ["value1", "value2"]


def test_load_config_invalid(tmpdir):
    """Verifies if safe load avoid the execution
    of untrusted code inside yaml files"""

    critical_dir = os.path.join(tmpdir, "critical")
    yaml_file = os.path.join(tmpdir, "tricks_file.yaml")
    with open(yaml_file, "w") as f:
        content = f'one: value\nrun: !!python/object/apply:os.system ["mkdir {critical_dir}"]\n'
        f.write(content)

    # PyYAML get_single_data() raises different exceptions for Linux and Windows
    with pytest.raises((ConstructorError, ScannerError)):
        watchmedo.load_config(yaml_file)

    assert not os.path.exists(critical_dir)


def wait_for_marker_count(capfd, captured, marker, count, timeout=10):
    """Block until ``marker`` has been printed ``count`` times, or ``timeout`` elapses.

    The subprocesses under test are freshly spawned interpreters, and the time one
    needs to reach its first ``print()`` is not bounded by anything the test
    controls: under ``pytest-cov`` the child imports ``coverage`` during startup,
    and a free-threaded build starts slower again. Waiting for the output rather
    than sleeping a fixed interval keeps the assertion about what actually matters
    -- that the restart happened -- instead of about how fast the machine is.
    See #973.

    ``capfd.readouterr()`` clears the buffer, so everything read here is appended
    to ``captured`` for the caller to assert against afterwards.
    """
    deadline = time.monotonic() + timeout
    while True:
        captured.append(capfd.readouterr().out)
        if "".join(captured).splitlines().count(marker) >= count:
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.05)


def test_watchmedo_default_patterns_match_absolute_paths(tmpdir):
    """Regression test for #1212: the default --patterns value must match absolute
    paths at any depth under the full_match() semantics."""

    from watchdog.utils.patterns import match_any_paths

    watched = os.path.join(tmpdir, "nested", "file.txt")
    for argv in (["auto-restart", "echo", "hi"], ["shell-command"], ["log"]):
        args = watchmedo.cli.parse_args(argv)
        patterns, ignore_patterns = watchmedo.parse_patterns(args.patterns, args.ignore_patterns)
        assert patterns == ["**"]
        assert ignore_patterns == []
        assert match_any_paths([watched], included_patterns=patterns, case_sensitive=False)


def make_dummy_script(tmpdir, n=10):
    script = os.path.join(tmpdir, f"auto-test-{n}.py")
    with open(script, "w") as f:
        f.write(
            "import signal, time\n"
            # PyPy on Windows ignores CTRL_BREAK_EVENT unless SIGBREAK has a handler.
            "if hasattr(signal, 'SIGBREAK'):\n"
            "    signal.signal(signal.SIGBREAK, signal.default_int_handler)\n"
            f"for i in range({n}):\n"
            '    print(f"+++++ {i}", flush=True)\n'
            "    time.sleep(1)\n"
        )
    return script


def test_kill_auto_restart(tmpdir, capfd):
    script = make_dummy_script(tmpdir)
    a = AutoRestartTrick([sys.executable, script])
    try:
        a.start()
        time.sleep(3)
        a.stop()
        cap = capfd.readouterr()
        assert "+++++ 0" in cap.out
        assert "+++++ 9" not in cap.out  # we killed the subprocess before the end
        # in windows we seem to lose the subprocess stderr
        # assert 'KeyboardInterrupt' in cap.err
    finally:
        a.stop()


def test_auto_restart_stop_signal_is_delivered(tmpdir, capfd):
    """The documented stop_signal must actually reach the subprocess.

    On Windows `os.kill()` maps everything but the console control events to
    `TerminateProcess()`, so the child used to be hard killed and no cleanup
    handler could ever run. See #1221.
    """
    script = os.path.join(tmpdir, "auto-test-stop-signal.py")
    with open(script, "w") as f:
        f.write(
            "import signal, sys, time\n"
            # Windows delivers CTRL_BREAK_EVENT as SIGBREAK, not as SIGINT.
            "if hasattr(signal, 'SIGBREAK'):\n"
            "\tsignal.signal(signal.SIGBREAK, signal.default_int_handler)\n"
            "try:\n"
            "\twhile True:\n"
            "\t\ttime.sleep(0.1)\n"
            "except KeyboardInterrupt:\n"
            "\tprint('+++++ stopped cleanly', flush=True)\n"
        )

    trick = AutoRestartTrick([sys.executable, script])
    trick.start()
    time.sleep(2)
    trick.stop()

    cap = capfd.readouterr()
    assert "+++++ stopped cleanly" in cap.out


@pytest.mark.skipif(not platform.is_windows(), reason="CTRL_BREAK_EVENT routing is Windows-only")
def test_kill_process_routes_sigbreak_through_ctrl_break_event():
    """``--signal SIGBREAK`` must be routed like SIGINT, not hard-killed.

    ``watchmedo.py`` turns ``--signal SIGBREAK`` into ``signal.SIGBREAK`` and
    passes it straight to ``kill_process()``. Before this fix it fell into the
    ``else`` branch and reached the child through a plain ``os.kill()``, which
    Windows maps to ``TerminateProcess()`` for anything but the two console
    control events -- the exact hard kill #1221 asked to avoid. Companion to
    test_auto_restart_stop_signal_is_delivered above, which covers SIGINT.
    """
    with patch("os.kill") as mocked_kill:
        kill_process(1234, signal.SIGBREAK)

    mocked_kill.assert_called_once_with(1234, signal.CTRL_BREAK_EVENT)


def test_shell_command_wait_for_completion(tmpdir, capfd):
    script = make_dummy_script(tmpdir, n=1)
    command = f"{sys.executable} {script}"
    trick = ShellCommandTrick(command, wait_for_process=True)
    assert not trick.is_process_running()
    start_time = time.monotonic()
    trick.on_any_event(FileModifiedEvent("foo/bar.baz"))
    elapsed = time.monotonic() - start_time
    assert not trick.is_process_running()
    assert elapsed >= 1


def test_shell_command_subprocess_termination_nowait(tmpdir):
    script = make_dummy_script(tmpdir, n=1)
    command = f"{sys.executable} {script}"
    trick = ShellCommandTrick(command, wait_for_process=False)
    assert not trick.is_process_running()
    trick.on_any_event(FileModifiedEvent("foo/bar.baz"))
    assert trick.is_process_running()
    time.sleep(5)
    assert not trick.is_process_running()


def test_shell_command_subprocess_termination_not_happening_on_file_opened_event(
    tmpdir,
):
    # FIXME: see issue #949, and find a way to better handle that scenario
    script = make_dummy_script(tmpdir, n=1)
    command = f"{sys.executable} {script}"
    trick = ShellCommandTrick(command, wait_for_process=False)
    assert not trick.is_process_running()
    trick.on_any_event(FileOpenedEvent("foo/bar.baz"))
    assert not trick.is_process_running()
    time.sleep(5)
    assert not trick.is_process_running()


def test_shell_command_custom_shell_and_cwd():
    with patch("subprocess.Popen") as mocked_popen:
        mocked_proc = mocked_popen.return_value
        mocked_proc.wait.return_value = 0
        mocked_proc.poll.return_value = 0
        trick = ShellCommandTrick(
            "echo test",
            wait_for_process=True,
            shell_executable="/bin/bash",
            cwd="/some/path",
        )
        trick.on_any_event(FileModifiedEvent("foo/bar.baz"))
        mocked_popen.assert_called_once_with(
            "echo test",
            shell=True,
            executable="/bin/bash",
            cwd="/some/path",
        )


@pytest.mark.parametrize(
    ("event", "expected"),
    [
        (FileModifiedEvent("foo/bar.baz"), "modified file foo/bar.baz"),
        (FileMovedEvent("foo/bar.baz", "foo/qux.baz"), "moved file from foo/bar.baz to foo/qux.baz"),
    ],
)
def test_shell_command_default_command(event, expected, capfd):
    # With no command configured the event is printed directly instead of
    # spawning ``echo`` through a shell, so a file name cannot be interpreted
    # as a command on that path either.
    trick = ShellCommandTrick(None, wait_for_process=True)
    trick.on_any_event(event)
    captured = capfd.readouterr()
    assert expected in captured.out


@pytest.mark.skipif(
    platform.is_windows(),
    reason="POSIX-specific: tests shell metacharacter handling",
)
def test_shell_command_subprocess_injection_not_executed(tmpdir):
    # Regression test: a file name containing shell metacharacters must not be
    # interpreted as a command (see #1163 and #1181).
    marker = tmpdir.join("pwned.txt")
    src_path = str(tmpdir.join(f"$(touch {marker})"))
    command = f'{sys.executable} -c "import sys; sys.exit(0)" ${{watch_src_path}}'
    trick = ShellCommandTrick(command, wait_for_process=True)
    trick.on_any_event(FileModifiedEvent(src_path))
    assert not marker.check()
    assert trick.process.returncode == 0


@pytest.mark.skipif(
    not platform.is_windows(),
    reason="Windows-specific: verifies spaced paths survive shlex.split(posix=False)",
)
def test_shell_command_windows_path_with_spaces_is_single_argument(tmpdir, capfd):
    # Regression test: on Windows the substituted path must be quoted before
    # ``shlex.split(posix=False)``, which splits on spaces but preserves
    # backslashes. Without the quotes, ``C:\Users\me\My Documents\a.txt`` is
    # torn into two argv tokens.
    src_path = str(tmpdir.join("My Documents\\a.txt"))
    command = f'{sys.executable} -c "import sys; print(sys.argv[1])" ${{watch_src_path}}'
    trick = ShellCommandTrick(command, wait_for_process=True)
    trick.on_any_event(FileModifiedEvent(src_path))
    captured = capfd.readouterr()
    assert captured.out.strip() == src_path


@pytest.mark.skipif(
    platform.is_windows(),
    reason="POSIX-specific: tests single-argument path handling",
)
def test_shell_command_path_with_spaces_is_single_argument(tmpdir):
    output = tmpdir.join("arg.txt")
    src_path = str(tmpdir.join("file with spaces.txt"))
    command = f"{sys.executable} -c \"import sys; open('{output}', 'w').write(sys.argv[1])\" ${{watch_src_path}}"
    trick = ShellCommandTrick(command, wait_for_process=True)
    trick.on_any_event(FileModifiedEvent(src_path))
    assert output.read() == src_path


def test_auto_restart_not_happening_on_file_opened_event(tmpdir, capfd):
    # FIXME: see issue #949, and find a way to better handle that scenario
    script = make_dummy_script(tmpdir, n=10)
    trick = AutoRestartTrick([sys.executable, script])
    captured = []
    trick.start()
    assert wait_for_marker_count(capfd, captured, "+++++ 0", 1), "initial process never started"
    trick.on_any_event(FileOpenedEvent("foo/bar.baz"))
    trick.on_any_event(FileOpenedEvent("foo/bar2.baz"))
    trick.on_any_event(FileOpenedEvent("foo/bar3.baz"))
    time.sleep(1)
    trick.stop()
    captured.append(capfd.readouterr().out)
    assert "".join(captured).splitlines(keepends=False).count("+++++ 0") == 1
    assert trick.restart_count == 0


@pytest.mark.flaky(max_runs=3, min_passes=1)
def test_auto_restart_on_file_change(tmpdir, capfd):
    """Simulate changing 3 files.

    Expect 3 restarts.
    """
    script = make_dummy_script(tmpdir, n=10)
    trick = AutoRestartTrick([sys.executable, script])
    captured = []
    try:
        trick.start()
        assert wait_for_marker_count(capfd, captured, "+++++ 0", 1), "initial process never started"
        trick.on_any_event(FileModifiedEvent("foo/bar.baz"))
        trick.on_any_event(FileModifiedEvent("foo/bar2.baz"))
        trick.on_any_event(FileModifiedEvent("foo/bar3.baz"))
        assert wait_for_marker_count(capfd, captured, "+++++ 0", 2), "restart never happened"
    finally:
        trick.stop()
    captured.append(capfd.readouterr().out)
    assert "".join(captured).splitlines(keepends=False).count("+++++ 0") >= 2
    assert trick.restart_count == 3


@pytest.mark.flaky(max_runs=3, min_passes=1)
def test_auto_restart_on_file_change_debounce(tmpdir, capfd):
    """Simulate changing 3 files quickly and then another change later.

    Expect 2 restarts due to debouncing.
    """
    # The script must outlive the test. `AutoRestartTrick` defaults to
    # `restart_on_command_exit=True`, so a child that reaches the end of its own
    # loop is restarted by `ProcessWatcher` and inflates `restart_count` -- a
    # restart the test never asked for. With `n=2` the child exits after ~2s,
    # which is inside the window this test runs in. See #973.
    script = make_dummy_script(tmpdir, n=10)
    trick = AutoRestartTrick([sys.executable, script], debounce_interval=0.5)
    captured = []
    try:
        trick.start()
        assert wait_for_marker_count(capfd, captured, "+++++ 0", 1), "initial process never started"
        # These three events must land inside a single debounce interval, so they
        # are dispatched without waiting on anything in between.
        trick.on_any_event(FileModifiedEvent("foo/bar.baz"))
        trick.on_any_event(FileModifiedEvent("foo/bar2.baz"))
        time.sleep(0.1)
        trick.on_any_event(FileModifiedEvent("foo/bar3.baz"))
        assert wait_for_marker_count(capfd, captured, "+++++ 0", 2), "debounced restart never happened"
        trick.on_any_event(FileModifiedEvent("foo/bar.baz"))
        assert wait_for_marker_count(capfd, captured, "+++++ 0", 3), "second restart never happened"
    finally:
        trick.stop()
    captured.append(capfd.readouterr().out)
    # Exactly 3 starts: the initial one, one for the debounced burst of three
    # events, and one for the single event after it. A fourth would mean the
    # burst was not debounced.
    assert "".join(captured).splitlines(keepends=False).count("+++++ 0") == 3
    assert trick.restart_count == 2


def test_auto_restart_debounce_interval_default():
    assert AutoRestartTrick(["true"]).debounce_interval == 0


def test_auto_restart_deprecated_debounce_interval_seconds_argument():
    with pytest.warns(DeprecationWarning, match="'debounce_interval_seconds' is deprecated") as record:
        trick = AutoRestartTrick(["true"], debounce_interval_seconds=0.5)
    assert trick.debounce_interval == 0.5
    # The warning points at the caller, not at watchdog.
    assert record[0].filename == __file__


def test_auto_restart_debounce_interval_and_deprecated_name_conflict():
    with pytest.raises(TypeError, match="Cannot pass both"):
        AutoRestartTrick(["true"], debounce_interval=0.5, debounce_interval_seconds=0.5)


def test_auto_restart_deprecated_debounce_interval_seconds_attribute():
    trick = AutoRestartTrick(["true"], debounce_interval=0.5)

    with pytest.warns(DeprecationWarning, match="'debounce_interval_seconds' is deprecated") as record:
        assert trick.debounce_interval_seconds == 0.5
    assert record[0].filename == __file__

    with pytest.warns(DeprecationWarning, match="'debounce_interval_seconds' is deprecated"):
        trick.debounce_interval_seconds = 2
    assert trick.debounce_interval == 2


def test_auto_restart_negative_debounce_interval():
    with pytest.raises(ValueError, match="debounce_interval must be non-negative"):
        AutoRestartTrick(["true"], debounce_interval=-1)
    with (
        pytest.warns(DeprecationWarning, match="'debounce_interval_seconds' is deprecated"),
        pytest.raises(ValueError, match="debounce_interval must be non-negative"),
    ):
        AutoRestartTrick(["true"], debounce_interval_seconds=-1)


@pytest.mark.flaky(max_runs=5, min_passes=1)
@pytest.mark.parametrize("restart_on_command_exit", [True, False])
def test_auto_restart_subprocess_termination(tmpdir, capfd, restart_on_command_exit):
    """Run auto-restart with a script that terminates in about 2 seconds.

    After 5 seconds, expect it to have been restarted at least once.
    """
    script = make_dummy_script(tmpdir, n=2)
    trick = AutoRestartTrick([sys.executable, script], restart_on_command_exit=restart_on_command_exit)
    trick.start()
    time.sleep(5)
    trick.stop()
    cap = capfd.readouterr()
    if restart_on_command_exit:
        assert cap.out.splitlines(keepends=False).count("+++++ 0") > 1
        assert trick.restart_count >= 1
    else:
        assert cap.out.splitlines(keepends=False).count("+++++ 0") == 1
        assert trick.restart_count == 0


def test_auto_restart_stop_does_not_leak_watcher_started_during_restart(tmpdir, monkeypatch):
    """A restart racing with ``stop()`` must not outlive the trick.

    ``_restart_process()`` is called on the watcher thread when
    ``restart_on_command_exit`` is set. If ``stop()`` runs while a restart is
    between its stopping-flag check and the creation of the replacement
    ``ProcessWatcher``, the new process and watcher used to be created after
    ``stop()`` had already joined the watcher it knew about, leaking both.
    See #1291.
    """
    script = make_dummy_script(tmpdir, n=30)
    trick = AutoRestartTrick([sys.executable, script])

    created_watchers = []
    real_process_watcher = ProcessWatcher

    class RecordingProcessWatcher(real_process_watcher):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            created_watchers.append(self)

    monkeypatch.setattr("watchdog.tricks.ProcessWatcher", RecordingProcessWatcher)

    real_popen = subprocess.Popen
    entered_popen = threading.Event()
    release_popen = threading.Event()
    block_next_popen = False

    def blocking_popen(*args, **kwargs):
        if block_next_popen:
            entered_popen.set()
            if not release_popen.wait(timeout=10):
                msg = "the test never released the blocked Popen()"
                raise AssertionError(msg)
        return real_popen(*args, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", blocking_popen)

    trick.start()
    block_next_popen = True

    restarter = threading.Thread(
        target=trick.on_any_event,
        args=(FileModifiedEvent("foo/bar.baz"),),
        name="racing-restart",
    )
    restarter.start()
    assert entered_popen.wait(timeout=10), "the restart never reached Popen()"

    stopper = threading.Thread(target=trick.stop, name="stopper")
    stopper.start()
    release_popen.set()
    stopper.join(timeout=10)
    restarter.join(timeout=10)

    try:
        assert not restarter.is_alive()
        assert not stopper.is_alive()
        assert trick.restart_count == 1
        assert trick.process is None
        assert trick.process_watcher is None
        # The leaked watcher thread is what the macOS teardown in #1291 caught.
        assert len(created_watchers) == 2
        assert all(not watcher.is_alive() for watcher in created_watchers)
    finally:
        if trick.process is not None:
            kill_process(trick.process.pid, 9)
        if trick.process_watcher is not None:
            trick.process_watcher.stop()
            trick.process_watcher.join()


def test_auto_restart_arg_parsing_basic():
    args = watchmedo.cli.parse_args(["auto-restart", "-d", ".", "--recursive", "--debug-force-polling", "cmd"])
    assert args.func is watchmedo.auto_restart
    assert args.command == "cmd"
    assert args.directories == ["."]
    assert args.recursive
    assert args.debug_force_polling


def test_auto_restart_arg_parsing():
    args = watchmedo.cli.parse_args(
        [
            "auto-restart",
            "-d",
            ".",
            "--kill-after",
            "12.5",
            "--debounce-interval=0.2",
            "cmd",
        ]
    )
    assert args.func is watchmedo.auto_restart
    assert args.command == "cmd"
    assert args.directories == ["."]
    assert args.kill_after == pytest.approx(12.5)
    assert args.debounce_interval == pytest.approx(0.2)


def test_auto_restart_events_echoed(tmpdir, caplog):
    script = make_dummy_script(tmpdir, n=2)

    with caplog.at_level(logging.INFO):
        trick = AutoRestartTrick([sys.executable, script])
        trick.on_any_event(FileOpenedEvent("foo/bar.baz"))
        trick.on_any_event(FileOpenedEvent("foo/bar2.baz"))
        trick.on_any_event(FileOpenedEvent("foo/bar3.baz"))

    records = [record.getMessage().strip() for record in caplog.get_records(when="call")]
    assert records == [
        "on_any_event(self=<AutoRestartTrick>, event=FileOpenedEvent(src_path='foo/bar.baz', dest_path='', event_type='opened', is_directory=False, is_synthetic=False))",  # noqa: E501
        "on_any_event(self=<AutoRestartTrick>, event=FileOpenedEvent(src_path='foo/bar2.baz', dest_path='', event_type='opened', is_directory=False, is_synthetic=False))",  # noqa: E501
        "on_any_event(self=<AutoRestartTrick>, event=FileOpenedEvent(src_path='foo/bar3.baz', dest_path='', event_type='opened', is_directory=False, is_synthetic=False))",  # noqa: E501
    ]


def test_logger_events_echoed(caplog):
    with caplog.at_level(logging.INFO):
        trick = LoggerTrick()
        trick.on_any_event(FileOpenedEvent("foo/bar.baz"))
        trick.on_any_event(FileOpenedEvent("foo/bar2.baz"))
        trick.on_any_event(FileOpenedEvent("foo/bar3.baz"))

    records = [record.getMessage().strip() for record in caplog.get_records(when="call")]
    assert records == [
        "on_any_event(self=<LoggerTrick>, event=FileOpenedEvent(src_path='foo/bar.baz', dest_path='', event_type='opened', is_directory=False, is_synthetic=False))",  # noqa: E501
        "on_any_event(self=<LoggerTrick>, event=FileOpenedEvent(src_path='foo/bar2.baz', dest_path='', event_type='opened', is_directory=False, is_synthetic=False))",  # noqa: E501
        "on_any_event(self=<LoggerTrick>, event=FileOpenedEvent(src_path='foo/bar3.baz', dest_path='', event_type='opened', is_directory=False, is_synthetic=False))",  # noqa: E501
    ]


def test_logger_events_lost_echoed(caplog):
    with caplog.at_level(logging.INFO):
        LoggerTrick().dispatch(EventsLostEvent("foo", is_directory=True))

    records = [record.getMessage().strip() for record in caplog.get_records(when="call")]
    assert records == [
        "on_events_lost(self=<LoggerTrick>, event=EventsLostEvent(src_path='foo', dest_path='', event_type='events_lost', is_directory=True, is_synthetic=False))",  # noqa: E501
    ]


@pytest.mark.parametrize(("verbosity", "events_logged"), [([], True), (["--quiet"], False), (["--verbose"], True)])
def test_log_events_at_cli_verbosity(caplog, monkeypatch, verbosity, events_logged):
    args = watchmedo.cli.parse_args(["log", *verbosity, "."])
    args.func = lambda args: LoggerTrick().on_any_event(FileOpenedEvent("foo/bar.baz"))
    monkeypatch.setattr(watchmedo.cli, "parse_args", lambda: args)

    with caplog.at_level(logging.DEBUG, logger="watchdog"):
        assert watchmedo.main() == 0

    records = [record.getMessage().strip() for record in caplog.records]
    expected = [
        "on_any_event(self=<LoggerTrick>, event=FileOpenedEvent(src_path='foo/bar.baz', dest_path='', event_type='opened', is_directory=False, is_synthetic=False))",  # noqa: E501
    ]
    assert records == (expected if events_logged else [])


def test_shell_command_arg_parsing():
    args = watchmedo.cli.parse_args(["shell-command", "--command='cmd'"])
    assert args.command == "'cmd'"
    assert args.shell_executable is None
    assert args.cwd is None

    args = watchmedo.cli.parse_args(["shell-command", "--command='cmd'", "-s", "/bin/bash", "-C", "/tmp"])
    assert args.command == "'cmd'"
    assert args.shell_executable == "/bin/bash"
    assert args.cwd == "/tmp"


@pytest.mark.parametrize(
    ("cmdline", "default_log_level"),
    [
        (["auto-restart", "-d", ".", "cmd"], "WARNING"),
        (["shell-command", "."], "WARNING"),
        (["tricks-from", "tricks.yaml"], "WARNING"),
        (["tricks", "tricks.yaml"], "WARNING"),
        (["tricks-generate-yaml"], "WARNING"),
        (["generate-tricks-yaml"], "WARNING"),
        (["log", "."], "INFO"),
    ],
)
@pytest.mark.parametrize(
    "verbosity",
    [
        ([], None),
        (["-q"], "ERROR"),
        (["--quiet"], "ERROR"),
        (["-v"], "INFO"),
        (["--verbose"], "INFO"),
        (["-vv"], "DEBUG"),
        (["-v", "-v"], "DEBUG"),
        (["--verbose", "-v"], "DEBUG"),
    ],
)
def test_valid_verbosity(cmdline, default_log_level, verbosity):
    (verbosity_cmdline_args, expected_log_level) = verbosity
    cmd = [cmdline[0], *verbosity_cmdline_args, *cmdline[1:]]
    args = watchmedo.cli.parse_args(cmd)
    log_level = watchmedo._get_log_level_from_args(args)  # noqa: SLF001
    assert log_level == (expected_log_level or default_log_level)


@pytest.mark.parametrize("cmdline", [["auto-restart", "-d", ".", "cmd"], ["log", "."]])
@pytest.mark.parametrize(
    "verbosity_cmdline_args",
    [
        ["-q", "-v"],
        ["-v", "-q"],
        ["-qq"],
        ["-q", "-q"],
        ["--quiet", "--quiet"],
        ["--quiet", "-q"],
        ["-vvv"],
        ["-vvvv"],
        ["-v", "-v", "-v"],
        ["-vv", "-v"],
        ["--verbose", "-vv"],
    ],
)
def test_invalid_verbosity(cmdline, verbosity_cmdline_args):
    cmd = [cmdline[0], *verbosity_cmdline_args, *cmdline[1:]]
    with pytest.raises((watchmedo.LogLevelError, SystemExit)):  # noqa: PT012
        args = watchmedo.cli.parse_args(cmd)
        watchmedo._get_log_level_from_args(args)  # noqa: SLF001


@pytest.mark.parametrize("command", ["tricks-from", "tricks"])
def test_tricks_from_file(command, tmp_path):
    tricks_file = tmp_path / "tricks.yaml"
    tricks_file.write_text(
        """
tricks:
- watchdog.tricks.LoggerTrick:
    patterns: ["**/*.py", "**/*.js"]
"""
    )
    args = watchmedo.cli.parse_args([command, str(tricks_file)])

    checkpoint = False

    def mocked_sleep(_):
        nonlocal checkpoint
        checkpoint = True
        raise WatchdogShutdownError

    with patch("time.sleep", mocked_sleep):
        watchmedo.tricks_from(args)
    assert checkpoint


def test_generated_tricks_yaml_can_be_loaded(tmp_path, capsys):
    tricks_file = tmp_path / "tricks.yaml"
    args = watchmedo.cli.parse_args(["generate-tricks-yaml", "watchdog.tricks.LoggerTrick"])
    watchmedo.tricks_generate_yaml(args)
    tricks_file.write_text(capsys.readouterr().out)

    config = watchmedo.load_config(str(tricks_file))
    observer = Mock(spec=BaseObserver)
    watchmedo.schedule_tricks(observer, config["tricks"], str(tmp_path), recursive=True)

    assert observer.schedule.call_count == 1
    handler = observer.schedule.call_args[0][0]
    assert isinstance(handler, LoggerTrick)
    assert handler.patterns == ["**/*.py", "**/*.js"]
    assert handler.ignore_patterns == ["**/version.py"]


def test_observe_with():
    observer = Mock(spec=BaseObserver)
    handler = FileSystemEventHandler()
    # Test multiple paths, with and without trailing slashes, including duplicates
    pathnames = ["/path/one", "/path/two/", "/path/three", "/path/one"]

    with patch("time.sleep", side_effect=WatchdogShutdownError):
        watchmedo.observe_with(observer, handler, pathnames, recursive=True)

    assert observer.schedule.call_count == 3
    observer.schedule.assert_any_call(handler, "/path/one", recursive=True)
    observer.schedule.assert_any_call(handler, "/path/two/", recursive=True)
    observer.schedule.assert_any_call(handler, "/path/three", recursive=True)
    assert observer.start.call_count == 1
    assert observer.stop.call_count == 1
    assert observer.join.call_count == 1


def test_schedule_tricks_returns_handlers(tmp_path):
    observer = Mock(spec=BaseObserver)
    tricks = [{"watchdog.tricks.LoggerTrick": {"patterns": ["**/*.py"]}}]

    handlers = watchmedo.schedule_tricks(observer, tricks, str(tmp_path), recursive=True)

    assert len(handlers) == 1
    assert isinstance(handlers[0], LoggerTrick)
    assert observer.schedule.call_args[0][0] is handlers[0]


def test_termination_signal_handlers_raise_and_restore():
    termination_signals = {signal.SIGTERM, signal.SIGINT}
    if hasattr(signal, "SIGHUP"):
        termination_signals.add(signal.SIGHUP)
    original_handlers = {signum: signal.getsignal(signum) for signum in termination_signals}

    try:
        with watchmedo._termination_signal_handlers():  # noqa: SLF001
            for signum in termination_signals:
                assert signal.getsignal(signum) is not original_handlers[signum]
            handler = signal.getsignal(signal.SIGTERM)
            assert callable(handler)
            with pytest.raises(WatchdogShutdownError):
                handler(signal.SIGTERM, None)
            # A requested shutdown neuters the signals so the cleanup
            # cannot be interrupted by a second signal.
            for signum in termination_signals:
                assert signal.getsignal(signum) is signal.SIG_IGN
    finally:
        for signum, original_handler in original_handlers.items():
            signal.signal(signum, original_handler)

    # Without a shutdown request, the previous handlers are restored.
    with watchmedo._termination_signal_handlers():  # noqa: SLF001
        pass
    for signum in termination_signals:
        assert signal.getsignal(signum) is original_handlers[signum]


def test_tricks_from_starts_and_stops_auto_restart_trick(tmp_path, capfd):
    """Regression test for #609: tricks-from must manage the trick lifecycle.

    An AutoRestartTrick loaded from a tricks file was never started (its
    subprocess only appeared on the first matching event) and never stopped,
    so terminating watchmedo left the subprocess running as an orphan.
    """
    script = make_dummy_script(tmp_path, n=10)
    tricks_file = tmp_path / "tricks.yaml"
    tricks_file.write_text(
        "tricks:\n"
        "- watchdog.tricks.AutoRestartTrick:\n"
        f"    command: [{sys.executable!r}, {script!r}]\n"
        '    patterns: ["**/*.py"]\n'
    )
    args = watchmedo.cli.parse_args(["tricks-from", str(tricks_file)])

    scheduled_handlers = []
    real_schedule_tricks = watchmedo.schedule_tricks

    def recording_schedule_tricks(*call_args, **call_kwargs):
        handlers = real_schedule_tricks(*call_args, **call_kwargs)
        scheduled_handlers.extend(handlers)
        return handlers

    real_sleep = time.sleep
    subprocess_was_running = False

    def mocked_sleep(seconds):
        nonlocal subprocess_was_running
        if seconds == 1:
            # The main loop is running: the trick subprocess must already
            # have been started by tricks-from.
            real_sleep(1.5)
            handler = scheduled_handlers[0]
            subprocess_was_running = handler.process is not None and handler.process.poll() is None
            raise WatchdogShutdownError
        real_sleep(seconds)

    with (
        patch.object(watchmedo, "schedule_tricks", recording_schedule_tricks),
        patch("time.sleep", mocked_sleep),
    ):
        watchmedo.tricks_from(args)

    assert subprocess_was_running
    handler = scheduled_handlers[0]
    assert isinstance(handler, AutoRestartTrick)
    assert handler.process is None
    cap = capfd.readouterr()
    assert "+++++ 0" in cap.out
    assert "+++++ 9" not in cap.out  # the subprocess was stopped, not orphaned
