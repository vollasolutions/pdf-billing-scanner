"""
Entry point for the PDF scanner pipeline.
Loads configuration, sets up logging, and starts the file watcher.
"""

import logging
import signal
import sys
import tomllib
from logging.handlers import RotatingFileHandler
from pathlib import Path

DEFAULT_CONFIG = Path(__file__).parent.parent.parent / "config.toml"


def load_config(path: Path) -> dict:
    with open(path, "rb") as f:
        return tomllib.load(f)


def setup_logging(log_path: str) -> None:
    log_file = Path(log_path)
    log_file.parent.mkdir(parents=True, exist_ok=True)

    level = logging.DEBUG if __import__("os").getenv("PDF_SCANNER_DEBUG") else logging.INFO

    root = logging.getLogger()
    root.setLevel(level)

    fmt = logging.Formatter(
        "%(asctime)s %(levelname)-8s %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    fh = RotatingFileHandler(log_file, maxBytes=10 * 1024 * 1024, backupCount=5)
    fh.setFormatter(fmt)
    root.addHandler(fh)

    sh = logging.StreamHandler(sys.stderr)
    sh.setFormatter(fmt)
    root.addHandler(sh)


def ensure_dirs(cfg: dict) -> None:
    for key in ("inbox", "processed", "holding"):
        Path(cfg["paths"][key]).mkdir(parents=True, exist_ok=True)


def main() -> None:
    # Allow an alternate config path via environment variable
    config_path_env = __import__("os").getenv("PDF_SCANNER_CONFIG")
    config_path = Path(config_path_env) if config_path_env else DEFAULT_CONFIG

    cfg = load_config(config_path)
    setup_logging(cfg["paths"]["logs"])

    log = logging.getLogger(__name__)
    log.info("PDF Scanner starting up (config: %s)", config_path)

    ensure_dirs(cfg)

    # Import here so logging is configured first
    from pdf_scanner.watcher import Watcher

    watcher = Watcher(cfg)

    def handle_shutdown(sig, frame):
        log.info("Received signal %s, shutting down...", sig)
        watcher.stop()
        sys.exit(0)

    signal.signal(signal.SIGTERM, handle_shutdown)
    signal.signal(signal.SIGINT, handle_shutdown)

    log.info("Watching for PDFs in: %s", cfg["paths"]["inbox"])
    watcher.start()  # blocks until stopped
