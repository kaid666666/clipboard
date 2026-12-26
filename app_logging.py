from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path


LOG_FILENAME = "clipboard_logger_errors.log"


def configure_file_logging(
    logger: logging.Logger,
    directory: str | Path,
    *,
    max_bytes: int = 512 * 1024,
    backup_count: int = 2,
) -> Path:
    log_path = Path(directory) / LOG_FILENAME
    resolved_path = str(log_path.resolve())

    for handler in logger.handlers:
        if getattr(handler, "baseFilename", None) == resolved_path:
            return log_path

    handler = RotatingFileHandler(
        log_path,
        maxBytes=max_bytes,
        backupCount=backup_count,
        encoding="utf-8",
    )
    handler.setLevel(logging.WARNING)
    handler.setFormatter(
        logging.Formatter("%(asctime)s %(levelname)s %(threadName)s %(message)s")
    )
    logger.setLevel(logging.WARNING)
    logger.addHandler(handler)
    logger.propagate = False
    return log_path
