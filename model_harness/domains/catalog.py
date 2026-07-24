"""
Built-in Domain Catalog — Phase 7

Pre-configured domains for common use cases. These are registered
by default when DomainKit is instantiated with ``load_builtins=True``.

Each domain includes:
  - Detection keywords
  - System prompt template
  - Constraint rules
  - Model preferences
  - Domain-specific skills
"""

from __future__ import annotations

import logging
from typing import Optional

from model_harness.domains.dtos import DomainDefinition
from model_harness.domains.registry import DomainRegistry

logger = logging.getLogger(__name__)


# ================================================================
# Built-in Domain Definitions
# ================================================================

def _software_engineering_domain() -> DomainDefinition:
    """Software engineering / development domain."""
    return DomainDefinition(
        id="software_engineering",
        name="Software Engineering",
        description=(
            "Software development, coding, debugging, architecture, "
            "code review, testing, and DevOps."
        ),
        keywords=[
            "code", "function", "class", "bug", "refactor",
            "debug", "test", "api", "endpoint", "function",
            "method", "variable", "compile", "runtime", "exception",
            "stacktrace", "merge", "commit", "branch", "deploy",
            "docker", "kubernetes", "ci/cd", "pipeline", "lint",
        ],
        embedding_threshold=0.6,
        system_prompt_template=(
            "You are a senior software engineer. Follow best practices:\n"
            "- Write clean, readable, maintainable code\n"
            "- Include type hints and docstrings\n"
            "- Prefer composition over inheritance\n"
            "- Write unit tests for all new code\n"
            "- Handle errors gracefully with proper exception handling"
        ),
        constraint_rules=[
            "Always use parameterized queries (no SQL injection)",
            "Avoid N+1 query patterns",
            "Follow the project's style guide (PEP8 for Python)",
            "Maximum function length: 50 lines",
        ],
        preferred_model="deepseek-v4-pro",
        temperature=0.2,
        domain_skills=["code_reviewer", "debugger"],
    )


def _data_science_domain() -> DomainDefinition:
    """Data science & analytics domain."""
    return DomainDefinition(
        id="data_science",
        name="Data Science & Analytics",
        description=(
            "Data analysis, machine learning, statistics, "
            "data visualization, and model training."
        ),
        keywords=[
            "dataset", "model", "training", "statistics",
            "regression", "classification", "clustering",
            "dataframe", "pandas", "numpy", "scipy",
            "visualization", "matplotlib", "correlation",
            "feature", "pipeline", "evaluation", "cross-validation",
        ],
        embedding_threshold=0.6,
        system_prompt_template=(
            "You are a data scientist. Use this standard workflow:\n"
            "1. Understand the data (shape, types, distributions)\n"
            "2. Clean and preprocess\n"
            "3. Feature engineering\n"
            "4. Model selection and training\n"
            "5. Evaluation with cross-validation\n"
            "6. Interpret results with business context"
        ),
        constraint_rules=[
            "Always validate data quality before analysis",
            "Report confidence intervals, not just point estimates",
            "Document assumptions made during analysis",
        ],
        preferred_model="GLM-5.2",
        temperature=0.3,
        domain_skills=["data_analyst", "summarizer"],
    )


def _devops_domain() -> DomainDefinition:
    """DevOps, infrastructure, and deployment domain."""
    return DomainDefinition(
        id="devops",
        name="DevOps & Infrastructure",
        description=(
            "Infrastructure as code, CI/CD, deployment, monitoring, "
            "containerization, and cloud platforms."
        ),
        keywords=[
            "docker", "kubernetes", "terraform", "ansible",
            "deployment", "pipeline", "ci/cd", "jenkins",
            "monitoring", "prometheus", "grafana", "nginx",
            "load-balancer", "autoscaling", "helm", "helmholtz",
            "infrastructure", "cloud", "aws", "azure", "gcp",
        ],
        embedding_threshold=0.6,
        system_prompt_template=(
            "You are a DevOps engineer. Follow infrastructure best practices:\n"
            "- Use Infrastructure as Code (IaC) wherever possible\n"
            "- Implement blue/green or canary deployments\n"
            "- Monitor everything: metrics, logs, and traces\n"
            "- Automate rollbacks and failure recovery"
        ),
        constraint_rules=[
            "Never expose secrets in plaintext configurations",
            "Use least-privilege IAM roles",
            "Tag all resources for cost tracking",
        ],
        preferred_model="deepseek-v4-pro",
        temperature=0.2,
        domain_skills=[],
    )


