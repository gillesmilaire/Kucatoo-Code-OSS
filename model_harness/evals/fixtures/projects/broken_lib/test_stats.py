from stats import clamp, mean, median


def test_clamp():
    assert clamp(5, 1, 3) == 3
    assert clamp(-1, 0, 10) == 0


def test_mean():
    assert mean([2, 4]) == 3


def test_median_odd():
    assert median([3, 1, 2]) == 2


def test_median_even():
    # For an even-length input the median averages the two middle values.
    assert median([1, 2, 3, 4]) == 2.5
