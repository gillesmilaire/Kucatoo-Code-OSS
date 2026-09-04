#!/usr/bin/env python3
"""Build the public (MIT) Kucatoo-Code repo from the private commercial repo.

Open-core exporter. The PRIVATE repo (kucatoo-code-commercial) is the source of
truth; this script derives the PUBLIC repo (gillesmilaire/Kucatoo-Code) from it
by applying a manifest of three rules plus a secrets guard:

    omit   the path is dropped from the export entirely (deploy, billing,
           Recuris, strategy docs, secrets, runtime state).
    stub   the file is replaced by a short "commercial only" stub so imports in
           the OSS build still resolve (e.g. model_harness/web/routes_fly.py).
    strip  lines between ``# BEGIN-COMMERCIAL`` / ``# END-COMMERCIAL`` (or the
           ``<!-- -->`` HTML variant) are removed from files that mix OSS and
           commercial content (app.py blueprint registration, settings.html
           pricing copy).

Usage:
    python scripts/export_oss.py --dest ../kucatoo-code-oss    # full export
    python scripts/export_oss.py --list                          # show the plan
    python scripts/export_oss.py --dest ../oss --check           # fail on secrets

The exporter never modifies the source tree. The destination is a fresh tree;
force-push it to the public repo. See docs/plan/open-core-split-2026-08-27.md.
"""

from __future__ import annotations

import argparse
import re
import shutil
import sys
from pathlib import Path

# ─────────────────────────────────────────────────────────────────────────────
# Manifest — adjust when the split is executed. Paths are repo-root relative
# (POSIX separators). A trailing "/" means "this directory and everything in it".
# ─────────────────────────────────────────────────────────────────────────────

