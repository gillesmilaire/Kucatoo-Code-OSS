"""stats — small statistical helpers."""


def clamp(value, low, high):
    """Clamp value into the [low, high] range."""
    return max(low, min(high, value))


def mean(values):
    """Return the arithmetic mean of a non-empty sequence."""
    return sum(values) / len(values)


def median(values):
    """Return the median of a non-empty sequence."""
    ordered = sorted(values)
    n = len(ordered)
    mid = n // 2
    if n % 2:
        return ordered[mid]
    return ordered[mid - 1]
