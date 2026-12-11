import datetime as dt

from docreg import status as st

TODAY = dt.date(2026, 12, 12)
D = dt.date


def calc(**kw):
    kw.setdefault("today", TODAY)
    return st.compute_status(**kw)


def test_end_date_inclusive():
    # подписан 01.11, 60 дней → последний день 31.12
    assert st.end_date(D(2026, 11, 1), 60) == D(2026, 12, 31)


def test_active():
    status, end, left = calc(sign_date=D(2026, 11, 1), term_days=60)
    assert status == st.STATUS_ACTIVE and end == D(2026, 12, 31) and left == 19


def test_expiring_within_warning():
    status, _, left = calc(sign_date=D(2026, 11, 20), term_days=30, warn_days=14)
    assert status == st.STATUS_EXPIRING and left == 8


def test_last_day_still_valid():
    status, _, left = calc(sign_date=D(2026, 11, 12), term_days=30)
    assert left == 0 and status == st.STATUS_EXPIRING


def test_expired_next_day():
    status, _, left = calc(sign_date=D(2026, 11, 11), term_days=30)
    assert status == st.STATUS_EXPIRED and left == -1


def test_permanent():
    status, end, left = calc(sign_date=D(2026, 3, 10), term_days=None)
    assert status == st.STATUS_PERMANENT and end is None and left is None


def test_draft_without_sign_date():
    assert calc(sign_date=None, term_days=30)[0] == st.STATUS_DRAFT


def test_cancelled():
    assert calc(sign_date=D(2025, 5, 15), term_days=None, cancelled=True,
                cancel_date=D(2026, 3, 10))[0] == st.STATUS_CANCELLED


def test_cancelled_in_future_not_yet():
    assert calc(sign_date=D(2025, 5, 15), term_days=None, cancelled=True,
                cancel_date=D(2027, 1, 1))[0] == st.STATUS_PERMANENT


def test_cancelled_without_date():
    assert calc(sign_date=D(2026, 11, 1), term_days=60, cancelled=True)[0] == st.STATUS_CANCELLED