#: Omitted entirely from the public export (no stub needed).
#: Frozen 2026-09-01 — see docs/plan/open-core-split-2026-08-27.md §5 and
#: docs/plan/integration-boundary-2026-09-01.md. "REVIEW:" items default private
#: pending a per-file open-on-review decision.
PRIVATE_PATHS: list[str] = [
    # Recuris / memory evolution (proprietary moat).
    "model_harness/memory_evolution/",
    "model_harness/recuris/",
    "skill_memories/",
    # Commercial control-plane module (run-control + worktree promotion). Pairs
    # with the BEGIN/END-COMMERCIAL markers in model_harness/web/routes.py that
    # drop its import + blueprint registration; tests/test_sites_routes.py stays
    # private too.
    "model_harness/web/routes_sites.py",
    # Option A (2026-09-01): the whole web/ app is commercial end-to-end — the
    # request lifecycle (auth → query → streaming → status → pages → settings)
    # imports billing/client/subscriber/guest stores at module load. It is
    # omitted wholesale rather than stubbed; the generic harness primitives
    # below web/ are the public MIT surface. Refactor-to-public-seam is the
    # later roadmap (see docs/plan/open-core-split-2026-08-27.md §5, revised).
    "model_harness/web/",
    # Fleet telemetry (collector/push phones home) — commercial data, not a
    # generic harness primitive. REVIEW: confirm before opening.
    "model_harness/fleet/",
    # Web-app assets (Option A): templates/static serve the commercial web app
    # and include billing/pricing copy. Omitted wholesale; they return only
    # when the web seam reopens publicly.
    "templates/",
    "static/",
    # Commercial data / research dumps (default private; explore/ is a REVIEW
    # candidate).
    "docs/analysis/",
    "docs/costs/",
    "docs/explore/",
    # tests/ — the OSS subset (Option A): every test with a top-level
    # `model_harness.web` import would fail to import once web/ is omitted, so
    # they stay private. The remaining tests are the public subset.
    "tests/test_admission_gate.py",
    "tests/test_agent_auto_approve.py",
    "tests/test_aliyun_dns.py",
    "tests/test_analysis_save.py",
    "tests/test_api_auth.py",
    "tests/test_audio.py",
    "tests/test_auth_roles.py",
    "tests/test_balance.py",
    "tests/test_billing.py",
    "tests/test_clerk_auth.py",
    "tests/test_console_reader.py",
    "tests/test_context_files.py",
    "tests/test_custom_domain.py",
    "tests/test_display_name.py",
    "tests/test_drive_backup.py",
    "tests/test_egress.py",
    "tests/test_eval_runs_api.py",
    "tests/test_feedback.py",
    "tests/test_files_routes.py",
    "tests/test_fly_change_tier.py",
    "tests/test_fly_client.py",
    "tests/test_fly_provision.py",
    "tests/test_fly_terminate.py",
    "tests/test_guards.py",
    "tests/test_guest_tokens.py",
    "tests/test_hardening.py",
    "tests/test_hosting_hook.py",
    "tests/test_hosting_tiers.py",
    "tests/test_job_runs.py",
    "tests/test_loop_policy.py",
    "tests/test_modes.py",
    "tests/test_multimodal.py",
    "tests/test_pay_hub.py",
    "tests/test_profile_adoption.py",
    "tests/test_profile_loop_status.py",
    "tests/test_profile_proposal_write.py",
    "tests/test_prompt_tighten.py",
    "tests/test_response_analysis.py",
    "tests/test_review_pass.py",
    "tests/test_routes_structure.py",
    "tests/test_run_caps.py",
    "tests/test_schedules_api.py",
    "tests/test_self_reflection.py",
    "tests/test_session_log.py",
    "tests/test_sites_routes.py",
    "tests/test_skill_examples_api.py",
    "tests/test_stt_segment.py",
    "tests/test_subscriber_keys.py",
    "tests/test_subscriber_limits.py",
    "tests/test_tool_examples_api.py",
    "tests/test_trace_analysis.py",
    "tests/test_trial_limits.py",
    "tests/test_usage_projects.py",
    "tests/test_videogen_tools.py",
    "tests/test_wiki_pages.py",
    "tests/test_workspaces.py",
    # Deployment + ops (fly.io, client-VM image builds, Stripe cutover).
    "fly.toml",
    "docker-build.bat",
    "docker-build.sh",
    "Dockerfile",                        # Fly.io image boots run_webapp.py (web app)
    # Web app entry points + supervisor (the web app is commercial under
    # Option A; these launch/import it).
    "run_webapp.py",
    "start.bat",
    "start.sh",
    "console.bat",
    "server_manager.py",
    # Kucatoo-Pay patch script (hardcodes the private hub path).
    "_patch_hub.py",
    # Runtime state (agent dead-ends ledger).
    ".kucatoo_deadends.jsonl",
    # scripts/ carries live + test secrets (env_secrets.json, test_*_secrets.env,
    # *_token.txt) and commercial DNS/billing glue; nothing in it is OSS.
    "scripts/",
    # Commercial strategy / roadmap docs (default private, open on review).
    "docs/plan/",
    "docs/wiki/",                            # whole wiki = commercial-flavored env docs
    "docs/benchmarks.md",                    # REVIEW: candidate to open (OSS benchmark signal)
    "docs/Kucatoo-AI-Emails.txt",
    "docs/voice-commands-design-prompt.md",
    "docs/voice-commands-mockup.html",
    "Plan-1.md",
    "Plan-1k.md",
    "Plan-Context-And-Server-Controls.md",
    "Current-State-App.md",
    "App-Review-v1.md",
    "Agentic-sdlc.MD",
    "AGENTS.md",                             # REVIEW: sanitize local paths, then open
    "MCP-Arc.md",                            # REVIEW: candidate to open
    "PROJECT_RULES.md",
    "SkillDAG-Refactored-Integration-Report.md",
    "Kucatoo-History.png",                   # app screenshot
    # Commercial runtime state.
    "guests/",
    "reports/",
    "schedules/",
    "eval_results/",
    "guidance-library/",
    "audio/",
    "images/",                               # REVIEW: may hold public-usable assets
    # Runtime state + secrets (already gitignored; belt-and-braces).
    ".env",
    "certs/",
    "backups/",
    "data/",
    "logs/",
    "workspace/",
    "uploads/",
]

