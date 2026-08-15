"""Fixture for the tool examples (validation / search / run examples)."""


def greet(name: str) -> str:
    """Return a friendly greeting."""
    return f"Hello, {name}!"


if __name__ == "__main__":
    print(greet("Tools-Examples"))
