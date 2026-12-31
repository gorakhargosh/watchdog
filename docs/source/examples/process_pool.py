from __future__ import annotations

import hashlib
import logging
import sys
import time
from concurrent.futures import Future, ProcessPoolExecutor
from pathlib import Path

from watchdog.events import FileCreatedEvent, FileModifiedEvent, FileSystemEventHandler
from watchdog.observers import Observer

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


def checksum(path: str) -> tuple[str, str]:
    """Compute a file checksum. This runs in a worker process."""
    digest = hashlib.sha256()
    with Path(path).open("rb") as file:
        for chunk in iter(lambda: file.read(1024 * 1024), b""):
            digest.update(chunk)
    return path, digest.hexdigest()


def log_result(future: Future[tuple[str, str]]) -> None:
    """Log the checksum, or the error if the file disappeared meanwhile."""
    try:
        path, digest = future.result()
    except OSError as error:
        logger.warning("Could not process file: %s", error)
    else:
        logger.info("%s  %s", digest, path)


class ProcessPoolEventHandler(FileSystemEventHandler):
    """Offload CPU-heavy work so the observer thread stays responsive."""

    def __init__(self, pool: ProcessPoolExecutor) -> None:
        self.pool = pool

    def on_created(self, event: FileCreatedEvent) -> None:
        self._submit(event)

    def on_modified(self, event: FileModifiedEvent) -> None:
        self._submit(event)

    def _submit(self, event: FileCreatedEvent | FileModifiedEvent) -> None:
        if not event.is_directory:
            future = self.pool.submit(checksum, event.src_path)
            future.add_done_callback(log_result)


path = sys.argv[1] if len(sys.argv) > 1 else "."

pool = ProcessPoolExecutor()
event_handler = ProcessPoolEventHandler(pool)
observer = Observer()
observer.schedule(event_handler, path, recursive=True)
observer.start()
try:
    while True:
        time.sleep(1)
finally:
    observer.stop()
    observer.join()
    pool.shutdown()
