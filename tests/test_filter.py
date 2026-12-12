"""Отбор по периоду дат и по ответственному."""
import datetime as dt

import pytest

from docreg import status as st
from docreg.storage import filter_documents

from conftest import make_values

TODAY = dt.date(2026, 12, 12)
D = dt.date


@pytest.fixture
def docs(reg, type_ids):
    t, p = type_ids["Приказ"], type_ids["Письмо"]
    reg.save_document(None, make_values(t, "П-1", "2026-01-15", 30, responsible="Иванов"), {})       # до 14.02
    reg.save_document(None, make_values(t, "П-2", "2026-06-01", 365, responsible=" иванов "), {})    # до 01.06.27
    reg.save_document(None, make_values(t, "П-3", "2026-12-01", responsible="Петров",
                                        cancel_other="Приказ № 9", cancel_date="2026-12-10"), {})
    reg.save_document(None, make_values(p, "ПС-1", None, responsible="Петров"), {})                  # без даты
    return reg.documents(today=TODAY)


def numbers(items):
    return sorted(d.number for d in items)


def test_sign_date_period(docs):
    assert numbers(filter_documents(docs, date_field="sign_date",
                                    date_from=D(2026, 6, 1), date_to=D(2026, 12, 1))) == ["П-2", "П-3"]
    # границы включительно; документ без даты не попадает
    assert numbers(filter_documents(docs, date_field="sign_date", date_to=D(2026, 1, 15))) == ["П-1"]


def test_end_date_period(docs):
    got = filter_documents(docs, date_field="end_date", date_from=D(2027, 1, 1))
    assert numbers(got) == ["П-2"]                   # бессрочные и неподписанные без даты окончания
    assert numbers(filter_documents(docs, date_field="end_date", date_to=D(2026, 12, 31))) == ["П-1"]


def test_cancel_date_period(docs):
    assert numbers(filter_documents(docs, date_field="cancel_date", date_from=D(2026, 12, 1))) == ["П-3"]


def test_no_bounds_means_no_date_filter(docs):
    assert len(filter_documents(docs, date_field="sign_date")) == 4


def test_unknown_date_field(docs):
    with pytest.raises(ValueError):
        filter_documents(docs, date_field="created_at", date_from=D(2026, 1, 1))


def test_responsible(docs):
    assert numbers(filter_documents(docs, responsible="ИВАНОВ")) == ["П-1", "П-2"]
    assert numbers(filter_documents(docs, responsible="  ")) == numbers(docs)
    assert filter_documents(docs, responsible="Сидоров") == []


def test_combined_with_other_filters(docs, type_ids):
    got = filter_documents(docs, type_ids["Приказ"], "", st.STATUS_CANCELLED, responsible="петров")
    assert numbers(got) == ["П-3"]
