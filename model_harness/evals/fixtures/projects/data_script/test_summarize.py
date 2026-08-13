from pathlib import Path

from summarize import load_totals, top_product

CSV_PATH = Path(__file__).parent / "sales.csv"


def test_bananas_total():
    assert load_totals(CSV_PATH)["bananas"] == 12


def test_apples_total_includes_last_row():
    # The final sales.csv row is a 10-unit apples sale.
    assert load_totals(CSV_PATH)["apples"] == 30


def test_top_product():
    assert top_product(load_totals(CSV_PATH)) == "apples"
