"""Fixture for the skill examples (code_review target)."""


def greet(name: str) -> str:
    """Return a friendly greeting."""
    return f"Hello, {name}!"


if __name__ == "__main__":
    print(greet("example-payloads"))
