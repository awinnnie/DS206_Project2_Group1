"""File and console logging with the current pipeline execution ID."""

import logging
from contextvars import ContextVar
from pathlib import Path


LOG_FILE = Path(__file__).resolve().parent / "logs" / "logs_dimensional_data_pipeline.txt"
_LOG_FORMAT = "%(asctime)s | %(levelname)s | execution_id=%(execution_id)s | %(name)s | %(message)s"
_execution_id: ContextVar[str | None] = ContextVar("execution_id", default=None)


class _ExecutionFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        execution_id = getattr(record, "execution_id", None) or _execution_id.get()
        if execution_id is None:
            return False
        record.execution_id = execution_id
        return True


def get_logger(
    execution_id: str,
    name: str = "dimensional_data_pipeline",
    log_file: str | Path = LOG_FILE,
    level: int = logging.INFO,
) -> logging.LoggerAdapter:
    """Configure project logging and bind the run ID for helper and task logs."""
    path = Path(log_file).resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    root = logging.getLogger()
    current_handlers = [
        handler for handler in root.handlers
        if any(isinstance(log_filter, _ExecutionFilter) for log_filter in handler.filters)
    ]

    if not any(
        isinstance(handler, logging.FileHandler) and handler.baseFilename == str(path)
        for handler in current_handlers
    ):
        file_handler = logging.FileHandler(path, encoding="utf-8")
        stream_handler = logging.StreamHandler()
        for handler in current_handlers:
            root.removeHandler(handler)
            handler.close()
        current_handlers = [file_handler, stream_handler]
        for handler in current_handlers:
            handler.setFormatter(logging.Formatter(_LOG_FORMAT))
            handler.addFilter(_ExecutionFilter())
            root.addHandler(handler)

    for handler in current_handlers:
        handler.setLevel(level)
    if root.level > level:
        root.setLevel(level)

    _execution_id.set(execution_id)
    return logging.LoggerAdapter(logging.getLogger(name), {"execution_id": execution_id})
