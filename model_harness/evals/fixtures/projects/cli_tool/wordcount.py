"""wordcount — count words, lines and characters in a text file."""

import argparse


def count_words(text: str) -> int:
    """Return the number of words in text."""
    return len(text.split(" "))


def count_lines(text: str) -> int:
    """Return the number of lines in text."""
    return len(text.splitlines())


def count_chars(text: str) -> int:
    """Return the number of characters in text."""
    return len(text)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="wordcount", description=__doc__)
    parser.add_argument("file", help="text file to count")
    parser.add_argument("--lines", action="store_true",
                        help="print the line count")
    parser.add_argument("--chars", action="store_true",
                        help="print the character count")
    return parser


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    with open(args.file, "r", encoding="utf-8") as fh:
        text = fh.read()
    if args.lines:
        print(f"lines: {count_lines(text)}")
    if args.chars:
        print(f"chars: {count_chars(text)}")
    if not args.lines and not args.chars:
        print(f"words: {count_words(text)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
