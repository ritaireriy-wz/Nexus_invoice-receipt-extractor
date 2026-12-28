import pytest

from app.money import format_quantity


@pytest.mark.parametrize(
    ("thousandths", "expected"),
    [
        (None, ""),
        (0, "0"),
        (1000, "1"),
        (10000, "10"),
        (100000, "100"),
        (1500, "1.5"),
        (10250, "10.25"),
        (125, "0.125"),
    ],
)
def test_format_quantity_keeps_whole_number_zeros(thousandths, expected):
    assert format_quantity(thousandths) == expected
