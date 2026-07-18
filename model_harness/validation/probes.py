"""Route discovery + HTTP probing for the runtime validator.

* :class:`RouteDiscovery` — AST-walk the workspace's .py files for
  ``@app.route(...)`` / ``@app.get(...)`` style decorators.
* :class:`Prober` — hit each discovered route inside the sandbox and
  classify the response into a :class:`ProbeReport`.

Ported from the source app's probes.py, minus prints and minus the
ThreadPoolExecutor (probing is sequential — the route counts involved
are small and simplicity wins).
"""

from __future__ import annotations

import ast
import os
import re
from dataclasses import dataclass, field


# ---------------------------------------------------------------------------
# Route discovery
# ---------------------------------------------------------------------------

_SKIP_DIRS = {"venv", ".venv", "__pycache__", "node_modules", ".git", "tests"}


class RouteDiscovery:
    """AST-walk Python files in the workspace to find route decorators."""

    # Matched on the *attribute name*, so any object named ``app``,
    # ``blueprint``, ``bp``, etc. works.
    _DECORATOR_NAMES = ("route", "get", "post", "put", "delete", "patch")

    def __init__(self, workspace_root: str, entry_point: str = ""):
        self.workspace_root = workspace_root
        self.entry_point = entry_point

    def discover(self) -> list[tuple[str, str]]:
        """Return a deduped list of ``(method, path)`` pairs."""
        routes: list[tuple[str, str]] = []
        for path in self._candidate_files():
            try:
                with open(path, "r", encoding="utf-8", errors="replace") as f:
                    source = f.read()
            except OSError:
                continue
            try:
                tree = ast.parse(source, filename=path)
            except SyntaxError:
                continue
            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    for deco in node.decorator_list:
                        routes.extend(self._extract_route(deco))

        seen: set[tuple[str, str]] = set()
        out: list[tuple[str, str]] = []
        for r in routes:
            if r in seen:
                continue
            seen.add(r)
            out.append(r)
        return out

    # -- helpers ---------------------------------------------------------

    def _candidate_files(self) -> list[str]:
        files: list[str] = []
        # Entry point first so its routes lead the probe order.
        if self.entry_point:
            ep = os.path.join(self.workspace_root, self.entry_point)
            if os.path.isfile(ep):
                files.append(ep)
        for root, dirs, names in os.walk(self.workspace_root):
            dirs[:] = [
                d for d in dirs
                if d not in _SKIP_DIRS and not d.startswith(".")
            ]
            depth = os.path.relpath(root, self.workspace_root).count(os.sep)
            if depth > 3:
                continue
            for name in names:
                if not name.endswith(".py"):
                    continue
                full = os.path.join(root, name)
                if full not in files:
                    files.append(full)
        return files

    def _extract_route(self, deco: ast.AST) -> list[tuple[str, str]]:
        # Forms accepted:
        #   @app.route('/x', methods=['POST'])
        #   @app.get('/x')
        #   @bp.post('/x')
        #   @app.route('/x')          (default GET)
        attr_name = None
        if isinstance(deco, ast.Call):
            if isinstance(deco.func, ast.Attribute):
                attr_name = deco.func.attr
        elif isinstance(deco, ast.Attribute):
            attr_name = deco.attr

        if attr_name not in self._DECORATOR_NAMES:
            return []
        if not isinstance(deco, ast.Call) or not deco.args:
            return []

        first = deco.args[0]
        path = ""
        if isinstance(first, ast.Constant) and isinstance(first.value, str):
            path = first.value
        if not path:
            return []

        methods: list[str] = []
        if attr_name == "route":
            for kw in deco.keywords:
                if kw.arg == "methods" and isinstance(kw.value, (ast.List, ast.Tuple)):
                    for elt in kw.value.elts:
                        if isinstance(elt, ast.Constant) and isinstance(elt.value, str):
                            methods.append(elt.value.upper())
            if not methods:
                methods = ["GET"]
        else:
            methods = [attr_name.upper()]

        # Substitute path params we cannot synthesise:
        # <int:x> -> 1, <float:x> -> 1.0, other <x> -> 'test'.
        if "<" in path:
            def _sub(match: re.Match) -> str:
                spec = match.group(1)
                if "int" in spec:
                    return "1"
                if "float" in spec:
                    return "1.0"
                return "test"
            path = re.sub(r"<([^>]+)>", _sub, path)

        return [(m, path) for m in methods]


# ---------------------------------------------------------------------------
# Probing
# ---------------------------------------------------------------------------

# Routes we never probe automatically (would log out / shut down the app).
_DEFAULT_SKIP_PATHS = (
    "/logout", "/log_out", "/sign_out", "/signout",
    "/shutdown", "/admin/shutdown",
)

_TB_RE = re.compile(r"Traceback \(most recent call last\):.*", re.DOTALL)


@dataclass
class ProbeReport:
    results: list[dict] = field(default_factory=list)
    # each result: {"method", "path", "status", "passed", "error"}
    probes_total: int = 0
    probes_passed: int = 0

    @property
    def success(self) -> bool:
        return (self.probes_total - self.probes_passed) == 0

    @property
    def failures(self) -> list[dict]:
        return [r for r in self.results if not r.get("passed")]


class Prober:
    """Send one HTTP request per route at the running app and classify."""

    def __init__(
        self,
        sandbox,
        port: int,
        skip_paths=(),
        timeout_per_request: int = 3,
    ):
        self.sandbox = sandbox
        self.port = port
        self.skip_paths = list(_DEFAULT_SKIP_PATHS) + list(skip_paths or ())
        self.timeout = timeout_per_request
        self._log_cache: str | None = None

    def run(self, routes, extra_probes=()) -> ProbeReport:
        report = ProbeReport()

        tasks: list[tuple[str, str, object, object, bool]] = []
        # (method, path, body, expected_status, is_auto_probe)
        for method, path in routes:
            if method in ("OPTIONS", "HEAD"):
                continue
            tasks.append((method, path, None, None, True))
        for ep in extra_probes or ():
            tasks.append((
                (ep.get("method") or "GET").upper(),
                ep["path"],
                ep.get("body"),
                ep.get("expected_status"),
                False,
            ))

        for method, path, body, expected_status, is_auto in tasks:
            if path in self.skip_paths:
                continue
            report.probes_total += 1
            resp = self.sandbox.http_request(
                method, self.port, path, body=body, timeout=self.timeout
            )
            status = int(resp.get("status", 0) or 0)
            error = resp.get("error", "") or ""

            if error:
                passed = False
            elif expected_status is not None:
                # Explicit probe: exact status match required.
                passed = status == expected_status
            else:
                # Auto-probe: any response below 500 means the app is alive
                # and routing; 4xx (missing body, 405, ...) is tolerated.
                passed = status < 500

            entry = {
                "method": method,
                "path": path,
                "status": status,
                "passed": passed,
                "error": error,
            }
            if not passed and status >= 500:
                tb = self._scrape_traceback()
                if tb:
                    entry["error"] = tb
            if passed:
                report.probes_passed += 1
            report.results.append(entry)

        return report

    def _scrape_traceback(self) -> str:
        """Pull the last python traceback out of the app log (cached)."""
        if self._log_cache is None:
            try:
                self._log_cache = self.sandbox.read_app_log()
            except Exception:
                self._log_cache = ""
        matches = _TB_RE.findall(self._log_cache or "")
        return matches[-1].strip()[-1500:] if matches else ""
