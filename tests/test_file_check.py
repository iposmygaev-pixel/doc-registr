"""Проверка файлов: отсутствующие на диске и лишние файлы в data/files."""
import os
import unicodedata

import pytest

from docreg.storage import ROLE_ATTACH, ROLE_SIGNED, ROLE_SOURCE, _path_key

from conftest import make_values


@pytest.fixture
def doc(reg, type_ids, tmp_path):
    doc_id = reg.save_document(None, make_values(type_ids["Приказ"], "П-1", "2026-01-01"), {})
    for name, role in (("a.docx", ROLE_SOURCE), ("a.pdf", ROLE_SIGNED), ("прил.xlsx", ROLE_ATTACH)):
        src = tmp_path / name
        src.write_text(name)
        reg.attach(doc_id, role, str(src))
    return doc_id


def _put(reg, rel, text="x"):
    path = os.path.join(reg.files_dir, *rel.split("/"))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    return path


def test_clean_registry_is_ok(reg, doc):
    chk = reg.check_files()
    assert chk.ok and chk.missing == [] and chk.orphans == []


def test_missing_file_found(reg, doc):
    f = reg.document(doc).file_of(ROLE_SIGNED)
    os.remove(reg.abs_path(f))
    chk = reg.check_files()
    assert not chk.ok and chk.orphans == []
    (m,) = chk.missing
    assert m["file_id"] == f["id"] and m["doc_id"] == doc and m["role"] == ROLE_SIGNED
    assert m["orig_name"] == "a.pdf" and m["doc_label"] == "Приказ № П-1 от 01.01.2026"
    assert not m["in_trash"]


def test_missing_file_of_trashed_document(reg, doc):
    os.remove(reg.abs_path(reg.document(doc).file_of(ROLE_SOURCE)))
    reg.trash_document(doc)
    assert reg.check_files().missing[0]["in_trash"]


def test_path_outside_files_counts_as_missing(reg, doc, tmp_path):
    outside = tmp_path / "чужой.txt"
    outside.write_text("x")
    with reg.con:
        reg.con.execute("INSERT INTO files(doc_id, role, orig_name, stored_path) VALUES (?,?,?,?)",
                        (doc, ROLE_ATTACH, "чужой.txt", "../чужой.txt"))
    assert [m["orig_name"] for m in reg.check_files().missing] == ["чужой.txt"]


def test_forget_missing_file(reg, doc):
    f = reg.document(doc).file_of(ROLE_SIGNED)
    os.remove(reg.abs_path(f))
    reg.forget_missing_file(f["id"])
    assert reg.document(doc).file_of(ROLE_SIGNED) is None
    assert reg.check_files().ok
    h = reg.history(doc)[0]
    assert h["action"] == "Запись о файле удалена" and "a.pdf" in h["details"]
    reg.forget_missing_file(99999)       # нет такой записи — ничего не происходит


def test_orphans_found_and_system_files_ignored(reg, doc):
    o1 = _put(reg, f"{doc}/подброшен.pdf")
    o2 = _put(reg, "777/старый.docx")
    for junk in (f"{doc}/.DS_Store", f"{doc}/Thumbs.db", f"{doc}/desktop.ini", f"{doc}/~$a.docx"):
        _put(reg, junk)
    chk = reg.check_files()
    assert chk.missing == []
    assert sorted(chk.orphans) == sorted([o1, o2])


def test_move_orphans(reg, doc):
    o1 = _put(reg, f"{doc}/подброшен.pdf", "1")
    o2 = _put(reg, "777/старый.docx", "2")
    _put(reg, "777/.DS_Store")
    referenced = reg.abs_path(reg.document(doc).file_of(ROLE_SIGNED))
    target, moved = reg.move_orphans([o1, o2, referenced, "/etc/hosts"])
    assert moved == 2
    assert target.startswith(reg.lost_files_dir)
    assert open(os.path.join(target, str(doc), "подброшен.pdf"), encoding="utf-8").read() == "1"
    assert open(os.path.join(target, "777", "старый.docx"), encoding="utf-8").read() == "2"
    assert os.path.exists(referenced)                                  # файл документа не тронут
    assert not os.path.exists(os.path.join(reg.files_dir, "777"))     # пустая папка удалена
    assert reg.check_files().ok


def test_move_orphans_nothing_to_do(reg, doc):
    assert reg.move_orphans([]) == (None, 0)
    assert not os.path.exists(reg.lost_files_dir)


def test_two_moves_go_to_different_folders(reg, doc):
    t1, _ = reg.move_orphans([_put(reg, "900/a.txt")])
    t2, _ = reg.move_orphans([_put(reg, "900/a.txt")])
    assert t1 != t2 and os.path.exists(os.path.join(t1, "900", "a.txt"))
    assert os.path.exists(os.path.join(t2, "900", "a.txt"))


def test_unicode_normalization_does_not_make_orphans():
    """macOS может вернуть имя «й» в разложенной форме (NFD); это тот же файл."""
    nfc = os.path.join("data", "files", "1", "Отчёт й.pdf")
    nfd = unicodedata.normalize("NFD", nfc)
    assert nfc != nfd and _path_key(nfc) == _path_key(nfd)


def test_lost_files_not_in_archive(reg, doc, tmp_path):
    from docreg import archive
    reg.move_orphans([_put(reg, "900/a.txt")])
    m = archive.export_archive(reg, str(tmp_path / "a.zip"))
    assert m["files"] == 3
