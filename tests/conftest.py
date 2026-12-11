import pytest

from docreg.storage import Registry


@pytest.fixture
def reg(tmp_path):
    """Пустой реестр во временной папке."""
    r = Registry(data_dir=str(tmp_path / "data"))
    yield r
    r.con.close()


@pytest.fixture
def type_ids(reg):
    return {t["name"]: t["id"] for t in reg.types()}


def make_values(type_id, number, sign_date=None, term_days=None, **kw):
    v = dict(type_id=type_id, number=number, sign_date=sign_date, term_days=term_days,
             subject="", responsible="", note="", cancelled_by=None, cancel_other="",
             cancel_date=None)
    v.update(kw)
    return v
