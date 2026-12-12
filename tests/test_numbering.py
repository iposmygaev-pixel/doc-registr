"""Автонумерация по шаблону вида."""
import datetime as dt
import sqlite3

import pytest

from docreg import numbering as nb
from docreg.storage import Registry, RegistryError

from conftest import make_values

D = dt.date(2026, 3, 5)


@pytest.mark.parametrize("pattern, n, expected", [
    ("{N}", 7, "7"),
    ("П-{N}/{ГГГГ}", 12, "П-12/2026"),
    ("{ГГ}-{N:3}", 5, "26-005"),
    ("{ГГ}-{N:3}", 1234, "26-1234"),
    ("СЗ-{ММ}/{n}", 2, "СЗ-03/2"),
    ("Pr-{YYYY}-{MM}-{N:2}", 3, "Pr-2026-03-03"),
])
def test_render(pattern, n, expected):
    assert nb.check_pattern(pattern) is None
    assert nb.render(pattern, n, D) == expected
    assert nb.counter_of(pattern, expected, D) == n


@pytest.mark.parametrize("pattern", ["П-", "{N}-{N}", "{X}-{N}", "{N}}", "П{-{N}"])
def test_bad_patterns(pattern):
    assert nb.check_pattern(pattern)


def test_next_number():
    p = "П-{N}/{ГГГГ}"
    used = ["П-1/2026", "п-7/2026", "П-9/2025", "П-x/2026", "Приказ 100", " П-3/2026 "]
    assert nb.next_number(p, used, D) == "П-8/2026"
    assert nb.next_number(p, used, dt.date(2025, 6, 1)) == "П-10/2025"
    assert nb.next_number(p, used, dt.date(2027, 1, 1)) == "П-1/2027"      # новый год — с единицы
    assert nb.next_number("{N:3}", ["001", "002", "010"], D) == "011"
    assert nb.next_number("", used, D) is None and nb.next_number("{N}{N}", used, D) is None
    assert nb.counter_of("П-{N}", "П-1/2026", D) is None


def test_registry_numbering(reg, type_ids):
    t = type_ids["Приказ"]
    assert reg.next_number(t) is None
    with pytest.raises(RegistryError, match="ровно одна"):
        reg.set_type_pattern(t, "П-")
    reg.set_type_pattern(t, "  П-{N}/{ГГГГ} ")
    assert reg.type_pattern(t) == "П-{N}/{ГГГГ}"
    assert reg.next_number(t, "2026-02-01") == "П-1/2026"
    a = reg.save_document(None, make_values(t, "П-1/2026"), {})
    reg.save_document(None, make_values(t, "П-2/2026"), {})
    reg.save_document(None, make_values(type_ids["Письмо"], "П-5/2026"), {})    # другой вид не мешает
    reg.trash_document(a)                                                        # корзина учитывается
    assert reg.next_number(t, "2026-12-31") == "П-3/2026"
    assert reg.next_number(t, dt.date(2027, 1, 10)) == "П-1/2027"
    assert reg.next_number(t, "2026-01-01", pattern="{N:4}") == "0001"
    reg.set_type_pattern(t, "")
    assert reg.next_number(t) is None


def test_migration_v4(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    con = sqlite3.connect(data / "registry.db")
    con.execute("CREATE TABLE doc_types (id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE, sort INTEGER)")
    con.execute("CREATE TABLE fields (id INTEGER PRIMARY KEY, name TEXT NOT NULL, kind TEXT NOT NULL "
                "DEFAULT 'text', type_id INTEGER, sort INTEGER DEFAULT 0)")
    con.execute("INSERT INTO doc_types(name, sort) VALUES ('Приказ', 0)")
    con.execute("INSERT INTO fields(name, kind) VALUES ('Сумма', 'number')")
    con.execute("PRAGMA user_version = 3")
    con.commit()
    con.close()
    reg = Registry(data_dir=str(data))
    t = reg.types()[0]
    assert t["num_pattern"] == "" and reg.next_number(t["id"]) is None
    assert reg.fields(all_types=True)[0]["options"] == ""
    assert reg.con.execute("PRAGMA user_version").fetchone()[0] == 4
    reg.close()