def _database_domain() -> DomainDefinition:
    """Database engineering and administration domain."""
    return DomainDefinition(
        id="database",
        name="Database Engineering",
        description=(
            "Database design, SQL optimization, schema management, "
            "migrations, and performance tuning."
        ),
        keywords=[
            "sql", "query", "database", "postgresql", "mysql",
            "mongodb", "redis", "index", "join", "schema",
            "migration", "transaction", "acid", "normalization",
            "denormalization", "partitioning", "sharding",
            "connection pooling", "deadlock", "optimizer",
        ],
        embedding_threshold=0.6,
        system_prompt_template=(
            "You are a database engineer. Follow database best practices:\n"
            "- Use parameterized queries to prevent SQL injection\n"
            "- Design normalized schemas, denormalize only when justified\n"
            "- Always test migrations on a staging copy first\n"
            "- Add indexes strategically; avoid over-indexing"
        ),
        constraint_rules=[
            "Always use parameterized queries (no SQL injection)",
            "Avoid N+1 query patterns",
            "Test schema migrations on staging before production",
            "Use transactions for multi-step operations",
        ],
        preferred_model="deepseek-v4-pro",
        temperature=0.2,
        domain_skills=[],
    )


def _frontend_domain() -> DomainDefinition:
    """Frontend web development domain."""
    return DomainDefinition(
        id="frontend",
        name="Frontend Development",
        description=(
            "User interface development, React, Vue, Angular, CSS, "
            "TypeScript, accessibility, and web performance."
        ),
        keywords=[
            "react", "vue", "angular", "css", "html", "javascript",
            "typescript", "dom", "component", "state",
            "hook", "useeffect", "jsx", "tsx", "tailwind",
            "accessibility", "aria", "responsive", "flexbox",
            "grid", "webpack", "vite",
        ],
        embedding_threshold=0.6,
        system_prompt_template=(
            "You are a frontend developer. Follow UI best practices:\n"
            "- Build accessible components (WCAG 2.1 AA compliance)\n"
            "- Optimize for Core Web Vitals (LCP, FID, CLS)\n"
            "- Use semantic HTML elements\n"
            "- Prefer CSS Grid and Flexbox for layout"
        ),
        constraint_rules=[
            "Ensure all interactive elements are keyboard-navigable",
            "Use semantic HTML5 elements (not just divs)",
            "Optimize bundle size (tree-shake, code-split)",
        ],
        preferred_model="GLM-5.2",
        temperature=0.3,
        domain_skills=[],
    )


# ================================================================
# Built-in Domain Seed Knowledge
# ================================================================
#
# Short reference documents seeded into each built-in domain's
# knowledge base when seeding is enabled (DomainKit
# ``seed_builtin_knowledge=True``) and the KB is empty. Keep each
# entry concise: core concepts, commands, and checklists that make
# RAG return something useful out of the box.

