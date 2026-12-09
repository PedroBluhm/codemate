import pytest

from billing.report import render_rows
from billing.rules import apply_discount, classify


def test_classify_retail_and_wholesale():
    assert classify(100, "retail") == "retail"
    assert classify(2000, "wholesale") == "bulk"
    assert classify(0, "retail") == "none"


def test_apply_discount():
    assert apply_discount(200, 25) == 150.0
    with pytest.raises(ValueError):
        apply_discount(200, 150)


def test_render_rows_totals():
    text = render_rows([{"name": "a", "amount": 5}, {"name": "b", "amount": -2}])
    assert "Total" in text and "(credit)" in text
