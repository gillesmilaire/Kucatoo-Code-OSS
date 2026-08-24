"""
Process-lifecycle bridge between Flask (sync WSGI) and the async Model Harness.

The harness is fully async (every ``query``/``run``/``execute_tool`` is
``async def``) and runs persistent background tasks — the provider-mesh
health-check loop (every 60s) and the workflow scheduler loop (every 1s).
Those tasks must stay alive for the lifetime of the web process, which
rules out the naive "one event loop per request" approach (the loop, and
its background tasks, would be torn down when each request ends).

This module owns a **single long-lived asyncio loop running in a dedicated
background thread**. All harness access goes through it:

- ``run(coro)``  — schedule a coroutine and block until it returns. Used by
  the JSON API endpoints (e.g. ``/api/tools``, ``/api/memory``).
- ``stream(coro)`` — schedule an async *generator* on the loop and yield its
  items from a sync generator via a ``queue.Queue``. Used by the SSE
  endpoints (``/api/query``).

The harness itself is constructed and ``initialize()``d exactly once, the
first time the runtime is touched (lazy, so importing the web package never
triggers provider connections or background loops until something actually
asks for the harness).
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import contextvars
import logging
import queue
import threading
from typing import Any, AsyncIterator, Optional

from model_harness.core.harness import ModelHarness
from model_harness.core.interfaces import HarnessError

logger = logging.getLogger(__name__)

# Sentinel pushed onto the stream queue to signal "async side finished".
_STREAM_DONE = object()


class HarnessRuntime:
    """Owns the background loop thread + the singleton harness instance."""

    def __init__(self) -> None:
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._thread: Optional[threading.Thread] = None
        self._harness: Optional[ModelHarness] = None
        self._lock = threading.Lock()
        self._started = False

    # ───────────────────────────────────────────────────────────────
    # Lifecycle
    # ───────────────────────────────────────────────────────────────

    def _ensure_started(self) -> None:
        """Start the background loop thread + build the harness (once, lazily)."""
        with self._lock:
            if self._started:
                return
            # Spin up a dedicated loop in its own thread. daemon=True so it
            # dies with the interpreter and never blocks shutdown.
            self._loop = asyncio.new_event_loop()
            self._thread = threading.Thread(
                target=self._run_loop,
                name="harness-async-loop",
                daemon=True,
            )
            self._thread.start()

            # Build + initialize the harness ON that loop (so its background
            # tasks are bound to the long-lived loop, not a throwaway one).
            # NOTE: do NOT call self.run() here — it would re-enter
            # _ensure_started() and deadlock on the non-reentrant _lock.
            # Schedule directly on the now-running loop instead.
            try:
                future = asyncio.run_coroutine_threadsafe(
                    self._build_harness(), self._loop
                )
                self._harness = future.result(timeout=120.0)
            except Exception:
                # If construction fails, tear the loop back down so a retry
                # isn't wedged in a half-started state.
                self._stop_loop()
                raise
            self._started = True
            logger.info("Harness runtime started (background loop + harness)")

    async def _build_harness(self) -> ModelHarness:
        """Construct the full harness and start its background services."""
        # Local import: pulls in all 8 subsystems + their deps (chromadb,
        # sentence-transformers, etc.). Keep it lazy so a bare
        # ``import model_harness.web`` is cheap.
        from model_harness.factory import create_full_harness

        # start_scheduler=True now that the scheduler's start() loop is fixed
        # (it previously crashed with NameError on an unbound `schedule` var
        # when no schedules existed). This enables cron/interval/webhook
        # triggers; the mesh health-check loop is also started (in the factory).
        harness = await create_full_harness(start_scheduler=True)

        # Note: confirmation-gated tools (write_file, execute_python) are
        # NOT blanket auto-approved here. Each /api/query request carries
        # its own `mode` + `auto_confirm`; without auto_confirm the agent
        # asks the user via SSE permission_request events (web/permissions).

        # The scheduler loop + mesh health loop are started inside the
        # factory; nothing extra to do here.
        caps = harness.capabilities
        filled = [k for k in caps if k != "initialized" and caps[k]]
        logger.info(
            "Harness initialized with %d subsystems: %s",
            len(filled), ", ".join(filled),
        )
        return harness

    def _run_loop(self) -> None:
        assert self._loop is not None
        asyncio.set_event_loop(self._loop)
        self._loop.run_forever()

    def _stop_loop(self) -> None:
        if self._loop is not None and self._loop.is_running():
            self._loop.call_soon_threadsafe(self._loop.stop)
        if self._thread is not None:
            self._thread.join(timeout=5)

    def shutdown(self) -> None:
        """Tear down the harness + loop (called on app exit)."""
        if not self._started:
            return
        try:
            if self._harness is not None:
                self.run(self._harness.shutdown())
        except Exception:
            logger.exception("Error during harness shutdown")
        self._stop_loop()
        self._started = False

    # ───────────────────────────────────────────────────────────────
    # Public accessors
    # ───────────────────────────────────────────────────────────────

    def get_harness(self) -> ModelHarness:
        """Return the singleton harness, starting the runtime if needed."""
        self._ensure_started()
        assert self._harness is not None
        return self._harness

    @property
    def loop(self) -> asyncio.AbstractEventLoop:
        self._ensure_started()
        assert self._loop is not None
        return self._loop

    def _submit(self, coro: Any) -> "concurrent.futures.Future[Any]":
        """Schedule ``coro`` on the background loop, preserving this thread's
        contextvars.

        ``asyncio.run_coroutine_threadsafe`` builds the Task ON the loop
        thread, so the Task copies the *loop thread's* context and silently
        drops the caller's. That loses request-scoped contextvars set in
        ``before_request`` — most importantly the signed-in user's BYOK
        provider-key overrides (``core/user_keys.py``) that
        ``ProviderConfig.get_api_key`` resolves for the query. Creating the
        Task with the caller's context keeps those overrides visible to the
        mesh/adapters for the duration of the request.
        """
        ctx = contextvars.copy_context()
        from model_harness.core import user_keys as _uk
        logger.warning("BYOK-SUBMIT: ctx_override=%s", bool(ctx.get(_uk._OVERRIDES)))
        future: "concurrent.futures.Future[Any]" = concurrent.futures.Future()
        task_holder: dict[str, Any] = {}

        def _create_task() -> None:
            if future.cancelled():
                return
            try:
                task = self._loop.create_task(coro, context=ctx)
            except BaseException as exc:
                future.set_exception(exc)
                return
            task_holder["task"] = task

            def _chain(t: asyncio.Task) -> None:
                if future.done():
                    return
                if t.cancelled():
                    future.cancel()
                else:
                    exc = t.exception()
                    if exc is not None:
                        future.set_exception(exc)
                    else:
                        future.set_result(t.result())

            task.add_done_callback(_chain)

        def _cancel_task(f: Any) -> None:
            if f.cancelled():
                task = task_holder.get("task")
                if task is not None and not task.done():
                    self._loop.call_soon_threadsafe(task.cancel)

        future.add_done_callback(_cancel_task)
        self._loop.call_soon_threadsafe(_create_task)
        return future

    def run(self, coro: Any, timeout: float = 120.0) -> Any:
        """Schedule ``coro`` on the background loop and block for its result.

        Raises whatever the coroutine raises (including ``HarnessError``).
        """
        self._ensure_started()
        assert self._loop is not None
        future = self._submit(coro)
        return future.result(timeout=timeout)

    def stream(self, agen: AsyncIterator[Any]) -> Any:
        """Bridge an async generator to a sync generator via a queue.

        The async generator runs on the background loop; this method yields
        each produced item from the calling (Flask) thread. The generator
        is exhausted or cancelled if the caller stops consuming.

        Yields items of whatever type the async generator yields; pushes
        ``_STREAM_DONE`` internally (not yielded) to mark completion, and
        exceptions surface as a ``(exc_type, exc)`` tuple on the queue.
        """
        self._ensure_started()
        assert self._loop is not None
        q: "queue.Queue[Any]" = queue.Queue()

        async def _drain() -> None:
            from model_harness.core import user_keys as _uk
            logger.warning("BYOK-DRAIN: overrides=%s", _uk.user_key_overrides_active())
            try:
                async for item in agen:
                    q.put(item)
            except Exception as e:  # surface to the consumer
                q.put(("__error__", e))
            finally:
                q.put(_STREAM_DONE)

        from model_harness.core import user_keys as _uk
        logger.warning("BYOK-STREAM: overrides=%s", _uk.user_key_overrides_active())
        fut = self._submit(_drain())

        try:
            while True:
                item = q.get()
                if item is _STREAM_DONE:
                    break
                if (
                    isinstance(item, tuple)
                    and len(item) == 2
                    and item[0] == "__error__"
                ):
                    raise item[1]
                yield item
        finally:
            # If the consumer bails early (client disconnect), cancel the
            # producer so it doesn't keep running on the background loop.
            if not fut.done():
                fut.cancel()


# Module-level singleton. Imported by routes.py / app.py. Lazy: the loop +
# harness aren't created until the first ``get_harness()`` / ``run()`` /
# ``stream()`` call — so importing the web package is side-effect-free.
runtime = HarnessRuntime()


def get_harness() -> ModelHarness:
    """Convenience accessor for the singleton harness."""
    return runtime.get_harness()


def run(coro: Any, timeout: float = 120.0) -> Any:
    """Convenience: run a coroutine on the shared loop, blocking for result."""
    return runtime.run(coro, timeout=timeout)


def stream(agen: AsyncIterator[Any]) -> Any:
    """Convenience: bridge an async generator to a sync generator."""
    yield from runtime.stream(agen)