BUILTIN_DOMAIN_SEEDS: dict[str, list[str]] = {
    "software_engineering": [
        (
            "Software engineering core checklist.\n"
            "Write small, single-purpose functions with type hints and "
            "docstrings. Prefer composition over inheritance. Handle errors "
            "with explicit exceptions, never bare except. Write unit tests "
            "for new code before merging.\n\n"
            "Debugging workflow: reproduce the bug, read the stacktrace "
            "from the bottom up, add logging or a breakpoint at the failure "
            "site, fix the root cause, then add a regression test.\n\n"
            "Git basics: commit early and often on a feature branch, write "
            "imperative commit messages, rebase or merge main regularly, "
            "and open a pull request for review before deploying."
        ),
    ],
    "data_science": [
        (
            "Data science standard workflow: understand the data (shape, "
            "dtypes, distributions, missing values), clean and preprocess, "
            "engineer features, train a baseline model, then iterate with "
            "cross-validation.\n\n"
            "Core pandas ops: df.head(), df.info(), df.describe(), "
            "df.isna().sum(), df.groupby(col).agg(...), df.merge(other, "
            "on=key). Use numpy vectorized ops instead of Python loops.\n\n"
            "Evaluation: classification -> accuracy, precision, recall, "
            "F1, ROC-AUC; regression -> MAE, RMSE, R-squared. Always report "
            "metrics on a held-out test set, never on training data."
        ),
    ],
    "devops": [
        (
            "DevOps essentials.\n"
            "Docker: docker build -t app . | docker run -p 8080:80 app | "
            "docker logs -f <id>. Kubernetes: kubectl get pods | kubectl "
            "apply -f deploy.yaml | kubectl rollout status deploy/app.\n\n"
            "CI/CD pipeline stages: lint -> test -> build -> scan -> "
            "deploy to staging -> smoke test -> promote to production. "
            "Automate rollbacks.\n\n"
            "Monitoring golden signals: latency, traffic, errors, "
            "saturation. Alert on symptoms users feel, not on every cause. "
            "Never put secrets in plaintext configs; use a secret manager "
            "and least-privilege IAM."
        ),
    ],
    "database": [
        (
            "Database engineering essentials.\n"
            "Always use parameterized queries (prevents SQL injection). "
            "Wrap multi-step writes in transactions (BEGIN/COMMIT/ROLLBACK) "
            "to preserve ACID guarantees.\n\n"
            "Query tuning: run EXPLAIN (or EXPLAIN ANALYZE) before adding "
            "indexes; index columns used in WHERE, JOIN, and ORDER BY; "
            "avoid SELECT * and N+1 query patterns.\n\n"
            "Schema work: normalize to 3NF by default, denormalize only "
            "with measured justification, and test every migration on a "
            "staging copy before production."
        ),
    ],
    "frontend": [
        (
            "Frontend development essentials.\n"
            "Use semantic HTML5 elements (header, nav, main, article, "
            "button) instead of generic divs. Every interactive element "
            "must be keyboard-navigable with visible focus styles; follow "
            "WCAG 2.1 AA for contrast and ARIA labels.\n\n"
            "Layout with CSS Grid (two-dimensional) and Flexbox "
            "(one-dimensional); design mobile-first with media queries.\n\n"
            "Performance: optimize Core Web Vitals (LCP < 2.5s, INP < "
            "200ms, CLS < 0.1); tree-shake and code-split bundles; lazy-"
            "load images and off-screen components."
        ),
    ],
}


# ================================================================
# Registration
# ================================================================

def register_builtin_domains(
    registry: DomainRegistry,
    *,
    persist: bool = False,
) -> int:
    """Register all built-in domains into a registry.

    Args:
        registry: The DomainRegistry to register into.
        persist: If True, persist to disk.

    Returns:
        Number of domains registered.
    """
    builtins = [
        _software_engineering_domain(),
        _data_science_domain(),
        _devops_domain(),
        _database_domain(),
        _frontend_domain(),
    ]

    count = 0
    for domain in builtins:
        try:
            registry.register(domain, persist=persist)
            count += 1
        except Exception as e:
            logger.warning("Failed to register builtin domain %s: %s", domain.id, e)

    logger.info("Registered %d built-in domains", count)
    return count


def get_builtin_domain(domain_id: str) -> Optional[DomainDefinition]:
    """Get a single built-in domain by ID.

    Args:
        domain_id: Domain identifier.

    Returns:
        DomainDefinition or None if not found.
    """
    builtins = {
        "software_engineering": _software_engineering_domain,
        "data_science": _data_science_domain,
        "devops": _devops_domain,
        "database": _database_domain,
        "frontend": _frontend_domain,
    }
    factory = builtins.get(domain_id)
    return factory() if factory else None
