"""Связи документов: продление срока и изменения."""
import datetime as dt
import sqlite3

import pytest

from docreg import status as st
from docreg.storage import (
    LINK_AMEND, LINK_EXTEND, Registry, RegistryError, effective_extension, link_state, links_summary,
)

from conftest import make_values

TODAY = dt.date(2026, 6, 20)


@pytest.fixture
def base(reg, type_ids):
    """Договор, подписанный 01.01.2026 на 180 дней: по сроку действует до 30.06.2026."""
    return reg.save_document(None, make_values(type_ids["Приказ"], "Д-1", "2026-01-01", 180), {})


def _ext(reg, type_ids, number, sign_date, target, new_end=None, permanent=False):
    return reg.save_document(
        None, make_values(type_ids["Приказ"], number, sign_date),
        {}, links=[{"kind": LINK_EXTEND, "target_id": target, "new_end": new_end, "permanent": permanent}])


def test_extension_changes_end_and_status(reg, type_ids, base):
    assert reg.document(base, today=TODAY).status == st.STATUS_EXPIRING
    ext = _ext(reg, type_ids, "ДС-1", "2026-05-20", base, "2027-12-31")
    d = reg.document(base, today=TODAY)
    assert d.end_date == dt.date(2027, 12, 31) and d.base_end_date == dt.date(2026, 6, 30)
    assert d.status == st.STATUS_ACTIVE and d.extended_by["doc_id"] == ext
    assert links_summary(d) == "продлён до 31.12.2027: Приказ № ДС-1 от 20.05.2026"
    (out,) = reg.document(ext, today=TODAY).links_out
    assert out["target_id"] == base and out["new_end"] == "2027-12-31"


def test_permanent_extension(reg, type_ids, base):
    _ext(reg, type_ids, "ДС-1", "2026-05-20", base, permanent=True)
    d = reg.document(base, today=TODAY)
    assert d.status == st.STATUS_PERMANENT and d.end_date is None and d.days_left is None
    assert links_summary(d).startswith("продлён бессрочно")


def test_extension_not_in_force(reg, type_ids, base):
    """Не подписан, подписан в будущем, в корзине — срок не меняется."""
    unsigned = _ext(reg, type_ids, "ДС-1", None, base, "2027-12-31")
    future = _ext(reg, type_ids, "ДС-2", "2026-07-01", base, "2028-12-31")
    trashed = _ext(reg, type_ids, "ДС-3", "2026-05-01", base, "2029-12-31")
    reg.trash_document(trashed)
    d = reg.document(base, today=TODAY)
    assert d.extended_by is None and d.end_date == dt.date(2026, 6, 30)
    states = {x["doc_id"]: link_state(x, TODAY) for x in d.links_in}
    assert states == {unsigned: "документ не подписан", future: "вступит в силу 01.07.2026",
                      trashed: "документ в корзине"}
    # Когда дата подписания наступила, продление действует.
    assert reg.document(base, today=dt.date(2026, 7, 1)).end_date == dt.date(2028, 12, 31)


def test_latest_signed_extension_wins(reg, type_ids, base):
    _ext(reg, type_ids, "ДС-2", "2026-05-01", base, "2026-12-31")
    _ext(reg, type_ids, "ДС-1", "2026-03-01", base, "2030-12-31")   # подписан раньше, хоть срок и длиннее
    assert reg.document(base, today=TODAY).end_date == dt.date(2026, 12, 31)


def test_extension_can_shorten(reg, type_ids, base):
    _ext(reg, type_ids, "ДС-1", "2026-05-01", base, "2026-05-15")
    assert reg.document(base, today=TODAY).status == st.STATUS_EXPIRED


def test_cancelled_document_stays_cancelled(reg, type_ids, base):
    canc = reg.save_document(None, make_values(type_ids["Приказ"], "О-1", "2026-04-01"), {})
    reg.save_document(base, make_values(type_ids["Приказ"], "Д-1", "2026-01-01", 180, cancelled_by=canc), {})
    _ext(reg, type_ids, "ДС-1", "2026-05-01", base, "2027-12-31")
    assert reg.document(base, today=TODAY).status == st.STATUS_CANCELLED


