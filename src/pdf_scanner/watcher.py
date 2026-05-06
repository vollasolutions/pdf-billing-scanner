"""
File system watcher for the inbox directory.

Uses watchdog with macOS FSEvents for efficient, event-driven watching
(no polling). When a new PDF is detected, it waits for the file to finish
writing (scanner may take a few seconds) before handing it to the pipeline.

Processing runs in a thread pool so slow LLM calls don't block the watcher.
"""

import logging
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from watchdog.events import FileCreatedEvent, FileMovedEvent, FileSystemEventHandler
from watchdog.observers.fsevents import FSEventsObserver as Observer

from pdf_scanner.pipeline import Pipeline

log = logging.getLogger(__name__)

# How long to wait between file-size stability checks (seconds)
_STABILITY_POLL_INTERVAL = 0.25
# Max iterations to poll for stability (20 × 0.25s = 5 seconds max wait)
_STABILITY_MAX_POLLS = 20


class PDFHandler(FileSystemEventHandler):
    """
    Watchdog event handler that triggers pipeline processing for new PDFs.

    A set of in-flight paths prevents a single file from being processed
    more than once (FSEvents can fire multiple events for one file).
    """

    def __init__(self, pipeline: Pipeline, executor: ThreadPoolExecutor):
        super().__init__()
        self.pipeline = pipeline
        self.executor = executor
        self._in_flight: set[str] = set()

    def on_created(self, event: FileCreatedEvent) -> None:
        self._maybe_enqueue(event.src_path)

    def on_moved(self, event: FileMovedEvent) -> None:
        # Handles files "moved" into the inbox (e.g. from a temp location)
        self._maybe_enqueue(event.dest_path)

    def _maybe_enqueue(self, path_str: str) -> None:
        path = Path(path_str)

        if path.is_dir():
            return
        if path.suffix.lower() != ".pdf":
            return
        if path.name.startswith("."):
            return  # ignore macOS metadata files (.DS_Store, ._filename)
        if path_str in self._in_flight:
            log.debug("Already processing %s, skipping duplicate event", path.name)
            return

        self._in_flight.add(path_str)
        log.debug("Enqueuing %s for processing", path.name)
        self.executor.submit(self._wait_and_process, path, path_str)

    def _wait_and_process(self, path: Path, path_str: str) -> None:
        """
        Wait until the file stops growing (scanner finished writing),
        then hand it off to the pipeline.
        """
        try:
            if not self._wait_for_stable(path):
                log.warning(
                    "File %s disappeared or never stabilised, skipping",
                    path.name,
                )
                return

            self.pipeline.process(path)
        finally:
            self._in_flight.discard(path_str)

    def _wait_for_stable(self, path: Path) -> bool:
        """
        Poll file size until it stops changing. Returns True if the file
        exists and has a stable non-zero size, False if it disappears.
        """
        prev_size = -1
        for _ in range(_STABILITY_MAX_POLLS):
            time.sleep(_STABILITY_POLL_INTERVAL)
            try:
                size = path.stat().st_size
            except FileNotFoundError:
                return False

            if size == prev_size and size > 0:
                log.debug("File %s stable at %d bytes", path.name, size)
                return True
            prev_size = size

        # Timed out waiting — file may still be writing, but proceed anyway
        log.warning(
            "Stability timeout for %s (last size=%d), proceeding",
            path.name,
            prev_size,
        )
        return prev_size > 0


class Watcher:
    """
    Manages the FSEvents observer lifecycle and thread pool.
    """

    def __init__(self, cfg: dict):
        self.inbox = cfg["paths"]["inbox"]
        self.pipeline = Pipeline(cfg)
        self.executor = ThreadPoolExecutor(
            max_workers=2,
            thread_name_prefix="pdf-worker",
        )
        self.observer = Observer()

    def start(self) -> None:
        """Start watching. Blocks until stop() is called."""
        handler = PDFHandler(self.pipeline, self.executor)
        self.observer.schedule(handler, self.inbox, recursive=False)
        self.observer.start()
        log.info("FSEvents watcher started on %s", self.inbox)

        try:
            self.observer.join()
        except KeyboardInterrupt:
            self.stop()

    def stop(self) -> None:
        """Stop the watcher and wait for in-flight tasks to finish."""
        log.info("Stopping watcher...")
        self.observer.stop()
        self.observer.join()
        self.executor.shutdown(wait=True)
        log.info("Watcher stopped")
