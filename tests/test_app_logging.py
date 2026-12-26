import logging

import app_logging


def _close_handlers(logger):
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        handler.close()


def test_configure_file_logging_writes_warning(tmp_path):
    logger = logging.getLogger("clipboard-test-warning")
    _close_handlers(logger)
    try:
        path = app_logging.configure_file_logging(logger, tmp_path)
        logger.warning("test warning")
        for handler in logger.handlers:
            handler.flush()

        assert path.name == app_logging.LOG_FILENAME
        assert "test warning" in path.read_text(encoding="utf-8")
    finally:
        _close_handlers(logger)


def test_configure_file_logging_rotates_and_avoids_duplicate_handlers(tmp_path):
    logger = logging.getLogger("clipboard-test-rotation")
    _close_handlers(logger)
    try:
        first = app_logging.configure_file_logging(
            logger,
            tmp_path,
            max_bytes=80,
            backup_count=1,
        )
        second = app_logging.configure_file_logging(logger, tmp_path)
        for index in range(8):
            logger.warning("rotation message %s %s", index, "x" * 30)
        for handler in logger.handlers:
            handler.flush()

        assert first == second
        assert len(logger.handlers) == 1
        assert (tmp_path / f"{app_logging.LOG_FILENAME}.1").exists()
    finally:
        _close_handlers(logger)
