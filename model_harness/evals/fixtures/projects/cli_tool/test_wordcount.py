from wordcount import count_chars, count_lines, count_words


def test_count_words_simple():
    assert count_words("hello world") == 2


def test_count_words_double_space():
    # Multiple spaces between words must not inflate the count.
    assert count_words("hello  world") == 2


def test_count_lines():
    assert count_lines("a\nb\nc") == 3


def test_count_chars():
    assert count_chars("abc") == 3
