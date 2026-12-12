"""Расчёт статуса документа. Чистые функции без обращения к базе."""
import datetime as dt

STATUS_ACTIVE = "Действует"
STATUS_EXPIRING = "Истекает"
STATUS_EXPIRED = "Истёк"
STATUS_PERMANENT = "Бессрочный"
STATUS_CANCELLED = "Отменён"
STATUS_DRAFT = "Не подписан"

ALL_STATUSES = [STATUS_ACTIVE, STATUS_EXPIRING, STATUS_EXPIRED,
                STATUS_PERMANENT, STATUS_CANCELLED, STATUS_DRAFT]

# Статусы, при которых документ сейчас действует
VALID_STATUSES = (STATUS_ACTIVE, STATUS_EXPIRING, STATUS_PERMANENT)


def end_date(sign_date, term_days):
    """Последний день действия (включительно) = дата подписания + срок в календарных днях."""
    if sign_date and term_days:
        return sign_date + dt.timedelta(days=term_days)
    return None


def compute_status(sign_date, term_days, cancelled=False, cancel_date=None,
                   warn_days=14, today=None, extended_to=None, extended_permanent=False):
    """Возвращает (статус, дата окончания, осталось дней).

    sign_date, cancel_date, extended_to — datetime.date или None;
    term_days — число календарных дней или None (бессрочный);
    cancelled — указан отменяющий документ;
    cancel_date в будущем ещё не делает документ отменённым;
    extended_to — новая дата окончания по действующему документу о продлении;
    extended_permanent — документ продлён бессрочно.
    """
    today = today or dt.date.today()
    if extended_permanent:
        end = None
    else:
        end = extended_to or end_date(sign_date, term_days)
    left = (end - today).days if end else None

    if cancelled and (cancel_date is None or cancel_date <= today):
        status = STATUS_CANCELLED
    elif not sign_date:
        status = STATUS_DRAFT
    elif end is None:
        status = STATUS_PERMANENT
    elif today > end:
        status = STATUS_EXPIRED
    elif left <= warn_days:
        status = STATUS_EXPIRING
    else:
        status = STATUS_ACTIVE
    return status, end, left
