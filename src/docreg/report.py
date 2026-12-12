"""Отчёт по реестру в Excel (.xlsx). Не зависит от Qt.

Листы:
    «Реестр»  — документы со всеми реквизитами и своими полями;
    «Сводка»  — число документов по видам и статусам;
    «Сроки»   — истекающие и недавно истёкшие документы.
"""
import datetime as dt
import os

from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from . import APP_NAME, __version__
from . import status as st
from .formats import parse_date, parse_number
from .storage import (
    ROLE_ATTACH, ROLE_SIGNED, ROLE_SOURCE, current_user, custom_text, links_summary, reminders,
)

DATE_FORMAT = "DD.MM.YYYY"
RECENT_DAYS = 30

# те же цвета, что в таблице программы: (фон, текст)
STATUS_COLORS = {
    st.STATUS_ACTIVE: ("DFF3E4", "1E6B34"),
    st.STATUS_EXPIRING: ("FFE9CC", "8A4B00"),
    st.STATUS_EXPIRED: ("FBDADA", "9B1C1C"),
    st.STATUS_PERMANENT: ("DBE8FB", "1D4C8F"),
    st.STATUS_CANCELLED: ("E6E6E6", "555555"),
    st.STATUS_DRAFT: ("F3F0D6", "6B5D00"),
}

HEADER_FILL = PatternFill("solid", fgColor="D9D9D9")
HEADER_FONT = Font(bold=True)
TITLE_FONT = Font(bold=True, size=14)
THIN = Side(style="thin", color="A6A6A6")
BORDER = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)
GREY = Font(color="8A8A8A")
RED = Font(color="B42318")


class ReportError(Exception):
    """Отчёт не удалось сохранить. Текст можно показывать пользователю."""


def default_name(today=None):
    return f"Реестр документов {(today or dt.date.today()):%Y-%m-%d}.xlsx"


def _clean(value):
    """Текст для ячейки: без управляющих символов, которые Excel не принимает."""
    if isinstance(value, str):
        return ILLEGAL_CHARACTERS_RE.sub("", value)
    return value


def _put(ws, row, col, value, number_format=None):
    cell = ws.cell(row=row, column=col, value=_clean(value))
    if isinstance(value, str) and value.startswith("="):
        cell.data_type = "s"          # текст «=…» не должен стать формулой
    if number_format:
        cell.number_format = number_format
    return cell


def _header(ws, row, titles, widths):
    for col, (title, width) in enumerate(zip(titles, widths), start=1):
        c = _put(ws, row, col, title)
        c.font, c.fill, c.border = HEADER_FONT, HEADER_FILL, BORDER
        c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        ws.column_dimensions[get_column_letter(col)].width = width


def _title(ws, text, info):
    _put(ws, 1, 1, text).font = TITLE_FONT
    _put(ws, 2, 1, info)


def _page_setup(ws, header_row):
    ws.page_setup.orientation = "landscape"
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.print_title_rows = f"{header_row}:{header_row}"


def _custom_value(kind, raw):
    """Значение своего поля в виде, удобном для Excel: числа — числами, даты — датами."""
    if raw in (None, ""):
        return None, None
    if kind == "number":
        num = parse_number(raw)
        return (num, None) if num is not None else (raw, None)
    if kind == "date":
        d = parse_date(raw)
        return (d, DATE_FORMAT) if d else (raw, None)
    return custom_text(kind, raw) or None, None


# ---------------------------------------------------------------- листы
REGISTER_COLS = [
    ("Вид", 20), ("Номер", 12), ("Статус", 13), ("Дата подписания", 12), ("Срок, дн.", 9),
    ("Действует до", 12), ("Осталось дн.", 10), ("Краткое содержание", 45), ("Ответственный", 18),
    ("Отменён документом", 28), ("Дата отмены", 12), ("Продлён / изменён", 30), ("Исходник", 9),
    ("PDF", 7), ("Приложений", 10),
]
WRAP_COLS = ("Краткое содержание", "Отменён документом", "Продлён / изменён", "Примечание")


def _register_sheet(ws, docs, fields, info, today):
    _title(ws, f"Реестр документов на {today:%d.%m.%Y}", info)
    hr = 4
    titles = [t for t, _ in REGISTER_COLS] + [f["name"] for f in fields] + ["Примечание"]
    widths = [w for _, w in REGISTER_COLS] + [16] * len(fields) + [35]
    _header(ws, hr, titles, widths)
    ws.row_dimensions[hr].height = 30
    col_status, col_left = titles.index("Статус") + 1, titles.index("Осталось дн.") + 1
    for i, d in enumerate(docs, start=hr + 1):
        cancelled = d.status == st.STATUS_CANCELLED
        n_att = sum(1 for f in d.files if f["role"] == ROLE_ATTACH)
        values = [
            (d.type_name, None), (d.number, None), (d.status, None),
            (parse_date(d.sign_date), DATE_FORMAT), (d.term_days if d.term_days else "бессрочно", None),
            (d.end_date, DATE_FORMAT),
            (d.days_left if d.days_left is not None and not cancelled else None, None),
            (d.subject, None), (d.responsible, None), (d.cancelled_by_label, None),
            (parse_date(d.cancel_date), DATE_FORMAT),
            (links_summary(d), None),
            ("есть" if d.file_of(ROLE_SOURCE) else "нет", None),
            ("есть" if d.file_of(ROLE_SIGNED) else "нет", None),
            (n_att or None, None),
        ]
        values += [_custom_value(f["kind"], d.custom.get(f["id"])) for f in fields]
        values.append((d.note, None))
        for col, (value, fmt) in enumerate(values, start=1):
            c = _put(ws, i, col, value if value != "" else None, fmt)
            c.border = BORDER
            c.alignment = Alignment(vertical="top", wrap_text=titles[col - 1] in WRAP_COLS)
            if cancelled:
                c.font = GREY
        bg, fg = STATUS_COLORS[d.status]
        sc = ws.cell(row=i, column=col_status)
        sc.fill = PatternFill("solid", fgColor=bg)
        sc.font = Font(bold=True, color=fg)
        if d.days_left is not None and d.days_left < 0 and not cancelled:
            ws.cell(row=i, column=col_left).font = RED
    last = hr + max(len(docs), 1)
    ws.freeze_panes = ws.cell(row=hr + 1, column=3)
    ws.auto_filter.ref = f"A{hr}:{get_column_letter(len(titles))}{last}"
    _page_setup(ws, hr)


