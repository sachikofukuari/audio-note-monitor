"""Structured rotating file logging and uncaught exception hooks."""

from __future__ import annotations

import logging
import sys
import threading
from logging.handlers import RotatingFileHandler

from .paths import LOG_PATH, ensure_dirs

_CONFIGURED = False


def setup_logging(level: int = logging.INFO) -> logging.Logger:
    """Configure rotating file logs and global exception hooks."""
    global _CONFIGURED
    root = logging.getLogger()
    if _CONFIGURED:
        return root

    ensure_dirs()
    root.setLevel(level)

    fmt = logging.Formatter(
        "%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    try:
        fh = RotatingFileHandler(
            LOG_PATH,
            maxBytes=2 * 1024 * 1024,
            backupCount=3,
            encoding="utf-8",
        )
        fh.setLevel(level)
        fh.setFormatter(fmt)
        root.addHandler(fh)
    except Exception:
        pass

    def _sys_excepthook(exc_type, exc_value, exc_tb) -> None:
        if issubclass(exc_type, KeyboardInterrupt):
            sys.__excepthook__(exc_type, exc_value, exc_tb)
            return
        root.critical(
            "Uncaught exception",
            exc_info=(exc_type, exc_value, exc_tb),
        )
        try:
            sys.__excepthook__(exc_type, exc_value, exc_tb)
        except Exception:
            pass

    def _thread_excepthook(args: threading.ExceptHookArgs) -> None:
        if args.exc_type is not None and issubclass(args.exc_type, SystemExit):
            return
        tname = getattr(args.thread, "name", "unknown") if args.thread else "unknown"
        root.error(
            "Uncaught thread exception in '%s'",
            tname,
            exc_info=(args.exc_type, args.exc_value, args.exc_traceback),
        )

    sys.excepthook = _sys_excepthook
    threading.excepthook = _thread_excepthook
    _CONFIGURED = True
    root.info("Audio Note Monitor logging initialized")
    return root
