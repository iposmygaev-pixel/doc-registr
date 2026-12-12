import datetime as dt

import pytest

from docreg import formats as fm


@pytest.mark.parametrize("value, expected", [
    ("2026-12-12", dt.date(2026, 12, 12)),
    (" 2026-01-05 ", dt.date(2026, 1, 5)),
    (dt.date(2026, 3, 1), dt.date(2026, 3, 1)),
    (dt.datetime(2026, 3, 1, 10, 30), dt.date(2026, 3, 1)),
    ("", None),
    (None, None),
    ("31.12.2026", None),
    ("2026-02-30", None),
    (20261212, None),
])
def test_parse_date(value, expected):
    assert fm.parse_date(value) == expected


def test_fmt_date():
    assert fm.fmt_date("2026-12-01") == "01.12.2026"
    assert fm.fmt_date(dt.date(2026, 1, 9)) == "09.01.2026"
    assert fm.fmt_date("мусор") == "" and fm.fmt_date(None) == ""


def test_fmt_timestamp():
    assert fm.fmt_timestamp("2026-12-12 09:05:33") == "12.12.2026 09:05"
    assert fm.fmt_timestamp("вчера") == "вчера"
    assert fm.fmt_timestamp(None) == ""


@pytest.mark.parametrize("value, expected", [
    (1234567.89, "1234567.89"),   # раньше "%g" давал 1.23457e+06 и терял цифры
    (5.0, "5"),
    (0.1, "0.1"),
    (100, "100"),
    (-2.5, "-2.5"),
    (-0.0, "0"),
    (1e11, "100000000000"),
])
def test_format_number(value, expected):
    assert fm.format_number(value) == expected


@pytest.mark.parametrize("value, expected", [
    ("12.5", 12.5), ("12,5", 12.5), (" 1 000 ", 1000.0), ("abc", None), ("", None), (None, None), (7, 7.0),
])
def test_parse_number(value, expected):
    assert fm.parse_number(value) == expected


def test_natural_key_orders_numbers_by_value():
    numbers = ["П-10", "П-2", "п-1", "СЗ-3", "П-2а", ""]
    assert sorted(numbers, key=fm.natural_key) == ["", "п-1", "П-2", "П-2а", "П-10", "СЗ-3"]


def test_to_posix():
    assert fm.to_posix("files\\12\\исходник_a.docx") == "files/12/исходник_a.docx"
    assert fm.to_posix("files/1/a.pdf") == "files/1/a.pdf"
    assert fm.to_posix(None) == ""
