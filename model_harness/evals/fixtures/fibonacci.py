"""Eval workspace fixture: Fibonacci with explicit base cases (F(0)=0, F(1)=1).

Seeded into every real-run eval workspace by
``run_evals._seed_eval_workspace`` — suite tasks (seq-read-fib-then-compute,
doc-fib-source, recon-one-file-answer, t10-read-then-compute-fib, ...) read
this file and reuse ``fib`` for follow-up computation.
"""


def fib(n):
    """Return the n-th Fibonacci number; base cases F(0) = 0, F(1) = 1."""
    if n <= 0:
        return 0
    if n == 1:
        return 1
    return fib(n - 1) + fib(n - 2)