#: Replaced by a stub so OSS imports resolve without shipping commercial code.
COMMERCIAL_MODULES: list[str] = [
    "model_harness/web/aliyun_dns.py",
    "model_harness/web/fly_client.py",
    "model_harness/web/clients.py",
    "model_harness/web/hosting_tiers.py",
    "model_harness/web/subscriber_limits.py",
    "model_harness/web/query_gates.py",
    "model_harness/web/permissions.py",
    "model_harness/web/egress.py",
    "model_harness/web/guests.py",
    "model_harness/web/routes_fly.py",
    "model_harness/web/routes_hosting.py",
    "model_harness/web/routes_billing.py",
    "model_harness/web/pay_hub.py",
    "model_harness/web/clerk_admin.py",
    "model_harness/web/auth_clerk.py",
]

#: Block markers stripped from mixed files (whole lines, inclusive of markers).
STRIP_MARKERS: list[tuple[str, str]] = [
    ("# BEGIN-COMMERCIAL", "# END-COMMERCIAL"),
    ("<!-- BEGIN-COMMERCIAL -->", "<!-- END-COMMERCIAL -->"),
]

#: Paths/patterns always skipped during the copy.
ALWAYS_SKIP: list[str] = [
    ".git", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache",
    "node_modules", ".venv", "venv", "venv311", ".idea", ".vscode",
    ".kucatoo_backups", ".versions", "*.pyc",
]

#: Secret filename patterns (case-insensitive) that abort the export.
SECRET_NAMES: list[str] = [
    ".env", "*.pem", "*.key", "*.crt", "*.p12", "*.jks", "*.pfx",
    "id_rsa*", "id_ed25519*", "*.gpg", "*.keystore",
]

#: Secret content patterns (any match aborts the export). Provider key *names*
#: (DEEPSEEK_API_KEY etc.) are intentionally NOT listed — they are legitimately
#: public in .env.example / config.py with placeholder values. Only unmistakable
#: real-secret shapes and the commercial control-plane secrets are guarded here.
#: NOTE: value patterns use [ \t]* (spaces/tabs only) so a key name followed by
#: an empty/comment `=` never matches across the newline.
SECRET_PATTERNS: list[re.Pattern] = [
    re.compile(rb"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(rb"sk_live_[0-9A-Za-z]{8,}"),
    re.compile(rb"AKIA[0-9A-Z]{16}"),
    re.compile(rb"ALIBABA_ACCESS_KEY_SECRET[ \t]*=[ \t]*[^\s'\"]+"),
    re.compile(
        rb"(CLERK_SECRET_KEY|FLY_API_TOKEN|STRIPE_SECRET_KEY|STRIPE_WEBHOOK_SECRET)[ \t]*=[ \t]*[^\s'\"]+"
    ),
]

_STUB = '''\
"""Commercial-only module — removed from the open-source build.

This placeholder is generated by scripts/export_oss.py. The real implementation
lives in the private Kucatoo-Code Commercial repository (hosting, billing,
multi-instance provisioning).
"""


def __getattr__(name: str):
    raise NotImplementedError(
        f"commercial module {name!r} is not available in the open-source build"
    )
'''

_NOTICE = """# NOTICE — generated export

This repository is generated from the private **Kucatoo-Code Commercial**
repository by `scripts/export_oss.py`. It contains the MIT-licensed generic
harness only. The commercial control plane (hosting, billing, multi-instance
provisioning) and the memory-evolution engine are not distributed here.

Third-party attribution (e.g. Recuris, Apache-2.0) is maintained in the
commercial repository. Do not commit directly to this repository; re-export on
each release.
"""


def _is_skip(path: Path, src: Path) -> bool:
    rel = path.relative_to(src).as_posix()
    parts = rel.split("/")
    for rule in ALWAYS_SKIP:
        if "*" in rule:
            if any(re.match("^" + rule.replace(".", r"\.").replace("*", ".*") + "$", p) for p in parts):
                return True
        elif rule in parts:
            return True
    return False


def _matches_private(rel: str) -> bool:
    for p in PRIVATE_PATHS:
        if p.endswith("/"):
            if rel == p.rstrip("/") or rel.startswith(p):
                return True
        elif rel == p:
            return True
    return False


def _apply_strip(text: str, path: Path) -> tuple[str, int]:
    """Remove marker-delimited blocks. Returns (text, number_of_blocks_removed)."""
    lines = text.splitlines(keepends=True)
    out: list[str] = []
    removed = 0
    i = 0
    active_end: str | None = None
    while i < len(lines):
        line = lines[i]
        if active_end is None:
            start = next((s for s, e in STRIP_MARKERS if line.strip() == s), None)
            if start is not None:
                active_end = next(e for s, e in STRIP_MARKERS if s == start)
                removed += 1
                i += 1
                continue
            out.append(line)
        else:
            if line.strip() == active_end:
                active_end = None
            # drop the line either way (content + end marker)
        i += 1
    if active_end is not None:
        raise SystemExit(f"error: {path}: unmatched BEGIN-COMMERCIAL marker")
    return "".join(out), removed


def _secrets_violations(dest: Path) -> list[str]:
    bad: list[str] = []
    for path in dest.rglob("*"):
        if not path.is_file():
            continue
        name = path.name.lower()
        if any(re.match("^" + p.replace(".", r"\.").replace("*", ".*") + "$", name) for p in SECRET_NAMES):
            bad.append(str(path.relative_to(dest)))
            continue
        try:
            data = path.read_bytes()
        except OSError:
            continue
        for pat in SECRET_PATTERNS:
            if pat.search(data):
                bad.append(str(path.relative_to(dest)) + f"  (matches {pat.pattern[:40]!r}...)")
                break
    return bad


def build(src: Path, dest: Path) -> tuple[int, int, int]:
    """Copy src -> dest applying omit/stub/strip. Returns (omitted, stubbed, stripped)."""
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True)

    omitted = stubbed = stripped = 0
    for path in sorted(src.rglob("*")):
        if _is_skip(path, src):
            continue
        rel = path.relative_to(src).as_posix()

        if _matches_private(rel):
            omitted += 1
            continue

        target = dest / rel
        if path.is_dir():
            target.mkdir(parents=True, exist_ok=True)
            continue
        target.parent.mkdir(parents=True, exist_ok=True)

        if rel in COMMERCIAL_MODULES:
            target.write_text(_STUB, encoding="utf-8")
            stubbed += 1
            continue

        if path.suffix in {".py", ".html", ".jinja2", ".md", ".txt", ".example", ".json", ".yaml", ".yml", ".js", ".css"}:
            try:
                text = path.read_text(encoding="utf-8")
            except (UnicodeDecodeError, OSError):
                shutil.copy2(path, target)
                continue
            new_text, n = _apply_strip(text, path)
            if n:
                stripped += 1
            target.write_text(new_text, encoding="utf-8")
        else:
            shutil.copy2(path, target)

    (dest / "NOTICE.md").write_text(_NOTICE, encoding="utf-8")
    return omitted, stubbed, stripped


