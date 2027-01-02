"""Summarize completed log files in a private directory, one worker per directory."""

from __future__ import annotations

import logging
import sqlite3
import sys
import time
from contextlib import closing
from pathlib import Path
from threading import Event

from watchdog.events import FileCreatedEvent, FileMovedEvent, FileSystemEvent, PatternMatchingEventHandler
from watchdog.observers import Observer

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)
changed = Event()


class LogHandler(PatternMatchingEventHandler):
    def on_any_event(self, event: FileSystemEvent) -> None:
        changed.set()


def report_missing(directory: Path, db: sqlite3.Connection) -> None:
    for path in directory.glob("*.log"):
        if path.is_symlink() or not path.is_file():
            continue
        if db.execute("SELECT 1 FROM reports WHERE name = ?", (path.name,)).fetchone():
            continue

        lines = errors = 0
        with path.open("rb") as stream:
            for line in stream:
                lines += 1
                errors += line.startswith(b"ERROR ")

        # The result itself records completion. A restart can repeat an unfinished count.
        with db:
            db.execute("INSERT INTO reports VALUES (?, ?, ?)", (path.name, lines, errors))
        logger.info("%s: %d lines, %d errors", path.name, lines, errors)


inbox = Path(sys.argv[1])
event_handler = LogHandler(patterns=["**/*.log"], ignore_directories=True)
observer = Observer()
observer.schedule(event_handler, inbox, event_filter=[FileCreatedEvent, FileMovedEvent])

with closing(sqlite3.connect(inbox / "reports.sqlite")) as connection:
    connection.execute("CREATE TABLE IF NOT EXISTS reports (name TEXT PRIMARY KEY, lines INTEGER, errors INTEGER)")
    observer.start()
    try:
        # Check once at startup and periodically in case a notification was missed.
        next_scan = time.monotonic()
        while True:
            if changed.is_set() or time.monotonic() >= next_scan:
                changed.clear()  # A file arriving during the scan will request another pass.
                report_missing(inbox, connection)
                next_scan = time.monotonic() + 60
            time.sleep(1)
    finally:
        observer.stop()
        observer.join()
