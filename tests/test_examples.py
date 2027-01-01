from __future__ import annotations

import importlib.util
import sqlite3
from contextlib import closing
from pathlib import Path
from queue import Queue
from unittest.mock import patch

import pytest

from watchdog.events import FileModifiedEvent, FileMovedEvent

EXAMPLES_DIR = Path("docs/source/examples")
EXAMPLES = [str(p) for p in sorted(EXAMPLES_DIR.glob("*.py")) if p.name != "__init__.py"]
CONFIG_EXAMPLES = [str(p) for p in sorted(EXAMPLES_DIR.glob("*tricks*")) if p.suffix in {".yaml", ".yml", ".json"}]


@pytest.mark.parametrize("script_path", EXAMPLES)
def test_example(script_path: str, tmp_path: Path) -> None:
    # Mock sys.argv to supply the path parameter, and time.sleep to exit the loop
    watched_directory = tmp_path.resolve()
    if Path(script_path).name == "log_reports.py":
        (watched_directory / "one.log").write_bytes(b"INFO start\nERROR failure\n")
    with patch("sys.argv", [script_path, str(watched_directory)]), patch("time.sleep", side_effect=KeyboardInterrupt):
        # Load and execute the module dynamically
        spec = importlib.util.spec_from_file_location("example_module", script_path)
        assert spec is not None
        assert spec.loader is not None
        module = importlib.util.module_from_spec(spec)

        # This will run the script, trigger KeyboardInterrupt, and run the finally block
        with pytest.raises(KeyboardInterrupt):
            spec.loader.exec_module(module)

    if Path(script_path).name == "single_file.py":
        event = FileModifiedEvent(str(watched_directory / "example.txt"))
        with patch.object(module.logger, "info") as log:
            module.event_handler.dispatch(event)
        log.assert_called_once_with(event)
    elif Path(script_path).name == "log_reports.py":
        with closing(sqlite3.connect(watched_directory / "reports.sqlite")) as db:
            assert db.execute("SELECT * FROM reports").fetchall() == [("one.log", 2, 1)]
            pending = watched_directory / "two.part"
            pending.write_bytes(b"INFO finished\n")
            module.report_missing(watched_directory, db)
            assert db.execute("SELECT * FROM reports").fetchall() == [("one.log", 2, 1)]
            second = pending.rename(watched_directory / "two.log")
            module.changed.clear()
            module.event_handler.dispatch(FileMovedEvent(str(pending), str(second)))
            assert module.changed.is_set()
            module.report_missing(watched_directory, db)
            module.report_missing(watched_directory, db)
            assert db.execute("SELECT * FROM reports ORDER BY name").fetchall() == [
                ("one.log", 2, 1),
                ("two.log", 1, 0),
            ]
    elif Path(script_path).name == "callable_event_handler.py":
        event = FileModifiedEvent(str(watched_directory / "example.txt"))
        with patch.object(module.logger, "info") as log:
            module.event_handler.dispatch(event)
        log.assert_called_once_with("%s", event)

        events: Queue[FileModifiedEvent] = Queue()
        handler = module.CallableEventHandler(events.put)
        handler.dispatch(event)
        assert events.get_nowait() is event
        assert events.empty()

        watch = module.observer.schedule(handler, str(watched_directory))
        module.observer.remove_handler_for_watch(handler, watch)
        module.observer.add_handler_for_watch(handler, watch)
        module.observer.unschedule(watch)


@pytest.mark.parametrize("config_path", CONFIG_EXAMPLES)
def test_tricks_example(config_path: str) -> None:
    # Skip if import PyYAML failed. PyYAML missing possible because
    # watchdog installed without watchmedo. See Installation section.
    if config_path.endswith((".yaml", ".yml")):
        pytest.importorskip("yaml")

    from watchdog import watchmedo
    from watchdog.utils import WatchdogShutdownError

    args = watchmedo.cli.parse_args(["tricks-from", config_path])
    with patch("time.sleep", side_effect=WatchdogShutdownError):
        watchmedo.tricks_from(args)
