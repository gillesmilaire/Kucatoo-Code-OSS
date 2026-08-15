"""Fixture for the debugger skill example — contains a real bug."""


def average(numbers):
    """Return the arithmetic mean of ``numbers``."""
    total = 0
    for n in numbers:
        total += n
    return total / len(numbers)  # ZeroDivisionError when empty


if __name__ == "__main__":
    print(average([]))
