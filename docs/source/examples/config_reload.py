from __future__ import annotations

import json
import logging
import sys
import time
from pathlib import Path

from watchdog.events import FileSystemEvent, FileSystemEventHandler
from watchdog.observers import Observer

logging.basicConfig(level=logging.INFO, format="%(message)s")
logger = logging.getLogger(__name__)


class ConfigReloader(FileSystemEventHandler):
    """Reload a JSON config file, keeping the last valid version on error."""

    def __init__(self, config_path: Path) -> None:
        self.config_path = config_path
        self.config: dict = {}
        self.reload()

    def reload(self) -> None:
        try:
            loaded = json.loads(self.config_path.read_text())
        except (OSError, json.JSONDecodeError) as error:
            # Never fail silently: say what broke, keep serving the old config.
            logger.warning("Keeping previous config, reload failed: %s", error)
            return
        if not isinstance(loaded, dict):
            logger.warning("Keeping previous config, top level is not an object")
            return
        self.config = loaded
        logger.info("Config loaded: %s", self.config)

    def on_any_event(self, event: FileSystemEvent) -> None:
        # Editors often save atomically (write temp file, rename over the
        # config), which arrives as a moved event with the config as dest.
        paths = {event.src_path, getattr(event, "dest_path", "")}
        # Ignore opened/closed events: reading the config in reload() would
        # otherwise trigger itself in an endless loop.
        if event.event_type in {"created", "modified", "moved"} and str(self.config_path) in paths:
            self.reload()


path = Path(sys.argv[1] if len(sys.argv) > 1 else ".").resolve()
config_name = sys.argv[2] if len(sys.argv) > 2 else "config.json"
event_handler = ConfigReloader(path / config_name)
observer = Observer()
observer.schedule(event_handler, str(path), recursive=False)
observer.start()
try:
    while True:
        time.sleep(1)
finally:
    observer.stop()
    observer.join()
