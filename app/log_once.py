"""Log a recurring failure once, not on every retry.

The keep-warm loop (app/brain/warmup.py) retries every bot's MCP servers and
Cal.com session every few minutes, forever. A server that is simply down — a
dev demo server not running, a revoked grant waiting on a person — used to
print the same multi-screen traceback on every pass, burying everything else.

Rule: the first failure is a one-line WARNING naming the cause; repeats are
DEBUG (with the traceback, for `LOG_LEVEL=DEBUG`); the first success after a
failure is one INFO line saying it recovered. State is per process and keyed
by whatever identifies the failing thing (bot + server), never by message.
"""

from __future__ import annotations

import logging

_failing: set[str] = set()


def cause(exc: BaseException) -> str:
    """`Type: message` of the innermost real error.

    The mcp SDK raises from inside an anyio task group, so the useful error
    ("ConnectError: All connection attempts failed") sits inside an
    ExceptionGroup whose own text says only "unhandled errors in a TaskGroup".
    """
    while isinstance(exc, BaseExceptionGroup) and exc.exceptions:
        exc = exc.exceptions[0]
    text = str(exc)
    return f"{type(exc).__name__}: {text}" if text else type(exc).__name__


def failed(logger: logging.Logger, key: str, message: str, *args: object) -> None:
    if key in _failing:
        logger.debug(message, *args, exc_info=True)
        return
    _failing.add(key)
    logger.warning(message + " (repeats are logged at DEBUG until it recovers)", *args)


def recovered(logger: logging.Logger, key: str, message: str, *args: object) -> None:
    if key in _failing:
        _failing.discard(key)
        logger.info(message, *args)


def reset_log_once() -> None:
    """Test hook — state is process-global."""
    _failing.clear()
