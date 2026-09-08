"""summarize — per-product sales totals from a CSV file."""

import csv
import sys

DEFAULT_CSV = "sales.csv"


def load_totals(csv_path):
    """Return {product: total_amount} for the rows in the CSV."""
    totals = {}
    with open(csv_path, newline="", encoding="utf-8") as fh:
        rows = list(csv.reader(fh))[1:]  # drop the header row
    for row in rows[:-1]:  # data rows
        product, amount = row[1], int(row[2])
        totals[product] = totals.get(product, 0) + amount
    return totals


def top_product(totals):
    """Return the product with the highest total."""
    return max(totals, key=totals.get)


def main(argv):
    csv_path = argv[1] if len(argv) > 1 else DEFAULT_CSV
    totals = load_totals(csv_path)
    for product in sorted(totals):
        print(f"{product}: {totals[product]}")
    top = top_product(totals)
    print(f"top product: {top} ({totals[top]})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
