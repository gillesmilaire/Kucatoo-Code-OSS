"""
Model Harness — Web Application Layer (Flask).

A thin Flask app that exposes the Model Harness library over HTTP/SSE,
so it can be driven from a browser GUI. Built on top of the async core
via the bridge in :mod:`model_harness.web.runtime`.

Public surface:
    from model_harness.web.app import app   # the Flask app

The app is constructed at import time but the harness itself is built
lazily (on first request) by ``runtime.HarnessRuntime``.
"""

from model_harness.web.runtime import get_harness, run, stream, runtime

__all__ = ["app", "get_harness", "run", "stream", "runtime"]

# Import the app last so circular imports (app -> routes -> runtime) resolve.
from model_harness.web.app import app  # noqa: E402
