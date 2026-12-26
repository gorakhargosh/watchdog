from __future__ import annotations

import logging
import os
import sys
import time
from typing import TYPE_CHECKING

from watchdog.events import FileSystemEventHandler
from watchdog.observers import Observer

if TYPE_CHECKING:
    from watchdog.events import FileClosedEvent, FileCreatedEvent, FileModifiedEvent, FileMovedEvent

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


class SaveEventHandler(FileSystemEventHandler):
    def __init__(self, filename: str, *, close_events: bool) -> None:
        self.filename = os.path.normcase(os.path.abspath(filename))
        self.close_events = close_events

    def saved(self, path: bytes | str) -> None:
        if os.path.normcase(os.path.abspath(os.fsdecode(path))) == self.filename:
            logger.info("Save-like event for %s", self.filename)

    def on_closed(self, event: FileClosedEvent) -> None:
        if self.close_events:
            self.saved(event.src_path)

    def on_created(self, event: FileCreatedEvent) -> None:
        if not event.is_directory and not self.close_events:
            self.saved(event.src_path)

    def on_modified(self, event: FileModifiedEvent) -> None:
        if not event.is_directory and not self.close_events:
            self.saved(event.src_path)

    def on_moved(self, event: FileMovedEvent) -> None:
        if not event.is_directory:
            self.saved(event.dest_path)


filename = sys.argv[2] if len(sys.argv) > 2 else "example.txt"
directory = sys.argv[1]
observer = Observer()
# Inotify provides a separate close-after-write event. Other backends do not.
close_events = type(observer).__module__ == "watchdog.observers.inotify"
event_handler = SaveEventHandler(os.path.join(directory, filename), close_events=close_events)
observer.schedule(event_handler, directory)
observer.start()
try:
    while True:
        time.sleep(1)
finally:
    observer.stop()
    observer.join()