def test_amend_is_informational(reg, type_ids, base):
    am = reg.save_document(None, make_values(type_ids["Приказ"], "И-1", "2026-02-01"), {},
                           links=[{"kind": LINK_AMEND, "target_id": base}])
    d = reg.document(base, today=TODAY)
    assert d.end_date == dt.date(2026, 6, 30) and d.extended_by is None
    assert [x["doc_id"] for x in d.amended_by] == [am]
    assert links_summary(d) == "изменён: Приказ № И-1 от 01.02.2026"
    reg.trash_document(am)
    assert reg.document(base, today=TODAY).amended_by == []


def test_validation(reg, type_ids, base):
    t = type_ids["Приказ"]
    v = make_values(t, "Х-1", "2026-05-01")
    bad = [
        [{"kind": "x", "target_id": base}],
        [{"kind": LINK_EXTEND, "target_id": 999, "new_end": "2027-01-01"}],
        [{"kind": LINK_EXTEND, "target_id": base}],                       # нет новой даты
        [{"kind": LINK_EXTEND, "target_id": base, "new_end": "31.13.2027"}],
    ]
    for links in bad:
        with pytest.raises(RegistryError):
            reg.save_document(None, v, {}, links=links)
    assert len(reg.documents()) == 1                    # ничего не сохранилось
    with pytest.raises(RegistryError, match="сам себя"):
        reg.save_document(base, make_values(t, "Д-1", "2026-01-01", 180), {},
                          links=[{"kind": LINK_AMEND, "target_id": base}])


def test_links_replaced_and_deduplicated(reg, type_ids, base):
    t = type_ids["Приказ"]
    other = reg.save_document(None, make_values(t, "Д-2", "2026-01-01", 30), {})
    ext = reg.save_document(None, make_values(t, "ДС-1", "2026-05-01"), {}, links=[
        {"kind": LINK_EXTEND, "target_id": base, "new_end": "2027-01-01"},
        {"kind": LINK_EXTEND, "target_id": base, "new_end": "2028-01-01"},
        {"kind": LINK_AMEND, "target_id": base},
    ])
    assert reg.links_of(ext) == [
        {"target_id": base, "kind": LINK_EXTEND, "new_end": "2028-01-01", "permanent": False},
        {"target_id": base, "kind": LINK_AMEND, "new_end": None, "permanent": False}]
    # Сохранение без links не трогает связи; links=[...] заменяет их.
    reg.save_document(ext, make_values(t, "ДС-1", "2026-05-01"), {})
    assert len(reg.links_of(ext)) == 2
    reg.save_document(ext, make_values(t, "ДС-1", "2026-05-01"), {},
                      links=[{"kind": LINK_AMEND, "target_id": other}])
    assert reg.links_of(ext) == [{"target_id": other, "kind": LINK_AMEND, "new_end": None, "permanent": False}]
    assert reg.document(base).links_in == []


def test_purge_removes_links(reg, type_ids, base):
    ext = _ext(reg, type_ids, "ДС-1", "2026-05-01", base, "2027-12-31")
    reg.trash_document(base)
    reg.purge_document(base)
    assert reg.links_of(ext) == [] and reg.document(ext).links_out == []


def test_links_in_trash_listing(reg, type_ids, base):
    """Продление видно и у документа в корзине, и у продлённого — с пометкой."""
    ext = _ext(reg, type_ids, "ДС-1", "2026-05-01", base, "2027-12-31")
    reg.trash_document(base)
    (out,) = reg.document(ext).links_out
    assert out["trashed"] and out["target_id"] == base
    (trashed,) = reg.trash()
    assert trashed.extended_by is not None


def test_effective_extension_pure():
    mk = lambda i, signed, kind=LINK_EXTEND, trashed=False: dict(  # noqa: E731
        doc_id=i, kind=kind, sign_date=signed, trashed=trashed, new_end="2030-01-01", permanent=False)
    links = [mk(1, "2026-01-01"), mk(2, "2026-01-01"), mk(3, "2026-03-01", LINK_AMEND),
             mk(4, "2026-04-01", trashed=True), mk(5, None)]
    assert effective_extension(links, TODAY)["doc_id"] == 2       # одинаковая дата — последний по номеру
    assert effective_extension([], TODAY) is None


def test_migration_adds_links_table(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    con = sqlite3.connect(data / "registry.db")
    con.execute("PRAGMA user_version = 2")
    con.commit()
    con.close()
    reg = Registry(data_dir=str(data))
    assert reg.con.execute("SELECT name FROM sqlite_master WHERE name='doc_links'").fetchone()
    reg.close()
