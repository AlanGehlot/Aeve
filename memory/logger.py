import logging
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

#: One file handler shared by every Aeve logger. The console handler was the
#: only sink before, which meant every diagnostic line — triage decisions,
#: cache-manager choices, retrieval reasoning, API failures — lived solely in
#: a terminal window and was gone the moment it scrolled or closed. Debugging
#: a bad run meant asking the user to screenshot their own console.
_FILE_HANDLER = None
_FILE_HANDLER_FAILED = False


def _file_handler():
    global _FILE_HANDLER, _FILE_HANDLER_FAILED
    if _FILE_HANDLER is not None or _FILE_HANDLER_FAILED:
        return _FILE_HANDLER
    try:
        # Write next to the perf reports (os.getcwd()/logs, e.g. D:\Aeve\logs) --
        # the app's own working dir, which is what the user opens and what a
        # connected folder can reach. The old target, Path.home()/.aeve/logs, was
        # frequently a different drive than the app, so aeve.log was stranded
        # where nobody looked. Fall back to home/.aeve/logs if cwd/logs fails.
        import os
        try:
            logs = Path(os.getcwd()) / "logs"
            logs.mkdir(parents=True, exist_ok=True)
        except Exception:
            logs = Path.home() / ".aeve" / "logs"
            logs.mkdir(parents=True, exist_ok=True)
        handler = RotatingFileHandler(logs / "aeve.log", maxBytes=5 * 1024 * 1024,
                                      backupCount=2, encoding="utf-8")
        handler.setLevel(logging.DEBUG)
        handler.setFormatter(logging.Formatter(
            "%(asctime)s | %(levelname)-8s | %(name)-24s | %(message)s"))
        _FILE_HANDLER = handler
    except OSError:
        # unwritable home dir — console-only, as before
        _FILE_HANDLER_FAILED = True
    return _FILE_HANDLER


def get_logger(name: str) -> logging.Logger:
    logger = logging.getLogger(name)

    # Only configure if it doesn't already have handlers
    if not logger.handlers:
        logger.setLevel(logging.DEBUG)

        # Create console handler with formatting
        ch = logging.StreamHandler(sys.stdout)
        ch.setLevel(logging.DEBUG)

        formatter = logging.Formatter(
            '%(asctime)s | %(levelname)-8s | %(name)-15s | %(message)s',
            datefmt='%H:%M:%S'
        )
        ch.setFormatter(formatter)
        logger.addHandler(ch)

        fh = _file_handler()
        if fh is not None:
            logger.addHandler(fh)

    return logger
