"""Background thread that runs MandateGateway.cleanup() (nonce pruning + order sweeper) every few minutes.

Started by the web server (FastAPI lifespan) and the MCP server, since either may run
alone. Running it in several processes at once is fine: every order change is
conditional on the status it read, so two sweepers can't both act on the same order.
An error in one pass is logged and the job keeps going.
"""
from __future__ import annotations

import logging
import threading
from collections.abc import Callable

from .gateway import MandateGateway

log = logging.getLogger(__name__)


class CleanupJob:
    def __init__(self, gateway: Callable[[], MandateGateway], interval_seconds: float) -> None:
        self._gateway = gateway  # called on each pass, so the gateway is built lazily
        self.interval = interval_seconds
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def run_once(self) -> dict | None:
        try:
            result = self._gateway().cleanup()
        except Exception:  # never let housekeeping kill the thread
            log.exception("cleanup pass failed")
            return None
        if any(result.values()):
            log.info("cleanup: %s", result)
        return result

    def start(self) -> None:
        if self.interval <= 0 or self._thread is not None:
            return
        self._thread = threading.Thread(target=self._loop, name="mandate-cleanup", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5)
            self._thread = None

    def _loop(self) -> None:
        while True:
            self.run_once()
            if self._stop.wait(self.interval):
                return