def _summary_sheet(ws, docs, types, info, today):
    _title(ws, f"Сводка по статусам на {today:%d.%m.%Y}", info)
    hr = 4
    titles = ["Вид документа"] + st.ALL_STATUSES + ["Всего", "Из них действуют"]
    _header(ws, hr, titles, [26] + [12] * len(st.ALL_STATUSES) + [10, 12])
    ws.row_dimensions[hr].height = 30
    names = [t["name"] for t in types]
    names += sorted({d.type_name for d in docs} - set(names))          # вид удалён, а документы есть
    row = hr + 1
    for name in names + ["Итого"]:
        scope = docs if name == "Итого" else [d for d in docs if d.type_name == name]
        if name != "Итого" and not scope:
            continue
        counts = [sum(1 for d in scope if d.status == s) for s in st.ALL_STATUSES]
        valid = sum(1 for d in scope if d.status in st.VALID_STATUSES)
        for col, value in enumerate([name] + counts + [len(scope), valid], start=1):
            c = _put(ws, row, col, value if value != 0 else None)
            c.border = BORDER
            if name == "Итого":
                c.font = HEADER_FONT
        row += 1
    for col, s in enumerate(st.ALL_STATUSES, start=2):
        bg, fg = STATUS_COLORS[s]
        c = ws.cell(row=hr, column=col)
        c.fill, c.font = PatternFill("solid", fgColor=bg), Font(bold=True, color=fg)
    _page_setup(ws, hr)


def _deadlines_sheet(ws, docs, warn_days, info, today):
    _title(ws, f"Сроки документов на {today:%d.%m.%Y}", info)
    expiring, recent = reminders(docs, RECENT_DAYS)
    titles = ["Вид", "Номер", "Дата подписания", "Действует до", "Дней", "Ответственный", "Краткое содержание"]
    widths = [20, 12, 12, 12, 9, 18, 50]
    row = 4
    for caption, items, sign in ((f"Истекают в ближайшие {warn_days} дн. (дней — осталось)", expiring, 1),
                                 (f"Истекли за последние {RECENT_DAYS} дн. (дней — просрочено)", recent, -1)):
        _put(ws, row, 1, caption).font = HEADER_FONT
        row += 1
        _header(ws, row, titles, widths)
        row += 1
        if not items:
            _put(ws, row, 1, "нет").font = GREY
            row += 1
        for d in items:
            vals = [(d.type_name, None), (d.number, None), (parse_date(d.sign_date), DATE_FORMAT),
                    (d.end_date, DATE_FORMAT), (d.days_left * sign, None), (d.responsible, None),
                    (d.subject, None)]
            for col, (value, fmt) in enumerate(vals, start=1):
                c = _put(ws, row, col, value if value != "" else None, fmt)
                c.border = BORDER
                c.alignment = Alignment(vertical="top", wrap_text=col == len(vals))
            row += 1
        row += 1
    _page_setup(ws, 5)


# ---------------------------------------------------------------- сборка
def build_report(reg, path, docs=None, scope="все документы реестра", today=None):
    """Сохраняет отчёт в path (.xlsx). docs — документы для отчёта (по умолчанию все без корзины).

    Возвращает число документов в отчёте. Ошибку записи (файл открыт в Excel и т.п.)
    сообщает исключением ReportError.
    """
    today = today or dt.date.today()
    if docs is None:
        docs = reg.documents(today=today)
    docs = list(docs)
    type_ids = {d.type_id for d in docs}
    if len(type_ids) == 1:
        fields = reg.fields(next(iter(type_ids)))
    else:
        fields = reg.fields(all_types=True)
    info = (f"Документов: {len(docs)}. Отбор: {scope}. Сформирован {dt.datetime.now():%d.%m.%Y %H:%M}, "
            f"{current_user()}. {APP_NAME} {__version__}")

    wb = Workbook()
    _register_sheet(wb.active, docs, fields, info, today)
    wb.active.title = "Реестр"
    _summary_sheet(wb.create_sheet("Сводка"), docs, reg.types(), info, today)
    _deadlines_sheet(wb.create_sheet("Сроки"), docs, reg.warn_days, info, today)
    wb.properties.creator = current_user()
    wb.properties.title = "Реестр документов"

    path = os.path.abspath(path)
    part = path + ".part"
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        wb.save(part)
        os.replace(part, path)
    except PermissionError as e:
        raise ReportError(f"Не удалось записать файл:\n{path}\n\n"
                          "Возможно, он открыт в Excel. Закройте его и повторите.") from e
    except OSError as e:
        raise ReportError(f"Не удалось записать файл:\n{path}\n\n{e}") from e
    finally:
        if os.path.exists(part):
            try:
                os.remove(part)
            except OSError:
                pass
    return len(docs)
