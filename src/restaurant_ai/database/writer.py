"""Background database writer (Module 3.1, plan §4.2 "Writer" thread).

The pipeline never waits for the disk: it puts jobs on a queue and a dedicated thread
applies them to its own ``Repository`` (SQLite connections belong to one thread).
Jobs run in submission order, so events stay in time order.

* ``append(event)`` is fire-and-forget (the ``EventStore`` interface of 2.10). A failed
  write is logged and counted (``failures``), never raised into the pipeline.
* ``submit(fn)`` returns a ``Future``; ``call(fn)`` waits for it (start-up: register
  the camera and layout, load the snapshot).
* ``close()`` drains the queue, then closes the connection.
"""

from __future__ import annotations

import logging
import queue
import threading
import time
from collections.abc import Callable
from concurrent.futures import Future
from pathlib import Path
from types import TracebackType
from typing import Any, TypeVar

from restaurant_ai.database.repository import Repository

logger = logging.getLogger(__name__)

T = TypeVar("T")
_Job = tuple[Callable[[Repository], Any], "Future[Any] | None"]


class DatabaseWriter:
    def __init__(self, path: Path | str, *, name: str = "db-writer") -> None:
        self.path = path
        self.run_id: str | None = None
        self.config_version_id: int | None = None
        self.failures = 0
        self.last_error: str | None = None
        self.written = 0
        self.job_ms: list[float] = []
        self._queue: queue.Queue[_Job | None] = queue.Queue()
        self._closed = False
        ready: Future[None] = Future()
        self._thread = threading.Thread(target=self._run, args=(ready,), name=name, daemon=True)
        self._thread.start()
        ready.result(timeout=30)  # raises if the database cannot be opened

    # ------------------------------------------------------------------ public

    def submit(self, fn: Callable[[Repository], T]) -> Future[T]:
        if self._closed:
            raise RuntimeError("database writer is closed")
        future: Future[T] = Future()
        self._queue.put((fn, future))
        return future

    def call(self, fn: Callable[[Repository], T], timeout: float = 30.0) -> T:
        return self.submit(fn).result(timeout=timeout)

    def append(self, event: dict[str, Any]) -> None:
        """Store an event without waiting (tagged with the current run and layout)."""
        run_id, version = self.run_id, self.config_version_id
        self._put(lambda r: r.insert_event(event, run_id=run_id, config_version_id=version))

    def defer(self, fn: Callable[[Repository], Any]) -> None:
        """Fire-and-forget job: failures are logged and counted."""
        self._put(fn)

    @property
    def pending(self) -> int:
        return self._queue.qsize()

    def flush(self, timeout: float = 30.0) -> None:
        """Wait until every job submitted so far has run."""
        self.call(lambda _: None, timeout=timeout)

    def close(self, timeout: float = 60.0) -> None:
        if self._closed:
            return
        self._closed = True
        self._queue.put(None)
        self._thread.join(timeout)
        if self._thread.is_alive():
            logger.error("Database writer did not finish within %.0f s", timeout)

    def __enter__(self) -> DatabaseWriter:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()

    # ---------------------------------------------------------------- internal

    def _put(self, fn: Callable[[Repository], Any]) -> None:
        if self._closed:
            raise RuntimeError("database writer is closed")
        self._queue.put((fn, None))

    def _run(self, ready: Future[None]) -> None:
        try:
            repo = Repository.open(self.path)
        except BaseException as exc:  # reported to the constructor
            ready.set_exception(exc)
            return
        ready.set_result(None)
        try:
            while True:
                job = self._queue.get()
                if job is None:
                    break
                fn, future = job
                t0 = time.perf_counter()
                try:
                    result = fn(repo)
                except Exception as exc:
                    if future is not None:
                        future.set_exception(exc)
                    else:
                        self.failures += 1
                        self.last_error = f"{type(exc).__name__}: {exc}"
                        logger.error("Database write failed: %s", self.last_error)
                else:
                    self.written += 1
                    if future is not None:
                        future.set_result(result)
                self.job_ms.append((time.perf_counter() - t0) * 1000)
                if len(self.job_ms) > 10_000:
                    del self.job_ms[:5_000]
        finally:
            repo.close()