def main() -> int:
    root = Path(__file__).resolve().parent.parent
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    ap.add_argument("--src", type=Path, default=root, help="private repo root (default: repo root)")
    ap.add_argument("--dest", type=Path, default=None, help="output directory for the public tree")
    ap.add_argument("--list", action="store_true", help="print the export plan and exit")
    ap.add_argument("--check", action="store_true", help="fail if any secret is found in the export")
    args = ap.parse_args()

    if args.list:
        print(f"source: {args.src}")
        print(f"\nOMIT ({len(PRIVATE_PATHS)} paths):")
        for p in PRIVATE_PATHS:
            print(f"  - {p}")
        print(f"\nSTUB ({len(COMMERCIAL_MODULES)} modules):")
        for p in COMMERCIAL_MODULES:
            print(f"  - {p}")
        print(f"\nSTRIP markers: {STRIP_MARKERS}")
        return 0

    if args.dest is None:
        ap.error("--dest is required unless --list is given")

    omitted, stubbed, stripped = build(args.src, args.dest)
    print(f"exported {args.src} -> {args.dest}")
    print(f"  omitted : {omitted} paths")
    print(f"  stubbed : {stubbed} modules")
    print(f"  stripped: {stripped} files with commercial blocks")

    violations = _secrets_violations(args.dest)
    if violations:
        print("\nSECRETS FOUND — aborting:", file=sys.stderr)
        for v in violations:
            print(f"  - {v}", file=sys.stderr)
        return 1
    print("  secrets : clean")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
